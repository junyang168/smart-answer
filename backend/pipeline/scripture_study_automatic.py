"""Prepare study entries from already committed listening releases."""
import argparse
import fcntl
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.bible_study.paths import data_base_dir, load_env
from backend.pipeline.chapter_preview_publish import catalog, digest, preview_root
from backend.pipeline.chapter_slide_claims import RecordedClient
from backend.pipeline.scripture_study_entries import compile_passage, extract_entries, study_packet
from backend.pipeline.scripture_study_publish import preview_inputs, study_path, write_json
from backend.pipeline.worker_release import active_release_handoff_target, worker_python_and_cwd

LOG = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC_URL = "https://dallas-hlc.org"
REVIEW_PROMPT = """獨立核對候選查經入口。對照完整口述、經文、論證和原聲範圍。
檢查是否漏掉完整釋經、誤併、過度切分、掛錯經節、欠缺起聽語境或收束、標題或導讀超出原話。
逐題核對是否重列同一講解，並從讀經和解說確認主解段落首尾，檢查有無漏掉收束經節或納入旁引。
章號、投影片、單元標題與旁引僅供定位。只收錄實際展開目標經文的講解；但若講者由目標經文直接引出核心神學命題或爭議，並藉他卷經文持續論證、回應本段主旨，此類回扣本段主旨的專題展開屬於本段有效內容，應收錄為主入口延續或延伸入口，不可因援引他卷而誤判為無關旁引。
例證和僅短暫提到的內容不另設入口。空候選也須核實確無符合條件的講解。
每一項具體缺陷填入 findings（含 severity 與 detail，標明原句位置），issues 可留空：
- major（須停下檢查系統或提示詞）：非釋經／例證／短暫旁引誤建入口、將旁引他章掛到目標章或大範圍掛錯經節、遺漏整段獨立釋經、導讀嚴重超出或扭曲原話、切掉核心論證前提導致聽眾完全聽不懂、或誤併大段無關內容。
- minor（局部邊界微調，可給一次修正機會）：主解主題與經文方向正確，僅起聽或收束邊界差少許鋪墊句、相鄰過渡經節差一兩節、或標題導讀局部措辭需微調。
注意：每個入口的 verses 固定為兩元素閉區間 [起節, 訖節]（絕非離散節號陣列如 [2, 14, 15, 16]）；若本段主解單節（如 14:2）並旁引相隔多節的同章他節作佐證，verses 應掛主解節（如 [2, 2]），不可要求填入超過兩個元素的陣列或跨越大量未講解經節。
在合理連續譜內、不影響聽眾獨立聽懂與原話忠實度的細微偏好差異，不列為缺陷。
只有完整候選能發布時，approved 為 true 且 findings、issues 皆為空。"""
TERMINAL = {"published", "no_entries", "review_required", "source_changed", "staged"}
DEFAULT_SELECT_WORKERS = 2
DEFAULT_REVIEW_WORKERS = 2
DEFAULT_WORKERS = 2
MAX_WORKERS = 3
_CATALOG_THREAD_LOCK = threading.Lock()


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    severity: Literal["minor", "major"]
    detail: str


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved: bool
    findings: list[ReviewFinding] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class StudyRelease:
    series: str
    unit: str
    version: str

    def directory(self, data):
        return study_path(data, self.series, self.version).with_suffix("")


def state(data, release):
    path = release.directory(data) / "status.json"
    return json.loads(path.read_text()) if path.is_file() else {"status": "queued"}


def set_state(data, release, status, detail=""):
    write_json(release.directory(data) / "status.json", {"status": status, "detail": detail})


def wake(data, *, active_release_file=None):
    """Signal after catalog commit. A failed signal leaves the work recorded."""
    root = preview_root(data)
    python_exe, cwd = worker_python_and_cwd(
        REPO_ROOT,
        active_release_file=active_release_file,
        data_dir=Path(data),
    )
    try:
        with (root / "study-worker.log").open("ab") as log:
            subprocess.Popen(
                [python_exe, "-m", "backend.pipeline.scripture_study_automatic", "--data", str(data), "--wait-on-quota"],
                cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True,
            )
    except OSError:
        LOG.exception("Study work remains queued after listening publication")


def _staged_release_row(data, release):
    """Return a synthetic row when `release` is the current staged preview of a completed series."""
    sdir = Path(data) / "unit_argument_series" / release.series / "slides-orchestrator"
    qpath = sdir / "queue.json"
    spath = sdir / "state.json"
    if not (qpath.is_file() and spath.is_file()):
        return None
    try:
        if json.loads(qpath.read_text(encoding="utf-8")).get("status") != "completed":
            return None
        u_state = (json.loads(spath.read_text(encoding="utf-8")).get("units") or {}).get(release.unit) or {}
    except (OSError, ValueError):
        return None
    preview = u_state.get("preview") or {}
    if not isinstance(preview, dict) or preview.get("version") != release.version:
        return None
    if not (preview_root(data) / (release.version + ".json")).is_file():
        return None
    return {"version": release.version, "staged_only": True}


def _staged_jobs(data, allowed_series=None):
    """Discover staged units from series whose Stage 2 preview staging reached `completed`."""
    base = Path(data) / "unit_argument_series"
    if not base.is_dir():
        return []
    published = catalog(data)
    out = []
    for qpath in sorted(base.glob("*/slides-orchestrator/queue.json")):
        series = qpath.parent.parent.name
        if allowed_series is not None and series not in allowed_series:
            continue
        try:
            if json.loads(qpath.read_text(encoding="utf-8")).get("status") != "completed":
                continue
            spath = qpath.with_name("state.json")
            if not spath.is_file():
                continue
            units = json.loads(spath.read_text(encoding="utf-8")).get("units") or {}
        except (OSError, ValueError):
            continue
        pub_series = published.get(series, {})
        for unit, u_state in sorted(units.items()):
            preview = (u_state or {}).get("preview") or {}
            version = preview.get("version") if isinstance(preview, dict) else None
            if not version or not re.fullmatch(r"[a-f0-9]{64}", str(version)):
                continue
            pub_row = pub_series.get(unit, {})
            if pub_row.get("version") == version and (pub_row.get("study") or pub_row.get("study_prepare")):
                continue
            if study_path(data, series, version).is_file():
                continue
            if not (preview_root(data) / (version + ".json")).is_file():
                continue
            out.append(StudyRelease(series, unit, version))
    return out


