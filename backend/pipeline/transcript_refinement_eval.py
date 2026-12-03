"""Offline Eval-First grading for Gemini audio transcription & refinement (#859).

Grades any candidate transcript (layout.json or script_published JSON) against a
signed ground-truth Key across the four owner objectives:
  C1. Meaning fidelity & zero ambiguity (CER, omitted spans, negation/number diffs)
  C2. Professor vs audience speaker attribution (char- and turn-level recall/precision)
  C3. Soft deletion of meaningless repetitions (~~...~~ precision/recall/over-deletions)
  C4. Human proofreading burden (estimated edit blocks, flagged review counts)
"""

from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import unicodedata

from opencc import OpenCC

_T2S = OpenCC("t2s")

SPEAKER_RE = re.compile(r"\*\*(教授|聽眾|听众|說話者未明|说话者未明)\*\*[:：]?\s*")
SOFT_DEL_RE = re.compile(r"~~(.*?)~~", flags=re.S)
NEGATION_CHARS = set("不沒没非無无別别未勿莫")
NUMBER_RE = re.compile(r"[0-9０-９一二三四五六七八九十百千萬万兩两]+")


def _normalize_role(label: str) -> str:
    if label == "教授":
        return "professor"
    if label in ("聽眾", "听众"):
        return "audience"
    return "uncertain"


def _norm_char(ch: str) -> str:
    return _T2S.convert(unicodedata.normalize("NFKC", ch)).casefold()


def _is_content_char(ch: str) -> bool:
    return ch.isalnum()


