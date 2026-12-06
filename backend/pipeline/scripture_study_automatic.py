"""Prepare study entries from already committed listening releases."""
import argparse
import fcntl
import json
import logging
import os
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

LOG = logging.getLogger(__name__)
PUBLIC_URL = "https://dallas-hlc.org"
REVIEW_PROMPT = """獨立核對候選查經入口。對照完整口述、經文、論證和原聲範圍。
檢查是否漏掉完整釋經、誤併、過度切分、掛錯經節、欠缺起聽語境或收束、標題或導讀超出原話。
逐題核對是否重列同一講解，並從讀經和解說確認主解段落首尾，檢查有無漏掉收束經節或納入旁引。
章號、投影片、單元標題與旁引僅供定位。只收錄實際展開目標經文的講解；但若講者由目標經文直接引出核心神學命題或爭議，並藉他卷經文持續論證、回應本段主旨，此類回扣本段主旨的專題展開屬於本段有效內容，應收錄為主入口延續或延伸入口，不可因援引他卷而誤判為無關旁引。
例證和僅短暫提到的內容不另設入口。空候選也須核實確無符合條件的講解。
每一項具體缺陷填入 findings（含 severity 與 detail，標明原句位置），issues 可留空：
- major（須停下檢查系統或提示詞）：非釋經／例證／短暫旁引誤建入口、將旁引他章掛到目標章或大範圍掛錯經節、遺漏整段獨立釋經、導讀嚴重超出或扭曲原話、切掉核心論證前提導致聽眾完全聽不懂、或誤併大段無關內容。
- minor（局部邊界微調，可給一次修正機會）：主解主題與經文方向正確，僅起聽或收束邊界差少許鋪墊句、相鄰過渡經節差一兩節、或標題導讀局部措辭需微調。
在合理連續譜內、不影響聽眾獨立聽懂與原話忠實度的細微偏好差異，不列為缺陷。
只有完整候選能發布時，approved 為 true 且 findings、issues 皆為空。"""
TERMINAL = {"published", "no_entries", "review_required", "source_changed"}
DEFAULT_WORKERS = 3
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


def wake(data):
    """Signal after catalog commit. A failed signal leaves the work recorded."""
    root = preview_root(data)
    try:
        with (root / "study-worker.log").open("ab") as log:
            subprocess.Popen(
                [sys.executable, "-m", __name__, "--data", str(data)],
                cwd=Path(__file__).resolve().parents[2], stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True,
            )
    except OSError:
        LOG.exception("Study work remains queued after listening publication")


def current(data, release):
    row = catalog(data).get(release.series, {}).get(release.unit, {})
    return row if row.get("version") == release.version and row.get("study_prepare") else None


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


def check_public(release, compiled):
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
        response = client.get("/api/public/original-audio/" + compiled["audio_passage"],
                              params={"source": "紐約靈命進深會"})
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