def current(data, release):
    row = catalog(data).get(release.series, {}).get(release.unit, {})
    if row.get("version") == release.version and row.get("study_prepare"):
        return row
    if row.get("version") == release.version and row.get("study"):
        return None
    return _staged_release_row(data, release)


def publish_study(data, release, compiled, receipt):
    """Only change the study fields of this still-current listening record."""
    dest = preview_root(data) / "published"
    with _CATALOG_THREAD_LOCK, (dest / "catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = catalog(data)
        row = records.get(release.series, {}).get(release.unit, {})
        if row.get("version") != release.version or not row.get("study_prepare"):
            return None
        if "study_receipt" in row:
            if row["study_receipt"] != digest(receipt):
                raise ValueError("查經核對紀錄與已發布版本不符")
            return row
        key = digest(receipt)
        write_json(dest / "study" / "receipts" / (key + ".json"), receipt)
        # The reader discovers chapters through study objects, including text-only chapters.
        compiled_key = digest(compiled)
        write_json(dest / "study" / (compiled_key + ".json"), compiled)
        row.update(study=compiled_key, study_input=receipt["candidate_sha256"])
        row["study_receipt"] = key
        write_json(dest / "catalog.json", records)
        return row


def check_public(release, compiled, *, source=None):
    """Read the public reader and original-audio index for the exact release."""
    with httpx.Client(base_url=PUBLIC_URL, timeout=20) as client:
        page = client.get("/resources/scripture-study")
        page.raise_for_status()
        packet = re.search(r'<script id="study-passages" type="application/json">(.*?)</script>', page.text, re.S)
        if not packet:
            raise ValueError("公開查經頁缺少經文資料")
        chapter = [p for p in json.loads(packet[1])
                   if p["book"]["code"] == compiled["book"] and p["chapter"] == compiled["chapter"]]
        text = {verse: line for part in chapter for verse, line in part["text"].items()}
        if text != compiled["text"]:
            raise ValueError("公開查經頁尚未讀到同一份完整章經文")
        if not compiled["entries"]:
            if any(e["index_version"] == release.version for part in chapter for e in part["entries"]):
                raise ValueError("公開查經頁仍有該版本的舊入口")
            return
        entries = {e["id"]: e for part in chapter for e in part["entries"]}
        audio_source = source or compiled.get("audio_source") or "紐約靈命進深會"
        response = client.get("/api/public/original-audio/" + compiled["audio_passage"],
                              params={"source": audio_source})
        response.raise_for_status()
        sections = {s["passage"]: s for s in response.json()["sections"]}
        for entry in compiled["entries"]:
            suffix = "-" + entry["id"]
            matches = [e for eid, e in entries.items()
                       if eid.endswith(suffix) and e["section"] == entry["section"]
                       and e["index_version"] == release.version]
            fields = ("title", "intro", "verses", "recording", "at", "end", "segments")
            if len(matches) != 1 or any(matches[0].get(k) != entry.get(k) for k in fields):
                raise ValueError("公開查經頁尚未讀到已核對的入口")
            section = sections.get(entry["section"], {})
            if section.get("study_version") != release.version:
                raise ValueError("公開播放器的聆聽版本尚未更新")
            recording = next((r for r in section["sermons"] if r["source_id"] == entry["recording"]), None)
            if not recording or not recording.get("media_url"):
                raise ValueError("公開播放器找不到入口的錄音")
            for start, end in entry.get("segments", [[entry["at"], entry["end"]]]):
                if not any(not clip.get("left_out") and clip["start"] <= start < end <= clip["end"]
                           for clip in recording["stretches"]):
                    raise ValueError("公開播放器無法定位入口的原聲範圍")


def read_result(data, release, row, verify):
    if not row.get("study"):
        set_state(data, release, "review_required", "核對紀錄缺少可回讀的查經章節")
        return
    published = preview_root(data) / "published" / "study"
    compiled = json.loads((published / (row["study"] + ".json")).read_text())
    if digest(compiled) != row["study"]:
        raise ValueError("已發布的查經資料雜湊不符")
    try:
        if verify is check_public:
            check_public(release, compiled, source=row.get("source"))
        else:
            verify(release, compiled)
    except (httpx.HTTPError, ValueError) as exc:
        set_state(data, release, "verifying", str(exc))
        return
    if current(data, release):
        set_state(data, release, "published" if compiled["entries"] else "no_entries")


# A 210 KB review lost its tail in Antigravity. Leave space for CLI instructions.
REVIEW_MAX_BYTES = 175_000


def review_payload(review_input):
    raw = json.dumps(review_input, ensure_ascii=False)
    if len(raw.encode()) <= REVIEW_MAX_BYTES:
        return raw
    source = review_input["source"]
    # Keep the spoken text once. Only exact text matches may become references.
    sources = list(dict.fromkeys(s["source"] for s in source["sentences"]))
    positions = {}
    sentences = []
    for s in source["sentences"]:
        positions.setdefault(s["text"], s["position"])
        sentences.append([s["position"], sources.index(s["source"]), s["time"], s["text"]])
    transcripts = []
    for recording in review_input["published_transcripts"]:
        lines = []
        for line in recording["lines"]:
            text = line["text"]
            lines.append([line["at"], line["end"], positions.get(text, text),
                          {k: v for k, v in line.items() if k not in {"at", "end", "text"}}])
        transcripts.append({**recording, "lines": lines})
    compact = {
        **review_input,
        "format": "sentences 每列為口述序號、sources 下標（從零起）、時間、原句。"
                  "lines 每列為起秒、末秒、原句或其完全相同的口述序號、其他欄位。"
                  "序號只代替文字，錄音及時間以本列為準。",
        "candidate": review_input["candidate"],
        "source": {**source, "sources": sources, "sentences": sentences},
        "published_transcripts": transcripts,
    }
    payload = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode()) > REVIEW_MAX_BYTES:
        raise ValueError("完整審閱材料超出可驗證的傳送範圍，未送出")
    return payload