def load_paragraphs(path: Path, *, end_s: float | None = None) -> tuple[list[dict], dict]:
    """Load paragraphs and review metadata from layout.json or script_published JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if "value" in raw and isinstance(raw["value"], dict) and "paragraphs" in raw["value"]:
        container = raw["value"]
        rows = container["paragraphs"]
        meta = {
            "omissions_for_review": len(container.get("omissions_for_review") or []),
            "timing_review_count": sum(1 for r in rows if r.get("timing_review")),
        }
    elif "paragraphs" in raw:
        rows = raw["paragraphs"]
        meta = {
            "omissions_for_review": len(raw.get("omissions_for_review") or []),
            "timing_review_count": sum(1 for r in rows if r.get("timing_review")),
        }
    elif "script" in raw:
        rows = raw["script"]
        meta = {"omissions_for_review": 0, "timing_review_count": 0}
    else:
        raise ValueError(f"Unrecognized transcript JSON format: {path}")

    normalized = []
    for i, row in enumerate(rows, 1):
        start = float(row.get("start_time", row.get("start", 0.0)))
        end = float(row.get("end_time", row.get("end", start)))
        if end_s is not None and start >= end_s - 1e-6:
            continue
        normalized.append({
            "index": str(row.get("index", i)),
            "start": start,
            "end": end,
            "text": row.get("text", ""),
            "timing_review": bool(row.get("timing_review", False)),
        })
    if end_s is not None:
        meta["timing_review_count"] = sum(1 for r in normalized if r["timing_review"])
    return normalized, meta


def parse_stream(paragraphs: list[dict]) -> dict:
    """Flatten paragraphs into aligned character stream with role and soft-deletion tags."""
    chars: list[str] = []
    raw_chars: list[str] = []
    roles: list[str] = []
    soft_deleted: list[bool] = []
    para_ids: list[str] = []
    turns: list[dict] = []
    soft_del_spans: list[dict] = []

    current_role = "professor"
    for p in paragraphs:
        text = p["text"]
        pos = 0
        # Split paragraph into speaker-labeled segments
        matches = list(SPEAKER_RE.finditer(text))
        segments: list[tuple[str, str]] = []
        if not matches:
            segments.append((current_role, text))
        else:
            if matches[0].start() > 0:
                prefix = text[:matches[0].start()].strip()
                if prefix:
                    segments.append((current_role, prefix))
            for idx, m in enumerate(matches):
                role = _normalize_role(m.group(1))
                current_role = role
                seg_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
                body = text[m.end():seg_end].strip()
                if body:
                    segments.append((role, body))

        for role, seg_text in segments:
            turn_start_char = len(chars)
            # Parse ~~...~~ soft deletions inside segment
            cursor = 0
            for dm in SOFT_DEL_RE.finditer(seg_text):
                if dm.start() > cursor:
                    _append_text(seg_text[cursor:dm.start()], role, False, p["index"],
                                 chars, raw_chars, roles, soft_deleted, para_ids)
                del_start = len(chars)
                _append_text(dm.group(1), role, True, p["index"],
                             chars, raw_chars, roles, soft_deleted, para_ids)
                del_end = len(chars)
                if del_end > del_start:
                    soft_del_spans.append({
                        "para": p["index"],
                        "start_char": del_start,
                        "end_char": del_end,
                        "text": dm.group(1),
                        "role": role,
                    })
                cursor = dm.end()
            if cursor < len(seg_text):
                _append_text(seg_text[cursor:], role, False, p["index"],
                             chars, raw_chars, roles, soft_deleted, para_ids)
            turn_end_char = len(chars)
            if turn_end_char > turn_start_char:
                turns.append({
                    "para": p["index"],
                    "role": role,
                    "start_char": turn_start_char,
                    "end_char": turn_end_char,
                    "start_time": p["start"],
                    "end_time": p["end"],
                    "text": "".join(raw_chars[turn_start_char:turn_end_char]),
                })

    return {
        "norm_text": "".join(chars),
        "raw_chars": raw_chars,
        "roles": roles,
        "soft_deleted": soft_deleted,
        "para_ids": para_ids,
        "turns": turns,
        "soft_del_spans": soft_del_spans,
    }


def _append_text(
    text: str,
    role: str,
    is_deleted: bool,
    para_id: str,
    chars: list[str],
    raw_chars: list[str],
    roles: list[str],
    soft_deleted: list[bool],
    para_ids: list[str],
) -> None:
    for ch in text:
        if _is_content_char(ch):
            chars.append(_norm_char(ch))
            raw_chars.append(ch)
            roles.append(role)
            soft_deleted.append(is_deleted)
            para_ids.append(para_id)


def grade(key_paragraphs: list[dict], cand_paragraphs: list[dict], cand_meta: dict) -> dict:
    """Compute C1-C4 metrics comparing candidate against ground-truth Key."""
    key = parse_stream(key_paragraphs)
    cand = parse_stream(cand_paragraphs)

    k_txt, c_txt = key["norm_text"], cand["norm_text"]
    matcher = SequenceMatcher(None, k_txt, c_txt, autojunk=False)
    opcodes = matcher.get_opcodes()

    # Build character alignment map: key_idx -> cand_idx (for equal/1-to-1 replace)
    k_to_c: dict[int, int] = {}
    c_to_k: dict[int, int] = {}
    subs = ins = dels = 0
    omitted_spans: list[dict] = []
    extra_spans: list[dict] = []
    negation_diffs: list[dict] = []
    number_diffs: list[dict] = []
    text_edit_blocks = 0

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            for k_i, c_j in zip(range(i1, i2), range(j1, j2)):
                k_to_c[k_i] = c_j
                c_to_k[c_j] = k_i
        else:
            text_edit_blocks += 1
            k_seg = "".join(key["raw_chars"][i1:i2])
            c_seg = "".join(cand["raw_chars"][j1:j2])
            para = key["para_ids"][i1] if i1 < len(key["para_ids"]) else (key["para_ids"][-1] if key["para_ids"] else "0")

            if tag == "delete":
                dels += i2 - i1
                if i2 - i1 >= 6:
                    omitted_spans.append({"para": para, "len": i2 - i1, "key_text": k_seg})
            elif tag == "insert":
                ins += j2 - j1
                if j2 - j1 >= 6:
                    extra_spans.append({"para": para, "len": j2 - j1, "cand_text": c_seg})
            elif tag == "replace":
                d = i2 - i1
                n = j2 - j1
                m = min(d, n)
                subs += m
                if d > n:
                    dels += d - n
                elif n > d:
                    ins += n - d
                # Map overlapping prefix for role/soft-del inspection when lengths match
                if d == n:
                    for k_i, c_j in zip(range(i1, i2), range(j1, j2)):
                        k_to_c[k_i] = c_j
                        c_to_k[c_j] = k_i
                elif d - n >= 6:
                    omitted_spans.append({"para": para, "len": d - n, "key_text": k_seg, "cand_text": c_seg})

            # Check critical ambiguity signals: negation or number mismatch
            k_neg = [ch for ch in k_seg if ch in NEGATION_CHARS]
            c_neg = [ch for ch in c_seg if ch in NEGATION_CHARS]
            if k_neg != c_neg:
                ctx_a = max(0, i1 - 8)
                ctx_b = min(len(key["raw_chars"]), i2 + 8)
                negation_diffs.append({
                    "para": para,
                    "key": k_seg,
                    "cand": c_seg,
                    "context": "".join(key["raw_chars"][ctx_a:ctx_b]),
                })
            k_num = NUMBER_RE.findall(k_seg)
            c_num = NUMBER_RE.findall(c_seg)
            if k_num != c_num:
                ctx_a = max(0, i1 - 8)
                ctx_b = min(len(key["raw_chars"]), i2 + 8)
                number_diffs.append({
                    "para": para,
                    "key": k_seg,
                    "cand": c_seg,
                    "context": "".join(key["raw_chars"][ctx_a:ctx_b]),
                })

    key_len = max(1, len(k_txt))
    cer = (subs + ins + dels) / key_len

    # C2: Speaker attribution (char-level and turn-level)
    key_aud_chars = [i for i, r in enumerate(key["roles"]) if r == "audience"]
    cand_aud_chars = [j for j, r in enumerate(cand["roles"]) if r == "audience"]
    aud_tp = sum(1 for i in key_aud_chars if i in k_to_c and cand["roles"][k_to_c[i]] == "audience")
    aud_fp_on_prof = sum(1 for j in cand_aud_chars if j in c_to_k and key["roles"][c_to_k[j]] == "professor")

    aud_char_recall = aud_tp / len(key_aud_chars) if key_aud_chars else 1.0
    aud_char_precision = aud_tp / len(cand_aud_chars) if cand_aud_chars else (1.0 if not key_aud_chars else 0.0)

    # Turn-level audience recall & missed examples
    key_aud_turns = [t for t in key["turns"] if t["role"] == "audience"]
    hit_aud_turns = 0
    missed_aud_turns = []
    for t in key_aud_turns:
        idxs = range(t["start_char"], t["end_char"])
        matched = sum(1 for i in idxs if i in k_to_c and cand["roles"][k_to_c[i]] == "audience")
        cov = matched / max(1, len(idxs))
        if cov >= 0.5:
            hit_aud_turns += 1
        else:
            cand_roles_seen = sorted({cand["roles"][k_to_c[i]] for i in idxs if i in k_to_c}) or ["omitted"]
            missed_aud_turns.append({
                "para": t["para"],
                "text": t["text"][:80],
                "cand_roles": cand_roles_seen,
                "char_coverage": round(cov, 3),
            })

    # Professor turns mislabeled as audience
    prof_as_aud_examples = []
    for t in cand["turns"]:
        if t["role"] != "audience":
            continue
        idxs = range(t["start_char"], t["end_char"])
        on_prof = sum(1 for j in idxs if j in c_to_k and key["roles"][c_to_k[j]] == "professor")
        if on_prof / max(1, len(idxs)) >= 0.5:
            prof_as_aud_examples.append({"para": t["para"], "text": t["text"][:80]})

    uncertain_turns = sum(1 for t in cand["turns"] if t["role"] == "uncertain")

    # C3: Soft deletion precision & recall (span-level via char alignment)
    key_sd_spans = key["soft_del_spans"]
    cand_sd_spans = cand["soft_del_spans"]

    sd_tp = 0
    missed_sd = []
    for sp in key_sd_spans:
        idxs = range(sp["start_char"], sp["end_char"])
        hit = sum(1 for i in idxs if i in k_to_c and cand["soft_deleted"][k_to_c[i]])
        if hit / max(1, len(idxs)) >= 0.5:
            sd_tp += 1
        else:
            missed_sd.append({"para": sp["para"], "text": sp["text"]})

    over_sd = []
    cand_sd_tp = 0
    for sp in cand_sd_spans:
        idxs = range(sp["start_char"], sp["end_char"])
        hit = sum(1 for j in idxs if j in c_to_k and key["soft_deleted"][c_to_k[j]])
        if hit / max(1, len(idxs)) >= 0.5:
            cand_sd_tp += 1
        else:
            over_sd.append({"para": sp["para"], "text": sp["text"], "role": sp["role"]})

    sd_recall = sd_tp / len(key_sd_spans) if key_sd_spans else 1.0
    sd_precision = cand_sd_tp / len(cand_sd_spans) if cand_sd_spans else (1.0 if not key_sd_spans else 0.0)
    sd_f1 = (2 * sd_precision * sd_recall / (sd_precision + sd_recall)) if (sd_precision + sd_recall) else 0.0

    # C4: Estimated human proofreading burden
    estimated_human_edits = (
        text_edit_blocks
        + len(missed_aud_turns)
        + len(prof_as_aud_examples)
        + len(missed_sd)
        + len(over_sd)
    )

    return {
        "scope": {
            "key_paragraphs": len(key_paragraphs),
            "cand_paragraphs": len(cand_paragraphs),
            "key_content_chars": len(k_txt),
            "cand_content_chars": len(c_txt),
        },
        "c1_fidelity": {
            "text_cer": round(cer, 4),
            "substitutions": subs,
            "insertions": ins,
            "deletions": dels,
            "omitted_spans_count": len(omitted_spans),
            "extra_spans_count": len(extra_spans),
            "negation_diffs_count": len(negation_diffs),
            "number_diffs_count": len(number_diffs),
            "omitted_spans_sample": omitted_spans[:10],
            "negation_diffs_sample": negation_diffs[:10],
            "number_diffs_sample": number_diffs[:10],
        },
        "c2_speakers": {
            "key_audience_turns": len(key_aud_turns),
            "audience_turn_recall": round(hit_aud_turns / len(key_aud_turns), 4) if key_aud_turns else 1.0,
            "audience_char_recall": round(aud_char_recall, 4),
            "audience_char_precision": round(aud_char_precision, 4),
            "prof_as_audience_chars": aud_fp_on_prof,
            "prof_as_audience_turns": len(prof_as_aud_examples),
            "uncertain_turns": uncertain_turns,
            "missed_audience_sample": missed_aud_turns[:10],
            "prof_as_audience_sample": prof_as_aud_examples[:10],
        },
        "c3_soft_deletions": {
            "key_spans": len(key_sd_spans),
            "cand_spans": len(cand_sd_spans),
            "precision": round(sd_precision, 4),
            "recall": round(sd_recall, 4),
            "f1": round(sd_f1, 4),
            "over_deletions_count": len(over_sd),
            "missed_deletions_count": len(missed_sd),
            "over_deletions_sample": over_sd[:10],
            "missed_deletions_sample": missed_sd[:10],
        },
        "c4_burden": {
            "text_edit_blocks": text_edit_blocks,
            "estimated_human_edits": estimated_human_edits,
            "timing_review_count": cand_meta.get("timing_review_count", 0),
            "omissions_for_review": cand_meta.get("omissions_for_review", 0),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--end-s", type=float, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    key_paras, _ = load_paragraphs(args.key, end_s=args.end_s)
    cand_paras, cand_meta = load_paragraphs(args.candidate, end_s=args.end_s)
    result = grade(key_paras, cand_paras, cand_meta)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