def process(data, release, generator, reviewer, verify):
    row = current(data, release)
    if row is None or state(data, release)["status"] in TERMINAL:
        return
    if row.get("study_receipt"):
        read_result(data, release, row, verify)
        return
    directory = release.directory(data)
    try:
        scope, graph, audio, verses = preview_inputs(data, release.series, release.version, published=True)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        set_state(data, release, "waiting_source", str(exc))
        return
    prev_unit = _previous_unit_context(data, release)
    packet = study_packet(scope, graph, audio, verses, previous_unit=prev_unit)
    # Require each published recording to share an anchor with the applied argument.
    recordings = {r["source_id"] for s in audio["sections"] for r in s["sermons"]}
    matched = {r["recording"] for s in packet["sections"] for r in s["recordings"]
               if any(slide["matched_positions"] for slide in r["slides"])}
    if scope["unit"] != release.unit or matched != recordings or not matched:
        set_state(data, release, "waiting_source", "論證來源與聆聽快照無法逐錄音對齊")
        return
    frozen = {"snapshot": release.version, "scope": scope, "graph": graph, "audio": audio, "verses": verses}
    fingerprint = digest(frozen)
    frozen_path = directory / "inputs.json"
    if frozen_path.is_file() and digest(json.loads(frozen_path.read_text())) != fingerprint:
        set_state(data, release, "source_changed", "已保存的論證或來源版本已變更")
        return
    if not frozen_path.exists():
        write_json(frozen_path, frozen)
    set_state(data, release, "preparing")
    try:
        selection = extract_entries(
            scope, graph, audio, verses,
            RecordedClient(generator, directory / "selection", once=True),
            previous_unit=prev_unit,
        )
        compiled = {**compile_passage(selection, graph, audio, verses), "text": verses}
    except ValueError as exc:
        set_state(data, release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
        return
    if current(data, release) is None:
        return
    published_transcripts = [
        {"section": s["passage"], "recording": r["source_id"], "lines": r["transcript"]}
        for s in audio["sections"] for r in s["sermons"]
    ]
    review_input = {"source": packet, "published_transcripts": published_transcripts, "candidate": compiled["entries"]}
    try:
        verdict = _run_review(reviewer, directory, review_input, prefix="review")
    except ValueError as exc:
        set_state(data, release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
        return
    initial_verdict = None
    if not verdict.approved or verdict.findings or verdict.issues:
        # Major issues stop immediately so we inspect system/prompt causes; minor-only issues get one revision.
        minor_only = bool(verdict.findings) and all(f.severity == "minor" for f in verdict.findings)
        if not minor_only:
            set_state(data, release, "review_required", "；".join(verdict.issues) or "獨立核對未通過")
            return
        if current(data, release) is None:
            return
        initial_verdict = verdict
        feedback = {"previous_entries": selection["entries"], "minor_issues": [f.detail for f in verdict.findings]}
        try:
            selection = extract_entries(
                scope, graph, audio, verses,
                RecordedClient(generator, directory / "selection-rev1", once=True),
                feedback=feedback,
                previous_unit=prev_unit,
            )
            compiled = {**compile_passage(selection, graph, audio, verses), "text": verses}
            review_input = {"source": packet, "published_transcripts": published_transcripts,
                            "candidate": compiled["entries"]}
            verdict = _run_review(reviewer, directory, review_input, prefix="review-rev1")
        except ValueError as exc:
            set_state(data, release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
            return
        if not verdict.approved or verdict.findings or verdict.issues:
            set_state(data, release, "review_required", "；".join(verdict.issues) or "局部修正後獨立核對仍未通過")
            return
    if current(data, release) is None:
        return
    new_scope, new_graph, new_audio, new_verses = preview_inputs(data, release.series, release.version, published=True)
    if digest({"snapshot": release.version, "scope": new_scope, "graph": new_graph,
               "audio": new_audio, "verses": new_verses}) != fingerprint:
        set_state(data, release, "source_changed", "核對期間論證或來源版本已變更")
        return
    receipt = {"schema_version": "scripture-study-auto-review.v1", "version": release.version,
               "inputs_sha256": fingerprint, "candidate_sha256": digest(selection),
               "review_input_sha256": digest(review_input), "compiled_sha256": digest(compiled),
               "review": verdict.model_dump(), "models": [generator.model, reviewer.model]}
    if initial_verdict is not None:
        receipt["initial_review"] = initial_verdict.model_dump()
        receipt["revision_count"] = 1
    if row := publish_study(data, release, compiled, receipt):
        read_result(data, release, row, verify)


def write_triage_summary(data, series):
    """Write a concise RCA triage summary for any non-published study units in `series`."""
    rows = catalog(data).get(series, {})
    issues = []
    ready_count = 0
    for unit, row in sorted(rows.items()):
        if not row.get("study_prepare"):
            continue
        rel = StudyRelease(series, unit, row["version"])
        st = state(data, rel)
        status = st.get("status") or ("published" if row.get("study") else "queued")
        if status in {"published", "no_entries"} or row.get("study"):
            ready_count += 1
            continue
        directory = rel.directory(data)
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
    lines = [
        f"# 查經入口自動生成 Triage 摘要：{series}",
        "",
        f"- 更新時間：`{datetime.now(timezone.utc).isoformat()}`",
        f"- 完成進度：**{ready_count} / {sum(1 for r in rows.values() if r.get('study_prepare'))}**",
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


def _clone_clients_for_thread(clients):
    """Give each worker thread its own subscription client instances to avoid shared mutable state."""
    if clients is None:
        return None
    gen, rev = clients
    if getattr(rev, "backend", None) == "agy_subscription" and getattr(gen, "model", None):
        return study_clients(rev.model)
    return clients


def run(data, *, clients=None, client_factory=None, verify=check_public, workers=DEFAULT_WORKERS):
    root = preview_root(data)
    if not (root / "published" / "catalog.json").is_file():
        return
    workers = max(1, min(int(workers or 1), MAX_WORKERS))
    with (root / "study-worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        jobs = [StudyRelease(series, unit, row["version"]) for series, rows in catalog(data).items()
                for unit, row in rows.items() if row.get("study_prepare")]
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
            if workers > 1 and len(jobs) > 1:
                pair = getattr(thread_local, "clients", None)
                if pair is None:
                    pair = _clone_clients_for_thread(clients)
                    thread_local.clients = pair
                return pair
            return clients

        def _run_one(release):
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

        if workers == 1 or len(jobs) <= 1:
            for release in jobs:
                _run_one(release)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(_run_one, jobs))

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


REVIEW_MODEL = "gemini-4-neon-high"


def study_clients(reviewer):
    from backend.pipeline.agy_subscription_client import AgySubscriptionClient
    from backend.pipeline.chapter_exposition import chapter_client

    if reviewer != REVIEW_MODEL:
        raise ValueError(f"查經獨立核對需使用 Antigravity 訂閱 {REVIEW_MODEL}")
    return chapter_client("gpt-6.1-sol"), AgySubscriptionClient(model=reviewer)


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--backfill", nargs="+", metavar=("SERIES", "CHAPTER"))
    parser.add_argument("--retry", nargs="+", metavar=("SERIES", "UNIT"))
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help=f"Parallel unit workers (1..{MAX_WORKERS}, default {DEFAULT_WORKERS})")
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
        clients = study_clients(reviewer)
    if args.workers == DEFAULT_WORKERS:
        run(data, clients=clients)
    else:
        run(data, clients=clients, workers=args.workers)


if __name__ == "__main__":
    main()