def _build_review_slice(review_input, src, part_sentences, full_src_count, part_candidates, other_candidates, scope_meta):
    source = review_input["source"]
    recording_ids = {r["recording"] for sec in source["sections"]
                     for r in sec["recordings"] if r["source"] == src}
    pos_set = {s["position"] for s in part_sentences}
    lo_pos, hi_pos = part_sentences[0]["position"], part_sentences[-1]["position"]
    is_subchunk = len(part_sentences) < full_src_count
    times = [s["time"] for s in part_sentences if isinstance(s.get("time"), (int, float))]
    min_t = min(times) if times else None
    max_t = max(times) if times else None

    def keep_slide(slide):
        if not is_subchunk:
            return True
        mp = slide.get("matched_positions") or []
        if mp:
            return any(lo_pos <= p <= hi_pos for p in mp)
        if min_t is not None and max_t is not None:
            end = slide["at"] + slide.get("seconds", 0)
            return end >= min_t - 5 and slide["at"] <= max_t + 5
        return True

    part_sections = []
    for sec in source["sections"]:
        recs = []
        for r in sec["recordings"]:
            if r["source"] != src:
                continue
            recs.append({**r, "slides": [sl for sl in r["slides"] if keep_slide(sl)]})
        if recs:
            part_sections.append({**sec, "recordings": recs})

    part_texts = {s["text"] for s in part_sentences}
    part_transcripts = []
    for t in review_input["published_transcripts"]:
        if t["recording"] not in recording_ids:
            continue
        if not is_subchunk:
            part_transcripts.append(t)
        else:
            lines = [
                line for line in t["lines"]
                if line["text"] in part_texts or (
                    min_t is not None and max_t is not None and min_t <= line["at"] <= max_t
                )
            ]
            part_transcripts.append({**t, "lines": lines})

    part_nodes = {nid: node for nid, node in source["nodes"].items()
                  if any(p in pos_set for p in node.get("at", []))}
    part_edges = [e for e in source["edges"]
                  if e.get("from_id") in part_nodes or e.get("to_id") in part_nodes]
    return {
        "review_scope": {
            **scope_meta,
            "source": src,
            "positions": [lo_pos, hi_pos],
            "note": "本單元材料較長，已按單堂或連續段落無損分段送審；只核對本段口述、逐字稿與本段候選入口，"
                    "並對照 other_recording_candidates 檢查有無重複立題。"
                    "若候選入口的 positions 延伸至本段範圍之外，其餘部分會在相鄰分片核對，勿因分段邊界誤判缺漏首尾。",
            "other_recording_candidates": [
                {k: e[k] for k in ("id", "title", "verses", "source", "positions", "extension_of") if k in e}
                for e in other_candidates
            ],
        },
        "source": {
            **source,
            "reading_matches": [m for m in source["reading_matches"] if m["position"] in pos_set],
            "sections": part_sections,
            "nodes": part_nodes,
            "edges": part_edges,
            "question_states": [q for q in source["question_states"] if q.get("question_id") in part_nodes],
            "sentences": part_sentences,
        },
        "published_transcripts": part_transcripts,
        "candidate": part_candidates,
    }


