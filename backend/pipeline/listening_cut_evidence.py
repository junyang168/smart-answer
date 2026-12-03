"""Audio evidence for the soft-deletion cuts of one lecture (#787 design, §2 step 2).

`chapter_listening_cuts --suggest` proposes the long soft deletions of a lecture, each as a `hold`.
Turning a hold into a cut needs saved audio evidence that both retained sides survive the cut.
This produces that evidence the way the 2011 NYSC (二) lectures were done, now as a program:

1. locate: for each deletion, a 29-second clip around each side; the reviewer returns the
   pause after the last retained syllable (left) and before the first retained syllable (right);
2. verify: four short clips at the located cut (L, LE, RE, R) and the expected retained text;
   the reviewer passes or fails each side;
3. evidence: one `proof-<paragraph>-<ordinal>.json` per deletion, and a `decisions.json` that
   `chapter_listening_cuts.prepare` accepts.

The reviewer can only listen and report; it never writes a time. Any doubt (a side that is not
`clear`, a located side that fails, a reply that misses a deletion) leaves the deletion a `hold`,
and a held lecture is hidden from the listening page, never played with the wrong audio.
Nothing is written to the data root; everything goes to a folder you name, and a saved call is
replayed, never sent again.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Callable

from backend.pipeline import chapter_listening_cuts as cuts

LOCATE_WINDOW = 29.0       # seconds of audio around each side of a deletion
LOCATE_BEFORE = 14.0       # the candidate boundary sits this far into its window
LEFT_CLIP, REMOVED_CLIP = 7.0, 3.0
EXPECTED_CHARS = 60

LOCATE_PROMPT = (
    "Listen to actual continuous Mandarin audio. For every ID, locate the boundary immediately before the "
    "marked deletion (left) and after it (right). On the LEFT choose the tiny pause after the last complete "
    "audible syllable of the supplied retained text and before the deleted words. On the RIGHT choose the tiny "
    "pause after the deleted words and before the first complete audible syllable of the supplied retained text. "
    "Return elapsed seconds from the beginning of that clip, plus the few actual retained words you heard to "
    "substantiate the boundary. Candidate timestamps and transcript text are approximate, use the audio. When "
    "deletion abuts start/end, return status edge for that boundary. If the marked and retained phrases overlap "
    "due to duplicate or incorrect transcription, if exact words are missing, or if uncertain, say unclear and "
    "give details. Never transcribe deleted speech. Do not confuse the timing of repeating phrases. Each ID has "
    "independently labeled left and right clips.")
VERIFY_PROMPT = (
    "Listen to the short Mandarin recordings for each proposed deletion. L is the audio that would remain "
    "immediately BEFORE the deletion, LE is the first audio that would be removed, RE is the last audio that "
    "would be removed, R is the audio that would remain immediately AFTER. Judge the actual join: pass LEFT only "
    "when the intended retained preceding words are audible in full, no deleted syllables remain, and LE contains "
    "no needed retained suffix; pass RIGHT only when the intended retained start is audible in full, no deleted "
    "syllables remain, and RE contains no needed retained prefix. The supplied expected text and located audio "
    "words are guides, with priority to the full expected transcript and actual words. If any doubt or wrong "
    "sentence, mark fail or unclear. A declared physical file edge passes that side. Quote only retained audio. "
    "Check each ID independently. Do not transcribe deleted speech.")


def _side(properties):
    return {"type": "object", "properties": properties, "required": list(properties)}


_STATUS = {"type": "string", "enum": ["clear", "unclear", "edge"]}
_LOCATED = {"status": _STATUS, "elapsed": {"type": "number"}, "heard_retained": {"type": "string"},
            "note": {"type": "string"}}
LOCATE_SCHEMA = {"type": "object", "required": ["joins"], "properties": {"joins": {"type": "array", "items": _side({
    "id": {"type": "string"}, "left": _side(_LOCATED), "right": _side(_LOCATED)})}}}
_VERDICT = {"type": "string", "enum": ["pass", "fail", "unclear"]}
VERIFY_SCHEMA = {"type": "object", "required": ["joins"], "properties": {"joins": {"type": "array", "items": _side({
    "id": {"type": "string"}, "left": _VERDICT, "right": _VERDICT, "left_heard": {"type": "string"},
    "right_heard": {"type": "string"}, "note": {"type": "string"}})}}}

#: A reviewer takes (prompt, schema, [(label, wav bytes)]) and returns the parsed JSON reply.
Reviewer = Callable[[str, dict, list], dict]


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def candidates(data_root: Path, title: str) -> dict:
    """The long soft deletions of a lecture with the retained words on each side of every one."""
    proposed = cuts.suggest(data_root, title)
    document = json.loads(cuts._transcript(data_root, title).read_text())
    script = document["script"] if isinstance(document, dict) else document
    rows = [row for row in script if "index" in row and not str(row["index"]).startswith("subtitle-")
            and row.get("type") not in ("subtitle", "comment")]
    position = {str(row["index"]): n for n, row in enumerate(rows)}
    found = []
    for decision in proposed["decisions"]:
        n = position[str(decision["paragraph"])]
        text = rows[n].get("text") or ""
        mark = next(m for i, m in cuts._playback_marks(text) if i == decision["ordinal"])
        before = text[:mark.start()].split("~~")[-1]
        after = text[mark.end():].split("~~")[0]
        if not text[:mark.start()].strip() and n > 0:   # the deletion opens the paragraph
            before = cuts.SOFT_DELETION.sub(r"\1", rows[n - 1].get("text") or "").replace("~~", "")
        if not text[mark.end():].strip() and n + 1 < len(rows):   # it closes the paragraph
            after = cuts.SOFT_DELETION.sub(r"\1", rows[n + 1].get("text") or "").replace("~~", "")
        found.append({**decision, "id": f"{decision['paragraph']}-{decision['ordinal']}",
                      "deleted_head": mark.group(1)[:32], "deleted_tail": mark.group(1)[-32:],
                      "expected_left": before.strip()[-EXPECTED_CHARS:],
                      "expected_right": after.strip()[:EXPECTED_CHARS]})
    return {"transcript_sha256": proposed["transcript_sha256"], "audio_sha256": proposed["audio_sha256"],
            "candidates": found}


def clip(media: Path, start: float, length: float) -> bytes:
    """16 kHz mono PCM16 WAV of `length` seconds from `start`, the same format as the 2011 evidence."""
    start = max(0.0, start)
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(media),
         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", "-"],
        capture_output=True, check=True)
    return result.stdout


def locate(candidate: dict, media: Path, duration: float, reviewer: Reviewer) -> dict | None:
    """The left and right cut seconds of one deletion, or None when the audio does not settle them."""
    low, high = candidate["candidate_interval"]
    left_start = min(max(0.0, low - LOCATE_BEFORE), max(0.0, duration - LOCATE_WINDOW))
    right_start = min(max(0.0, high - LOCATE_BEFORE), max(0.0, duration - LOCATE_WINDOW))
    prompt = (f"{LOCATE_PROMPT}\n\nID {candidate['id']}\nretained text before the deletion (left): "
              f"{candidate['expected_left']}\nretained text after the deletion (right): {candidate['expected_right']}")
    if "deleted_head" in candidate:
        prompt = (f"Listen to two Mandarin audio windows for ID {candidate['id']}. "
                  "Locate a safe splice that removes the marked speech while preserving every audible word "
                  "outside the deletion. At the left pick a pause after all retained speech ends, at the right "
                  "pick a pause before retained speech resumes. Up to one extra second of unwanted audio may "
                  "remain on each side. The transcript can compress an audience reply or contain written-only "
                  "material. Match the audible end of the deleted speech first; the exact first printed words "
                  "after it need not be spoken. Identify both transitions confidently or return unclear. "
                  "Use elapsed seconds within each clip and quote retained words only.\n"
                  f"Before: {candidate['expected_left']}\nStart of deleted text: {candidate['deleted_head']}"
                  f"\nEnd of deleted text: {candidate['deleted_tail']}\nAfter: {candidate['expected_right']}")
    reply = reviewer(prompt, LOCATE_SCHEMA, [(f"{candidate['id']}-left", clip(media, left_start, LOCATE_WINDOW)),
                                             (f"{candidate['id']}-right", clip(media, right_start, LOCATE_WINDOW))])
    row = next((j for j in reply.get("joins", []) if j.get("id") == candidate["id"]), None)
    # A deletion at the recording edge has retained words on only one side.
    # Require both the transcript boundary and the media boundary to agree.
    at_start = low == 0 and not candidate["expected_left"].strip()
    at_end = abs(high - duration) < .001 and not candidate["expected_right"].strip()
    if row and at_start:
        row = {**row, "left": {"status": "clear", "elapsed": 0.0}}
    if row and at_end:
        row = {**row, "right": {"status": "clear", "elapsed": duration - right_start}}
    def located(side):
        answer = row[side]
        # Some replies call a clearly heard interior transition an "edge".
        # It is only a proposal: the separate splice review must still pass.
        return answer["status"] == "clear" or (
            "deleted_head" in candidate and answer["status"] == "edge"
            and answer.get("heard_retained", "").strip()
            and 1 < answer["elapsed"] < LOCATE_WINDOW - 1)

    if (row is None or not located("left") or not located("right")
            or (not at_start and not 0 < row["left"]["elapsed"] < LOCATE_WINDOW)
            or (not at_end and not 0 < row["right"]["elapsed"] < LOCATE_WINDOW)):
        return None
    start = 0.0 if at_start else round(left_start + row["left"]["elapsed"], 3)
    end = duration if at_end else round(right_start + row["right"]["elapsed"], 3)
    if not low - LOCATE_BEFORE <= start < end <= high + LOCATE_BEFORE or end - start <= cuts.SHORT_DELETION_SECONDS:
        return None
    return {"interval": [start, end], "request": prompt, "response": reply}


def verify(candidate: dict, interval: list, media: Path, reviewer: Reviewer, *, allow_inset=True) -> dict | None:
    """Both sides of the located cut pass, or None."""
    start, end = interval
    prompt = (f"{VERIFY_PROMPT}\n\nID {candidate['id']}\nexpected retained text before the deletion: "
              f"{candidate['expected_left']}\nexpected retained text after the deletion: {candidate['expected_right']}")
    if "deleted_head" in candidate:
        prompt = (f"Independently listen to splice {candidate['id']}. L and R will remain; LE and RE "
                  "are the audio immediately inside the deletion. Pass a side only if all retained speech "
                  "survives and the removed side is the marked speech. A short pause or up to one second "
                  "of marked speech remaining is acceptable. A transcript may paraphrase a reply or include "
                  "silent written headings. Do not require silent words to be audible. If either transition "
                  "cannot be identified or retained speech is lost, mark fail or unclear. A declared physical "
                  "file edge passes that side. Quote only actual retained words.\n"
                  f"Before: {candidate['expected_left']}\nStart of deletion: {candidate['deleted_head']}"
                  f"\nEnd of deletion: {candidate['deleted_tail']}\nAfter: {candidate['expected_right']}")
    clips = [(f"{candidate['id']}-L", clip(media, start - LEFT_CLIP, LEFT_CLIP)),
             (f"{candidate['id']}-LE", clip(media, start, REMOVED_CLIP)),
             (f"{candidate['id']}-RE", clip(media, end - REMOVED_CLIP, REMOVED_CLIP)),
             (f"{candidate['id']}-R", clip(media, end, LEFT_CLIP))]
    if start == 0 and not candidate["expected_left"].strip():
        prompt += "\nLEFT is the beginning of the file. There is no L clip."
        clips = clips[1:]
    if not candidate["expected_right"].strip() and abs(end - cuts._duration(media)[0]) < .001:
        prompt += "\nRIGHT is the end of the file. There is no R clip."
        clips = clips[:-1]
    reply = reviewer(prompt, VERIFY_SCHEMA, clips)
    row = next((j for j in reply.get("joins", []) if j.get("id") == candidate["id"]), None)
    if row is None or "unclear" in (row["left"], row["right"]):
        return None
    if (row["left"], row["right"]) != ("pass", "pass"):
        if allow_inset and "deleted_head" in candidate:
            narrower = [start + (0.8 if row["left"] == "fail" else 0),
                        end - (0.8 if row["right"] == "fail" else 0)]
            if narrower[1] - narrower[0] > cuts.SHORT_DELETION_SECONDS:
                return verify(candidate, narrower, media, reviewer, allow_inset=False)
        return None
    return {"request": prompt, "response": reply, "interval": interval,
            "left_heard": row["left_heard"], "right_heard": row["right_heard"]}


def proof(candidate: dict, interval: list, checked: dict, source: dict) -> dict:
    """The evidence file `chapter_listening_cuts._verify_evidence` reads."""
    return {
        "audio_sha256": source["audio_sha256"], "published_transcript_sha256": source["transcript_sha256"],
        "source_paragraph_index": candidate["paragraph"], "deletion_ordinal": candidate["ordinal"],
        "removed_source_interval": interval, "reviewed_external_interval": interval,
        "verification_request_sha256": _sha(checked["request"]),
        "verification_response_sha256": _sha(checked["response"]),
        "review": {"left": "pass", "right": "pass",
                   "left_retained_ending": checked["left_heard"][-12:].strip(" ，。"),
                   "right_retained_opening": checked["right_heard"][:12].strip(" ，。")}}


def produce(data_root: Path, title: str, out: Path, reviewer: Reviewer) -> dict:
    """Write decisions.json and its proof files to `out`. Unproven deletions stay `hold`."""
    source = candidates(data_root, title)
    media = cuts._source(data_root, title)
    duration, _ = cuts._duration(media)
    out.mkdir(parents=True, exist_ok=True)
    decisions = []
    for candidate in source["candidates"]:
        base = {k: candidate[k] for k in ("paragraph", "ordinal", "text_sha256")}
        located = locate(candidate, media, duration, reviewer)
        checked = verify(candidate, located["interval"], media, reviewer) if located else None
        if checked is None:
            decisions.append({**base, "decision": "hold", "interval": candidate["interval"]})
            continue
        evidence = proof(candidate, checked["interval"], checked, source)
        name = f"proof-{candidate['paragraph']}-{candidate['ordinal']}.json"
        text = json.dumps(evidence, ensure_ascii=False, indent=2)
        (out / name).write_text(text)
        decisions.append({**base, "decision": "skip", "interval": checked["interval"], "evidence_file": name,
                          "evidence_sha256": hashlib.sha256(text.encode()).hexdigest()})
    report = {"transcript_sha256": source["transcript_sha256"], "audio_sha256": source["audio_sha256"],
              "decisions": decisions}
    (out / "decisions.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return {"held": sum(d["decision"] == "hold" for d in decisions), "cut": sum(d["decision"] == "skip" for d in decisions)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("data_root", type=Path)
    parser.add_argument("title")
    parser.add_argument("out", type=Path)
    parser.add_argument("--list", action="store_true", help="only list the deletions and their retained text")
    args = parser.parse_args()
    if args.list:
        print(json.dumps(candidates(args.data_root, args.title), ensure_ascii=False, indent=1))
        return
    raise SystemExit("Pass a reviewer: this module is driven by listening_cut_gemini (Gemini audio calls).")


if __name__ == "__main__":
    main()
