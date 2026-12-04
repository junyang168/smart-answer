"""Prepare study entries from already committed listening releases."""
import argparse
import fcntl
import json
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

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
章號、投影片、單元標題與旁引僅供定位。只收錄實際展開目標經文的講解。
例證和僅短暫提到的內容不另設入口。空候選也須核實確無符合條件的講解。
issues 逐項記錄具體缺陷及原句位置。只有完整候選能發布時，approved 為 true 且 issues 為空。"""
TERMINAL = {"published", "no_entries", "review_required", "source_changed"}


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved: bool
    issues: list[str]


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
    with (dest / "catalog.lock").open("a") as lock:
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


def review_payloads(review_input):
    """Return one payload when it fits, or lossless per-recording slices for multi-lecture units."""
    try:
        return [("review", None, review_payload(review_input))]
    except ValueError:
        pass
    source = review_input["source"]
    sources = list(dict.fromkeys(s["source"] for s in source["sentences"]))
    if len(sources) <= 1:
        raise ValueError("完整審閱材料超出可驗證的傳送範圍，未送出")
    slices = []
    covered_recordings = set()
    covered_candidates = 0
    for index, src in enumerate(sources, 1):
        recording_ids = {r["recording"] for sec in source["sections"]
                         for r in sec["recordings"] if r["source"] == src}
        covered_recordings |= recording_ids
        part_sentences = [s for s in source["sentences"] if s["source"] == src]
        pos_set = {s["position"] for s in part_sentences}
        part_nodes = {nid: node for nid, node in source["nodes"].items()
                      if any(p in pos_set for p in node.get("at", []))}
        part_edges = [e for e in source["edges"]
                      if e.get("from_id") in part_nodes or e.get("to_id") in part_nodes]
        part_candidates = [e for e in review_input["candidate"] if e["source"] == src]
        covered_candidates += len(part_candidates)
        part_input = {
            "review_scope": {
                "part": index,
                "total": len(sources),
                "source": src,
                "note": "本單元跨多堂錄音，按單堂完整送審；只核對本堂口述、逐字稿與本堂候選入口，"
                        "並對照 other_recording_candidates 檢查有無跨堂重複立題。",
                "other_recording_candidates": [
                    {k: e[k] for k in ("id", "title", "verses", "source", "extension_of") if k in e}
                    for e in review_input["candidate"] if e["source"] != src
                ],
            },
            "source": {
                **source,
                "reading_matches": [m for m in source["reading_matches"] if m["position"] in pos_set],
                "sections": [{**sec, "recordings": [r for r in sec["recordings"] if r["source"] == src]}
                             for sec in source["sections"] if any(r["source"] == src for r in sec["recordings"])],
                "nodes": part_nodes,
                "edges": part_edges,
                "question_states": [q for q in source["question_states"] if q.get("question_id") in part_nodes],
                "sentences": part_sentences,
            },
            "published_transcripts": [t for t in review_input["published_transcripts"]
                                      if t["recording"] in recording_ids],
            "candidate": part_candidates,
        }
        slices.append((f"review-{index}", src, review_payload(part_input)))
    all_recordings = {t["recording"] for t in review_input["published_transcripts"]}
    if covered_recordings != all_recordings or covered_candidates != len(review_input["candidate"]):
        raise ValueError("分堂審閱無法無損涵蓋全部錄音與候選，未送出")
    return slices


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
    packet = study_packet(scope, graph, audio, verses)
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
        selection = extract_entries(scope, graph, audio, verses, RecordedClient(generator, directory / "selection", once=True))
        compiled = {**compile_passage(selection, graph, audio, verses), "text": verses}
    except ValueError as exc:
        set_state(data, release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
        return
    if current(data, release) is None:
        return
    review_input = {"source": packet, "published_transcripts": [
        {"section": s["passage"], "recording": r["source_id"], "lines": r["transcript"]}
        for s in audio["sections"] for r in s["sermons"]
    ], "candidate": compiled["entries"]}
    try:
        slices = review_payloads(review_input)
        all_approved = True
        all_issues = []
        for subdir, label, payload in slices:
            response = RecordedClient(reviewer, directory / subdir, once=True).generate_json(
                REVIEW_PROMPT, payload, Review.model_json_schema())
            part_verdict = Review.model_validate(response)
            if not part_verdict.approved or part_verdict.issues:
                all_approved = False
                prefix = f"[{label}] " if label else ""
                all_issues.extend(f"{prefix}{issue}" for issue in (part_verdict.issues or ["獨立核對未通過"]))
        verdict = Review(approved=all_approved and not all_issues, issues=all_issues)
    except ValueError as exc:
        set_state(data, release, "call_unresolved" if "One-shot request" in str(exc) else "review_required", str(exc))
        return
    if not verdict.approved or verdict.issues:
        set_state(data, release, "review_required", "；".join(verdict.issues) or "獨立核對未通過")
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
    if row := publish_study(data, release, compiled, receipt):
        read_result(data, release, row, verify)


def run(data, *, clients=None, verify=check_public):
    root = preview_root(data)
    if not (root / "published" / "catalog.json").is_file():
        return
    with (root / "study-worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        jobs = [StudyRelease(series, unit, row["version"]) for series, rows in catalog(data).items()
                for unit, row in rows.items() if row.get("study_prepare")]
        for release in jobs:
            if state(data, release)["status"] in TERMINAL:
                continue
            row = current(data, release)
            if row is None:
                continue
            try:
                if row.get("study_receipt"):
                    read_result(data, release, row, verify)
                elif clients is None:
                    set_state(data, release, "waiting_eval", "自動查經入口 Eval 尚未啟用")
                else:
                    process(data, release, *clients, verify)
            except Exception as exc:
                LOG.exception("Study preparation failed for %s/%s/%s", release.series, release.unit, release.version)
                set_state(data, release, "retry_pending", f"背景程序發生 {type(exc).__name__}，詳見工作日誌")


def backfill(data, series, chapters):
    """Enroll explicitly selected current chapters without changing listening data."""
    dest = preview_root(data) / "published"
    with (dest / "catalog.lock").open("a") as lock:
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
    args = parser.parse_args()
    data = (args.data or data_base_dir()).resolve()
    if args.backfill:
        series, *chapters = args.backfill
        if not chapters:
            parser.error("--backfill requires at least one chapter")
        backfill(data, series, {int(ch) for ch in chapters})
    clients = None
    reviewer = os.getenv("WANG_STUDY_EVAL_APPROVED_REVIEWER")
    if reviewer:
        clients = study_clients(reviewer)
    run(data, clients=clients)


if __name__ == "__main__":
    main()