def _split_recording_chunks(review_input, src, part_sentences, part_candidates, all_candidates, depth=0):
    """Fit a single recording into <= REVIEW_MAX_BYTES, splitting only between candidate spans."""
    full_count = sum(1 for s in review_input["source"]["sentences"] if s["source"] == src)
    part_ids = {id(e) for e in part_candidates}
    other_candidates = [e for e in all_candidates if id(e) not in part_ids]
    part_input = _build_review_slice(
        review_input, src, part_sentences, full_count, part_candidates, other_candidates, {"chunk_depth": depth}
    )
    try:
        return [(src, review_payload(part_input))]
    except ValueError:
        if depth >= 3 or len(part_sentences) < 2:
            raise
    intervals = sorted((e["positions"][0], e["positions"][1]) for e in part_candidates if e.get("positions"))
    valid_cuts = [
        idx for idx in range(1, len(part_sentences))
        if not any(a <= part_sentences[idx - 1]["position"] and part_sentences[idx]["position"] <= b
                   for a, b in intervals)
    ]
    cut = (min(valid_cuts, key=lambda idx: abs(idx - len(part_sentences) / 2))
           if valid_cuts else len(part_sentences) // 2)
    left_sents, right_sents = part_sentences[:cut], part_sentences[cut:]
    left_lo, left_hi = left_sents[0]["position"], left_sents[-1]["position"]
    right_lo, right_hi = right_sents[0]["position"], right_sents[-1]["position"]
    left_cands = [e for e in part_candidates
                  if not e.get("positions") or (e["positions"][0] <= left_hi and e["positions"][1] >= left_lo)]
    right_cands = [e for e in part_candidates
                   if e.get("positions") and e["positions"][0] <= right_hi and e["positions"][1] >= right_lo]
    return (
        _split_recording_chunks(review_input, src, left_sents, left_cands, all_candidates, depth + 1)
        + _split_recording_chunks(review_input, src, right_sents, right_cands, all_candidates, depth + 1)
    )


def review_payloads(review_input, *, prefix="review"):
    """Return one payload when it fits, or lossless per-recording / per-segment slices."""
    try:
        return [(prefix, None, review_payload(review_input))]
    except ValueError:
        pass
    source = review_input["source"]
    sources = list(dict.fromkeys(s["source"] for s in source["sentences"]))
    if not sources:
        raise ValueError("完整審閱材料超出可驗證的傳送範圍，未送出")
    raw_slices = []
    covered_recordings = set()
    covered_candidates = 0
    all_candidates = review_input["candidate"]
    for src in sources:
        recording_ids = {r["recording"] for sec in source["sections"]
                         for r in sec["recordings"] if r["source"] == src}
        covered_recordings |= recording_ids
        part_sentences = [s for s in source["sentences"] if s["source"] == src]
        part_candidates = [e for e in all_candidates if e["source"] == src]
        covered_candidates += len(part_candidates)
        raw_slices.extend(_split_recording_chunks(review_input, src, part_sentences, part_candidates, all_candidates))
    all_recordings = {t["recording"] for t in review_input["published_transcripts"]}
    if covered_recordings != all_recordings or covered_candidates != len(all_candidates):
        raise ValueError("分堂審閱無法無損涵蓋全部錄音與候選，未送出")
    return [(f"{prefix}-{index}", label, payload) for index, (label, payload) in enumerate(raw_slices, 1)]


def _run_review(reviewer, directory, review_input, *, prefix="review"):
    """Run one review pass (single or lossless per-recording). Unclassified issues fail closed to major."""
    slices = review_payloads(review_input, prefix=prefix)
    all_approved = True
    findings = []
    for subdir, label, payload in slices:
        response = RecordedClient(reviewer, directory / subdir, once=True).generate_json(
            REVIEW_PROMPT, payload, Review.model_json_schema())
        part = Review.model_validate(response)
        tag = f"[{label}] " if label else ""
        part_findings = [
            ReviewFinding(severity=f.severity, detail=f"{tag}{f.detail}")
            for f in part.findings
        ]
        if part.issues and not part.findings:
            part_findings.extend(ReviewFinding(severity="major", detail=f"{tag}{text}") for text in part.issues)
        if not part.approved or part_findings:
            all_approved = False
            findings.extend(part_findings or [ReviewFinding(severity="major", detail=f"{tag}獨立核對未通過")])
    issues = [f.detail for f in findings]
    return Review(approved=all_approved and not findings, findings=findings, issues=issues)


def _previous_unit_context(data, release):
    """Return lightweight preceding-unit metadata from the series segmentation when available."""
    seg_path = data / "unit_argument_series" / release.series / "segmentation.json"
    if not seg_path.is_file():
        return None
    units = json.loads(seg_path.read_text()).get("units", [])
    index = next((i for i, u in enumerate(units) if u.get("unit_id") == release.unit), None)
    if not index:
        return None
    prev = units[index - 1]
    prev_id = prev.get("unit_id", "")
    prev_row = catalog(data).get(release.series, {}).get(prev_id, {})
    return {
        "unit": prev_id,
        "passage": prev.get("passage", ""),
        "chapter": prev_row.get("chapter", ""),
        "title": prev_row.get("title", ""),
    }


@dataclass
class _PreparedUnit:
    release: StudyRelease
    directory: Path
    scope: dict
    graph: dict
    audio: dict
    verses: dict
    prev_unit: dict | None
    packet: dict
    published_transcripts: list
    fingerprint: str


@dataclass
class _SelectTask:
    release: StudyRelease
    prepared: _PreparedUnit | None = None
    round_idx: int = 0
    feedback: dict | None = None
    initial_verdict: Review | None = None


@dataclass
class _ReviewTask:
    prepared: _PreparedUnit
    selection: dict
    compiled: dict
    round_idx: int = 0
    initial_verdict: Review | None = None


class _ReadOnlyRecordedClient:
    """Replay a previously recorded answer without writing to disk or calling any LLM."""

    def __init__(self, model: str, directory: Path):
        self.model = model
        self.directory = directory

    def generate_json(self, system, prompt, schema):
        request = {"system": system, "user": prompt, "schema": schema, "model": self.model}
        root = self.directory / digest(request)
        target = root / "request.json"
        saved = root / "answer.json"
        if not target.is_file() or not saved.is_file():
            raise LookupError("cache-miss")
        if json.loads(target.read_text()) != request:
            raise LookupError("cache-miss")
        return json.loads(saved.read_text())


def _saved_request_model(directory: Path, subdir: str) -> str | None:
    target = directory / subdir
    if not target.is_dir():
        return None
    for req_path in sorted(target.glob("*/request.json")):
        if req_path.with_name("answer.json").is_file():
            try:
                return json.loads(req_path.read_text()).get("model")
            except (OSError, ValueError):
                return None
    return None


def _inputs_fingerprint(frozen: dict) -> str:
    graph = frozen.get("graph")
    if isinstance(graph, dict) and isinstance(graph.get("edges"), list):
        edges = sorted(
            graph["edges"],
            key=lambda e: (
                e.get("from_id", ""),
                e.get("to_id", ""),
                e.get("relation", ""),
                e.get("reason", ""),
                tuple(e.get("at") or []),
            ),
        )
        frozen = {**frozen, "graph": {**graph, "edges": edges}}
    return digest(frozen)


def _prepare_unit(data, release):
    directory = release.directory(data)
    row = current(data, release)
    is_published = not (row or {}).get("staged_only")
    try:
        scope, graph, audio, verses = preview_inputs(data, release.series, release.version, published=is_published)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        set_state(data, release, "waiting_source", str(exc))
        return None
    prev_unit = _previous_unit_context(data, release)
    packet = study_packet(scope, graph, audio, verses, previous_unit=prev_unit)
    # Require each published recording to share an anchor with the applied argument.
    recordings = {r["source_id"] for s in audio["sections"] for r in s["sermons"]}
    matched = {r["recording"] for s in packet["sections"] for r in s["recordings"]
               if any(slide["matched_positions"] for slide in r["slides"])}
    if scope["unit"] != release.unit or matched != recordings or not matched:
        set_state(data, release, "waiting_source", "論證來源與聆聽快照無法逐錄音對齊")
        return None
    frozen = {"snapshot": release.version, "scope": scope, "graph": graph, "audio": audio, "verses": verses}
    fingerprint = _inputs_fingerprint(frozen)
    frozen_path = directory / "inputs.json"
    if frozen_path.is_file() and _inputs_fingerprint(json.loads(frozen_path.read_text())) != fingerprint:
        set_state(data, release, "source_changed", "已保存的論證或來源版本已變更")
        return None
    if not frozen_path.exists():
        write_json(frozen_path, frozen)
    published_transcripts = [
        {"section": s["passage"], "recording": r["source_id"], "lines": r["transcript"]}
        for s in audio["sections"] for r in s["sermons"]
    ]
    return _PreparedUnit(
        release=release,
        directory=directory,
        scope=scope,
        graph=graph,
        audio=audio,
        verses=verses,
        prev_unit=prev_unit,
        packet=packet,
        published_transcripts=published_transcripts,
        fingerprint=fingerprint,
    )


def _select_stage(data, prepared, generator, *, round_idx=0, feedback=None):
    if round_idx == 0:
        set_state(data, prepared.release, "preparing")
    subdir = "selection" if round_idx == 0 else f"selection-rev{round_idx}"
    try:
        selection = extract_entries(
            prepared.scope, prepared.graph, prepared.audio, prepared.verses,
            RecordedClient(generator, prepared.directory / subdir, once=True),
            feedback=feedback,
            previous_unit=prepared.prev_unit,
        )
    except ValueError as exc:
        set_state(data, prepared.release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
        return None
    try:
        compiled = {**compile_passage(selection, prepared.graph, prepared.audio, prepared.verses), "text": prepared.verses}
    except ValueError as compile_exc:
        if round_idx != 0:
            set_state(data, prepared.release, "review_required", str(compile_exc))
            return None
        try:
            repair_feedback = {
                "previous_entries": selection["entries"],
                "major_issues": [
                    f"程式編譯檢核失敗（{compile_exc}）：請修正對應入口的節點、經節或起訖句號，使所有入口嚴格符合結構限制；"
                    "若某區間內完全沒有任何論證圖節點，則該區間不可單獨成題，應併入相鄰入口或移除該入口（切勿填入空白或不存在的節點 ID）。"
                ],
                "minor_issues": [],
            }
            selection = extract_entries(
                prepared.scope, prepared.graph, prepared.audio, prepared.verses,
                RecordedClient(generator, prepared.directory / "selection-compile-fix", once=True),
                feedback=repair_feedback,
                previous_unit=prepared.prev_unit,
            )
            compiled = {**compile_passage(selection, prepared.graph, prepared.audio, prepared.verses), "text": prepared.verses}
        except ValueError as exc:
            set_state(data, prepared.release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
            return None
    if current(data, prepared.release) is None:
        return None
    return selection, compiled


def _review_stage(
    data,
    prepared,
    selection,
    compiled,
    reviewer,
    verify,
    *,
    round_idx=0,
    initial_verdict=None,
    generator_model=None,
):
    review_input = {
        "source": prepared.packet,
        "published_transcripts": prepared.published_transcripts,
        "candidate": compiled["entries"],
    }
    prefix = "review" if round_idx == 0 else f"review-rev{round_idx}"
    try:
        verdict = _run_review(reviewer, prepared.directory, review_input, prefix=prefix)
    except ValueError as exc:
        set_state(data, prepared.release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
        return "done", None
    if not verdict.approved or verdict.findings or verdict.issues:
        minor_only = bool(verdict.findings) and all(f.severity == "minor" for f in verdict.findings)
        if round_idx == 0 or (round_idx == 1 and minor_only):
            # Allow round-0 revision for major/minor findings, and one final minor-only
            # polish round (rev2) if round-1 resolved all major issues.
            if current(data, prepared.release) is None:
                return "done", None
            major_issues = [f.detail for f in verdict.findings if f.severity == "major"]
            minor_issues = [f.detail for f in verdict.findings if f.severity == "minor"]
            if not major_issues and not minor_issues:
                major_issues = list(verdict.issues)
            return "revise", {
                "initial_verdict": initial_verdict or verdict,
                "feedback": {
                    "previous_entries": selection["entries"],
                    "major_issues": major_issues,
                    "minor_issues": minor_issues,
                },
            }
        set_state(data, prepared.release, "review_required", "；".join(verdict.issues) or "修訂後獨立核對仍未通過")
        return "done", None
    row = current(data, prepared.release)
    if row is None:
        return "done", None
    is_published = not row.get("staged_only")
    new_scope, new_graph, new_audio, new_verses = preview_inputs(
        data, prepared.release.series, prepared.release.version, published=is_published
    )
    if _inputs_fingerprint({"snapshot": prepared.release.version, "scope": new_scope, "graph": new_graph,
                           "audio": new_audio, "verses": new_verses}) != prepared.fingerprint:
        set_state(data, prepared.release, "source_changed", "核對期間論證或來源版本已變更")
        return "done", None
    receipt = {
        "schema_version": "scripture-study-auto-review.v1",
        "version": prepared.release.version,
        "inputs_sha256": prepared.fingerprint,
        "candidate_sha256": digest(selection),
        "review_input_sha256": digest(review_input),
        "compiled_sha256": digest(compiled),
        "review": verdict.model_dump(),
        "models": [generator_model or "gpt-6.1-sol", reviewer.model],
    }
    if initial_verdict is not None:
        receipt["initial_review"] = initial_verdict.model_dump()
        receipt["revision_count"] = round_idx
    if is_published:
        if published_row := publish_study(data, prepared.release, compiled, receipt):
            read_result(data, prepared.release, published_row, verify)
    else:
        write_json(prepared.directory / "staged-review-receipt.json", receipt)
        write_json(study_path(data, prepared.release.series, prepared.release.version), selection)
        set_state(data, prepared.release, "staged")
    return "done", None


def process(data, release, generator, reviewer, verify):
    row = current(data, release)
    if row is None or state(data, release)["status"] in TERMINAL:
        return
    if row.get("study_receipt"):
        read_result(data, release, row, verify)
        return
    prepared = _prepare_unit(data, release)
    if prepared is None:
        return
    selected = _select_stage(data, prepared, generator, round_idx=0)
    if selected is None:
        return
    selection, compiled = selected
    outcome, payload = _review_stage(
        data, prepared, selection, compiled, reviewer, verify,
        round_idx=0, initial_verdict=None,
        generator_model=getattr(generator, "model", None),
    )
    round_idx = 0
    while outcome == "revise" and round_idx < 2:
        round_idx += 1
        revised = _select_stage(data, prepared, generator, round_idx=round_idx, feedback=payload["feedback"])
        if revised is None:
            return
        selection, compiled = revised
        outcome, payload = _review_stage(
            data, prepared, selection, compiled, reviewer, verify,
            round_idx=round_idx, initial_verdict=payload["initial_verdict"],
            generator_model=getattr(generator, "model", None),
        )


_DEFAULT_PROCESS = process


def write_triage_summary(data, series):
    """Write a concise RCA triage summary for any non-published study units in `series`."""
    rows = catalog(data).get(series, {})
    issues = []
    ready_count = 0
    rev1_recovered = 0
    for unit, row in sorted(rows.items()):
        if not row.get("study_prepare"):
            continue
        rel = StudyRelease(series, unit, row["version"])
        st = state(data, rel)
        status = st.get("status") or ("published" if row.get("study") else "queued")
        directory = rel.directory(data)
        if status in {"published", "no_entries", "staged", "staged_published"} or row.get("study"):
            ready_count += 1
            if (directory / "selection-rev1").is_dir():
                rev1_recovered += 1
            continue
        candidate_note = ""
        ans = next((directory / "selection").rglob("answer.json"), None) if (directory / "selection").is_dir() else None
        if ans and ans.is_file():
            try:
                entries = json.loads(ans.read_text()).get("entries") or []
                candidate_note = (
                    f"{len(entries)} entries: "
                    + ", ".join(f"{e.get('id')} v{e.get('verses')} p{e.get('positions')}" for e in entries[:4])
                ) if entries else "0 entries (empty)"
            except (OSError, ValueError):
                candidate_note = "unreadable selection"
        detail = str(st.get("detail") or "").replace("|", "/").replace("\n", " ")
        issues.append(f"| {unit} | `{status}` | {candidate_note} | {detail} | `{directory}` |")

    out_dir = preview_root(data) / "study" / series
    out_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
    first_pass = max(0, ready_count - rev1_recovered)
    lines = [
        f"# 查經入口自動生成 Triage 摘要：{series}",
        "",
        f"- 更新時間：`{datetime.now(timezone.utc).isoformat()}`",
        f"- 完成進度：**{ready_count} / {sum(1 for r in rows.values() if r.get('study_prepare'))}**（首輪通過：{first_pass}，經 rev1 修訂通過：{rev1_recovered}）",
        "",
    ]
    if not issues:
        lines.append("所有單元皆已通過獨立核對並上線，無待 RCA 項目。")
    else:
        lines.extend([
            "## 待 RCA / 未完成清單",
            "",
            "| 單元 | 狀態 | 候選摘要 | 審核／錯誤說明 | 工作目錄 |",
            "| --- | --- | --- | --- | --- |",
            *issues,
        ])
    out_path = out_dir / "triage-summary.md"
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def _clone_clients_for_thread(clients, *, wait_on_quota=False):
    """Give each worker thread its own subscription client instances to avoid shared mutable state."""
    if clients is None:
        return None
    gen, rev = clients
    rev_inner = getattr(rev, "inner", rev)
    if getattr(rev_inner, "backend", None) == "agy_subscription" and getattr(gen, "model", None):
        return study_clients(rev.model, wait_on_quota=wait_on_quota)
    return clients


def _clamp_workers(value, default):
    raw = default if value is None else value
    return max(1, min(int(raw or 1), MAX_WORKERS))


def run(
    data,
    *,
    clients=None,
    client_factory=None,
    verify=check_public,
    workers=None,
    select_workers=None,
    review_workers=None,
    phase="all",
    series_filter=None,
    wait_on_quota=False,
):
    if phase not in {"all", "select", "review"}:
        raise ValueError(f"Unsupported phase: {phase}")
    root = preview_root(data)
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    s_workers = _clamp_workers(select_workers if select_workers is not None else workers, DEFAULT_SELECT_WORKERS)
    r_workers = _clamp_workers(review_workers if review_workers is not None else workers, DEFAULT_REVIEW_WORKERS)
    allowed_series = set(series_filter) if series_filter else None

    if (target := active_release_handoff_target(REPO_ROOT)) is not None:
        LOG.info("Active release switched to %s; handing off study worker", target)
        wake(data)
        return

    with (root / "study-worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        jobs = [
            StudyRelease(series, unit, row["version"])
            for series, rows in catalog(data).items()
            if allowed_series is None or series in allowed_series
            for unit, row in rows.items()
            if row.get("study_prepare")
        ]
        seen_jobs = set(jobs)
        for staged_rel in _staged_jobs(data, allowed_series):
            if staged_rel not in seen_jobs:
                jobs.append(staged_rel)
                seen_jobs.add(staged_rel)
        if not jobs:
            return
        thread_local = threading.local()

        def _get_clients():
            if client_factory is not None:
                pair = getattr(thread_local, "clients", None)
                if pair is None:
                    pair = client_factory()
                    thread_local.clients = pair
                return pair
            if (s_workers > 1 or r_workers > 1) and len(jobs) > 1:
                pair = getattr(thread_local, "clients", None)
                if pair is None:
                    pair = _clone_clients_for_thread(clients, wait_on_quota=wait_on_quota)
                    thread_local.clients = pair
                return pair
            return clients

        # Preserve monkeypatched process() hook used by legacy unit tests.
        if process is not _DEFAULT_PROCESS:
            legacy_workers = _clamp_workers(workers, DEFAULT_WORKERS)

            def _run_legacy(release):
                if state(data, release)["status"] in TERMINAL:
                    return
                row = current(data, release)
                if row is None:
                    return
                try:
                    if row.get("study_receipt"):
                        read_result(data, release, row, verify)
                    else:
                        pair = _get_clients()
                        if pair is None:
                            set_state(data, release, "waiting_eval", "自動查經入口 Eval 尚未啟用")
                        else:
                            process(data, release, *pair, verify)
                except Exception as exc:
                    LOG.exception("Study preparation failed for %s/%s/%s", release.series, release.unit, release.version)
                    set_state(data, release, "retry_pending", f"背景程序發生 {type(exc).__name__}，詳見工作日誌")

            if legacy_workers == 1 or len(jobs) <= 1:
                for release in jobs:
                    _run_legacy(release)
            else:
                with ThreadPoolExecutor(max_workers=legacy_workers) as pool:
                    list(pool.map(_run_legacy, jobs))
        else:
            select_q: queue.Queue[_SelectTask | None] = queue.Queue()
            review_q: queue.Queue[_ReviewTask | None] = queue.Queue()
            in_flight = 0
            done_cond = threading.Condition()

            def _finish_one():
                nonlocal in_flight
                with done_cond:
                    in_flight -= 1
                    if in_flight == 0:
                        done_cond.notify_all()

            # Pre-triage jobs: public readbacks run immediately; cached selections bypass Select pool.
            for release in jobs:
                if state(data, release)["status"] in TERMINAL:
                    continue
                row = current(data, release)
                if row is None:
                    continue
                if row.get("study_receipt"):
                    try:
                        read_result(data, release, row, verify)
                    except Exception as exc:
                        LOG.exception("Public readback failed for %s/%s/%s", release.series, release.unit, release.version)
                        set_state(data, release, "retry_pending", f"背景程序發生 {type(exc).__name__}，詳見工作日誌")
                    continue
                if clients is None and client_factory is None:
                    set_state(data, release, "waiting_eval", "自動查經入口 Eval 尚未啟用")
                    continue

                saved_model = _saved_request_model(release.directory(data), "selection")
                gen_model = getattr(clients[0], "model", None) if clients is not None else saved_model
                if phase in {"all", "review"} and saved_model and gen_model and saved_model == gen_model:
                    prepared = _prepare_unit(data, release)
                    if prepared is None:
                        continue
                    try:
                        cached_sel = extract_entries(
                            prepared.scope, prepared.graph, prepared.audio, prepared.verses,
                            _ReadOnlyRecordedClient(gen_model, prepared.directory / "selection"),
                            previous_unit=prepared.prev_unit,
                        )
                        cached_compiled = {
                            **compile_passage(cached_sel, prepared.graph, prepared.audio, prepared.verses),
                            "text": prepared.verses,
                        }
                    except LookupError:
                        # Cache miss: fall through to Select pool when phase == "all".
                        if phase == "review":
                            continue
                        in_flight += 1
                        select_q.put(_SelectTask(release=release, prepared=prepared, round_idx=0))
                    except ValueError as exc:
                        set_state(
                            data, release,
                            "call_unresolved" if "One-shot request" in str(exc) else "review_required",
                            str(exc),
                        )
                    else:
                        if current(data, release) is not None:
                            in_flight += 1
                            review_q.put(_ReviewTask(prepared=prepared, selection=cached_sel, compiled=cached_compiled, round_idx=0))
                    continue

                if phase == "review":
                    continue
                in_flight += 1
                select_q.put(_SelectTask(release=release, round_idx=0))

            if in_flight > 0:
                def _select_worker():
                    while True:
                        task = select_q.get()
                        if task is None:
                            select_q.task_done()
                            return
                        try:
                            pair = _get_clients()
                            if pair is None:
                                set_state(data, task.release, "waiting_eval", "自動查經入口 Eval 尚未啟用")
                                _finish_one()
                                continue
                            generator, _ = pair
                            prepared = task.prepared if task.prepared is not None else _prepare_unit(data, task.release)
                            if prepared is None:
                                _finish_one()
                                continue
                            selected = _select_stage(
                                data, prepared, generator,
                                round_idx=task.round_idx,
                                feedback=task.feedback,
                            )
                            if selected is None:
                                _finish_one()
                                continue
                            selection, compiled = selected
                            if phase == "select":
                                set_state(data, prepared.release, "selected")
                                _finish_one()
                                continue
                            review_q.put(_ReviewTask(
                                prepared=prepared,
                                selection=selection,
                                compiled=compiled,
                                round_idx=task.round_idx,
                                initial_verdict=task.initial_verdict,
                            ))
                        except Exception as exc:
                            LOG.exception(
                                "Study selection failed for %s/%s/%s",
                                task.release.series, task.release.unit, task.release.version,
                            )
                            set_state(data, task.release, "retry_pending", f"背景程序發生 {type(exc).__name__}，詳見工作日誌")
                            _finish_one()
                        finally:
                            select_q.task_done()

                def _review_worker():
                    while True:
                        task = review_q.get()
                        if task is None:
                            review_q.task_done()
                            return
                        try:
                            pair = _get_clients()
                            if pair is None:
                                set_state(data, task.prepared.release, "waiting_eval", "自動查經入口 Eval 尚未啟用")
                                _finish_one()
                                continue
                            generator, reviewer = pair
                            outcome, payload = _review_stage(
                                data, task.prepared, task.selection, task.compiled,
                                reviewer, verify,
                                round_idx=task.round_idx,
                                initial_verdict=task.initial_verdict,
                                generator_model=getattr(generator, "model", None),
                            )
                            if outcome == "revise":
                                if phase == "review":
                                    set_state(
                                        data, task.prepared.release, "minor_revision_pending",
                                        "；".join(payload["feedback"]["minor_issues"]),
                                    )
                                    _finish_one()
                                else:
                                    select_q.put(_SelectTask(
                                        release=task.prepared.release,
                                        prepared=task.prepared,
                                        round_idx=task.round_idx + 1,
                                        feedback=payload["feedback"],
                                        initial_verdict=payload["initial_verdict"],
                                    ))
                            else:
                                _finish_one()
                        except Exception as exc:
                            LOG.exception(
                                "Study review failed for %s/%s/%s",
                                task.prepared.release.series, task.prepared.release.unit, task.prepared.release.version,
                            )
                            set_state(data, task.prepared.release, "retry_pending", f"背景程序發生 {type(exc).__name__}，詳見工作日誌")
                            _finish_one()
                        finally:
                            review_q.task_done()

                s_threads = (
                    [threading.Thread(target=_select_worker, daemon=True) for _ in range(s_workers)]
                    if phase in {"all", "select"} else []
                )
                r_threads = (
                    [threading.Thread(target=_review_worker, daemon=True) for _ in range(r_workers)]
                    if phase in {"all", "review"} else []
                )
                for t in s_threads + r_threads:
                    t.start()
                with done_cond:
                    while in_flight > 0:
                        done_cond.wait()
                for _ in s_threads:
                    select_q.put(None)
                for _ in r_threads:
                    review_q.put(None)
                for t in s_threads + r_threads:
                    t.join()

        for series in sorted({j.series for j in jobs}):
            try:
                write_triage_summary(data, series)
            except OSError:
                LOG.exception("Failed writing study triage summary for %s", series)


def backfill(data, series, chapters):
    """Enroll explicitly selected current chapters without changing listening data."""
    dest = preview_root(data) / "published"
    with _CATALOG_THREAD_LOCK, (dest / "catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = catalog(data)
        rows = records.get(series, {})
        available = {int(row["chapter"].split("-")[1]) for row in rows.values()}
        if not chapters <= available:
            raise ValueError("指定章尚未發布聆聽")
        for row in rows.values():
            if int(row["chapter"].split("-")[1]) in chapters and "study" not in row:
                row["study_prepare"] = True
        write_json(dest / "catalog.json", records)


def retry_units(data, series, units):
    """Archive previous study attempts for selected units and re-queue them for fresh processing."""
    dest = preview_root(data) / "published"
    versions = {}
    with _CATALOG_THREAD_LOCK, (dest / "catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = catalog(data)
        rows = records.get(series, {})
        missing = [u for u in units if u not in rows]
        if missing:
            raise ValueError(f"指定單元尚未發布聆聽：{', '.join(missing)}")
        for unit in units:
            row = rows[unit]
            versions[unit] = row["version"]
            for key in ("study", "study_input", "study_receipt"):
                row.pop(key, None)
            row["study_prepare"] = True
        write_json(dest / "catalog.json", records)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for unit, version in versions.items():
        directory = StudyRelease(series, unit, version).directory(data)
        if not directory.is_dir():
            continue
        items = [p for p in directory.iterdir()
                 if p.name == "status.json" or p.name.startswith(("selection", "review"))]
        if not items:
            continue
        archive = directory / f"archive-{stamp}"
        archive.mkdir(exist_ok=True)
        for item in items:
            shutil.move(str(item), str(archive / item.name))


def series_study_status(data, series_keys, unit_count: int = 0) -> dict | None:
    """Summarize Stage 3 scripture-study progress for a series from catalog & status files."""
    if isinstance(series_keys, str):
        keys = [series_keys]
    else:
        keys = [k for k in series_keys if k]
    if not keys:
        return None
    cat = catalog(data)
    series_name = next((k for k in keys if k in cat), None)
    if not series_name:
        return None
    rows = cat.get(series_name) or {}
    if not rows:
        return None

    counts = {
        "published": 0,
        "no_entries": 0,
        "staged": 0,
        "running": 0,
        "queued": 0,
        "needs_attention": 0,
        "waiting_source": 0,
    }
    for unit, row in rows.items():
        version = row.get("version")
        st_name = ""
        if version:
            st_file = StudyRelease(series_name, unit, version).directory(data) / "status.json"
            if st_file.is_file():
                try:
                    st_name = str(json.loads(st_file.read_text()).get("status") or "")
                except (OSError, ValueError):
                    st_name = ""
        if st_name in ("review_required", "source_changed", "call_unresolved"):
            counts["needs_attention"] += 1
        elif st_name == "waiting_source":
            counts["waiting_source"] += 1
        elif st_name == "no_entries":
            counts["no_entries"] += 1
        elif st_name == "published" or (row.get("study") and not row.get("staged_only")):
            counts["published"] += 1
        elif st_name in ("staged", "staged_published"):
            counts["staged"] += 1
        elif st_name == "preparing":
            counts["running"] += 1
        elif st_name == "retry_pending" or row.get("study_prepare"):
            counts["queued"] += 1

    total = max(int(unit_count or 0), len(rows))
    done_count = counts["published"] + counts["no_entries"]
    ready_count = done_count + counts["staged"]
    if counts["needs_attention"] > 0:
        status = "needs_attention"
    elif counts["waiting_source"] > 0:
        status = "waiting_source"
    elif counts["running"] > 0:
        status = "running"
    elif counts["queued"] > 0:
        status = "queued"
    elif done_count >= total:
        status = "published"
    elif ready_count >= total:
        status = "completed"
    else:
        status = "not_started"

    return {
        "status": status,
        "unit_count": total,
        "done_count": done_count,
        "published_count": counts["published"],
        "no_entries_count": counts["no_entries"],
        "staged_count": counts["staged"],
        "running_count": counts["running"],
        "queued_count": counts["queued"],
        "needs_attention_count": counts["needs_attention"],
        "waiting_source_count": counts["waiting_source"],
    }


REVIEW_MODEL = "gemini-4-neon-high"


def study_clients(reviewer, *, wait_on_quota=False):
    from backend.pipeline.agy_subscription_client import AgySubscriptionClient
    from backend.pipeline.chapter_exposition import chapter_client

    if reviewer != REVIEW_MODEL:
        raise ValueError(f"查經獨立核對需使用 Antigravity 訂閱 {REVIEW_MODEL}")
    gen = chapter_client("gpt-6.1-sol")
    rev = AgySubscriptionClient(model=reviewer)
    if wait_on_quota:
        from backend.pipeline.series_unit_pipeline import QuotaWaitingClient
        gen = QuotaWaitingClient(gen)
        rev = QuotaWaitingClient(rev)
    return gen, rev


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--backfill", nargs="+", metavar=("SERIES", "CHAPTER"))
    parser.add_argument("--retry", nargs="+", metavar=("SERIES", "UNIT"))
    parser.add_argument("--series", nargs="*", default=None, help="Limit processing to specific series IDs")
    parser.add_argument("--phase", choices=["all", "select", "review"], default="all",
                        help="Pipeline phase: all (pipelined select+review), select only, or review only")
    parser.add_argument("--workers", type=int, default=None,
                        help=f"Set both select and review workers (1..{MAX_WORKERS}, default {DEFAULT_WORKERS})")
    parser.add_argument("--select-workers", type=int, default=None,
                        help=f"Parallel GPT selection workers (1..{MAX_WORKERS}, default {DEFAULT_SELECT_WORKERS})")
    parser.add_argument("--review-workers", type=int, default=None,
                        help=f"Parallel Gemini review workers (1..{MAX_WORKERS}, default {DEFAULT_REVIEW_WORKERS})")
    parser.add_argument("--wait-on-quota", action="store_true",
                        help="Sleep until quota reset and retry transient subscription errors")
    args = parser.parse_args()
    data = (args.data or data_base_dir()).resolve()
    if args.backfill:
        series, *chapters = args.backfill
        if not chapters:
            parser.error("--backfill requires at least one chapter")
        backfill(data, series, {int(ch) for ch in chapters})
    if args.retry:
        series, *units = args.retry
        if not units:
            parser.error("--retry requires at least one unit")
        retry_units(data, series, units)
    clients = None
    reviewer = os.getenv("WANG_STUDY_EVAL_APPROVED_REVIEWER")
    if reviewer:
        clients = study_clients(reviewer, wait_on_quota=args.wait_on_quota)
    extra = {}
    if args.workers is not None:
        extra["workers"] = args.workers
    if args.select_workers is not None:
        extra["select_workers"] = args.select_workers
    if args.review_workers is not None:
        extra["review_workers"] = args.review_workers
    if args.phase != "all":
        extra["phase"] = args.phase
    if args.series:
        extra["series_filter"] = args.series
    if args.wait_on_quota:
        extra["wait_on_quota"] = True
    if extra:
        run(data, clients=clients, **extra)
    else:
        run(data, clients=clients)


if __name__ == "__main__":
    main()
