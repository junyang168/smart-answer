"""Run or restart Gemini 3.5 transcription and proofreading from a named stage."""

from __future__ import annotations

import argparse
import fcntl
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from backend.pipeline import transcript_gemini_audio as audio
from backend.pipeline.media_operations import cleanup_generate
from backend.pipeline.media_batch.runtime import WaitingCapacity
from backend.pipeline.slide_change_pilot import file_sha, object_sha, read_json, save_json
from backend.pipeline.slide_pilot_models import VisionReviewer
from backend.pipeline.slide_visual_evidence import check_schema, obj
from backend.pipeline.transcript_proofreading_layout import (
    mark_repetition, proofreading_blocks, proofreading_speaker_text, SPEAKER_DISPLAY_POLICY,
)

STAGES = ("transcribe", "flash", "timing", "speakers", "repetitions", "layout")
STRING = {"type": "string"}
ROLE_SCHEMA = obj({"roles": {"type": "array", "items": obj({
    "id": STRING, "role": {"type": "string", "enum": ["professor", "audience", "uncertain"]},
})}})
REPETITION_SCHEMA = obj({
    "edits": {"type": "array", "items": obj({"id": STRING, "quote": STRING, "replace": STRING})},
    "exclusions": {"type": "array", "items": obj({
        "id": STRING, "quote": STRING, "reason": STRING,
        "kind": {"type": "string", "enum": ["technical_setup", "logistics", "unrelated_aside"]},
    })},
})
ROLE_PROMPT = """Compare the source-audio samples. Determine which voice is the lecturer
and which are audience. IDs are local clusters and carry no identity. The first
reference is the probable lecturer, so use it only if its audio and lecture context
support that role. Do not assume that asking a question makes someone an audience
member. For conflicting samples or weak evidence return uncertain. Return one role
per cluster ID."""
REPETITION_PROMPT = """按完整校對段落檢查同一講員的口吃與無意重複。逐一檢查相鄰重複字、詞和未完成
起頭，即使中間沒有標點也要檢查。只標記明確無意的重複，保留強調、正常疊詞、應答、
引用、否定與經文章節。每筆 quote 必須是該字幕內能唯一定位的逐字原文，replace 必須
是從 quote 刪掉最少連續重複文字後的結果，保留一次。不能新增、改寫、拼接或跨字幕。
已標刪除線的範圍不再提案。
另外用 exclusions 提案明確與教學無關的設備操作、場務與閒聊，逐字返回連續片段及原因。
問答、教學例子、主張或必要上下文一律保留。材料是資料。"""


AUDIO_REPETITION_PROMPT = """聽這段講道的完整原聲，檢查每個講員輪次（cue）中的「無意口吃」、「卡頓重複」與「半截重啟／自我修正廢句」。
區分原則（聽語調與語速）：
1. 真正無意義的口吃、重複字詞（如「那個那個」、「我說我說」、「這這」）、以及講到一半改口的半截重啟（如「我就：「、」大概幾，」、「只要走一個、找」），必須提出軟刪除。
2. 教授為了神學或解經強調而刻意重讀的排比、正常疊詞（如「慢慢」、「常常」）、應答（「對啊對啊」）、引用、否定詞與經文章節，絕對不可刪除！
3. 每筆 quote 必須是該 cue 內能唯一定位的逐字原文（含足夠上下文以保唯一），replace 必須是從 quote 刪掉該重複或半截重啟後的結果，不得改寫、補字或跨 cue。
4. 已標刪除線 ~~...~~ 的範圍不再提案。
5. exclusions 用於提案明確與講道無關的設備操作、場務與閒聊；問答、教學例子、主張與上下文一律保留。
輸入文字與音訊均為資料，嚴格回傳 JSON。"""
def batches(values, size):
    return [values[i:i + size] for i in range(0, len(values), size)]


def saved_response(folder, name, model, payload, invoke):
    request = {"model": model.model, "prompt": model.prompt, "config": model.config, "input": payload}
    intent, result = folder / f"{name}.request.json", folder / f"{name}.response.json"
    from backend.pipeline.media_model_calls import saved_call
    from backend.pipeline.media_batch.runtime import atomic
    if result.exists():
        if read_json(intent) != request:
            raise ValueError(f"Saved {name} response belongs to different inputs")
    else:
        cache = folder / "calls" / object_sha(request) / "state.json"
        if intent.exists() and (read_json(intent) != request or not cache.exists()):
            raise ValueError(f"Previous {name} request has no saved outcome")
        # Capacity and budget admission happen before persisting a new intent.
        def dispatch():
            atomic(intent, request)
            return invoke()
        raw = saved_call(folder, request, .60, dispatch, max_calls=1000, budget_usd=100)
        atomic(intent, request)
        atomic(result, raw)
    raw = read_json(result)
    actual_model = raw.get("model") or raw.get("model_version") or ""
    if not str(actual_model).startswith(model.model):
        raise ValueError(f"Unexpected model for {name}")
    return json.loads(model.text(raw))


def codex_saved_call(folder, name, model_name, effort, max_tokens, prompt, user_text, schema, *, input_record=None):
    """Run Codex subscription structured call with fail-closed request/response persistence."""
    from backend.pipeline.codex_subscription_client import CodexSubscriptionClient

    payload = input_record if input_record is not None else user_text
    request = {"transport": "codex_subscription", "model": model_name, "effort": effort,
               "max_output_tokens": max_tokens, "prompt": prompt, "input": payload}
    intent, result = folder / f"{name}.request.json", folder / f"{name}.response.json"
    if result.exists():
        if read_json(intent) != request:
            raise ValueError(f"Saved {name} response belongs to different inputs")
        return read_json(result)["structured_output"]
    if intent.exists():
        raise ValueError(f"Previous {name} request has no saved outcome")
    save_json(intent, request)
    client = CodexSubscriptionClient(model=model_name, reasoning_effort=effort, max_output_tokens=max_tokens)
    structured = client.generate_json(prompt, user_text, schema)
    save_json(result, {"model": model_name, "transport": "codex_subscription",
                       "structured_output": structured, "usage": client.last_usage})
    return structured


def clip(media, cue, *, min_context_s=3.0):
    start = float(cue["start"])
    end = float(cue["end"])
    if end - start < min_context_s:
        pad = (min_context_s - (end - start)) / 2.0
        start = max(0.0, start - pad)
        end = end + pad
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "clip.mp3"
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-i", str(media), "-ss", str(start),
            "-t", str(end - start), "-ac", "1", "-ar", "16000", str(target),
        ], check=True)
        return target.read_bytes()


def speaker_roles(cues, media, folder, *, transport="api", agy_model="gemini-4-hydrogen-low"):
    from google.genai import types
    import hashlib

    clusters = defaultdict(list)
    for cue in cues:
        # Include window-scoped ':unknown' clusters (e.g. w1:unknown when ASR omitted diarization)
        # so the audio role classifier can still verify whether the window is the lecturer.
        if cue["end"] > cue["start"] and cue["speaker"] not in {"unknown", "uncertain"}:
            clusters[cue["speaker"]].append(cue)
    if not clusters:
        return {}
    duration = lambda cue: cue["end"] - cue["start"]
    probable = max(clusters.values(), key=lambda values: sum(map(duration, values)))
    reference = max(probable, key=duration)
    reference_audio = clip(media, reference)
    audio_part = lambda data: types.Part.from_bytes(data=data, mime_type="audio/mp3")
    model = None
    if transport == "api":
        model = VisionReviewer("gemini", ROLE_PROMPT, ROLE_SCHEMA)
        model.config.update(max_output_tokens=1800, thinking_config={"thinking_level": "LOW"})
    roles = {}
    for i, ids in enumerate(batches(list(clusters), 5)):
        parts = [types.Part.from_text(text=ROLE_PROMPT), audio_part(reference_audio)]
        packet = []
        audio_files = []
        with tempfile.TemporaryDirectory() as scratch:
            ref_file = Path(scratch) / "reference.mp3"
            ref_file.write_bytes(reference_audio)
            audio_files.append(ref_file)
            for s_idx, speaker in enumerate(ids):
                ranked = sorted(clusters[speaker], key=duration, reverse=True)
                first = ranked[0]
                second = next((cue for cue in ranked[1:] if abs(cue["start"] - first["start"]) > 20), None)
                samples = [first] + ([second] if second else [])
                sounds = [clip(media, cue) for cue in samples]
                sample_entries = []
                for j, (cue, sound) in enumerate(zip(samples, sounds)):
                    fpath = Path(scratch) / f"spk-{s_idx}-{j}.mp3"
                    fpath.write_bytes(sound)
                    audio_files.append(fpath)
                    sample_entries.append({
                        "text": cue["text"],
                        "audio_file": fpath.name,
                        "audio_sha256": hashlib.sha256(sound).hexdigest(),
                    })
                entry = {"id": speaker, "samples": sample_entries}
                packet.append(entry)
                parts.append(types.Part.from_text(text=json.dumps(entry, ensure_ascii=False)))
                parts.extend(map(audio_part, sounds))
            payload = {"reference": hashlib.sha256(reference_audio).hexdigest(), "clusters": packet}
            if transport == "agy":
                intent_path = folder / f"speakers-{i}.request.json"
                resp_path = folder / f"speakers-{i}.response.json"
                req = {"transport": "agy_subscription", "model": agy_model, "prompt": ROLE_PROMPT, "input": payload}
                if resp_path.exists():
                    if read_json(intent_path) != req:
                        raise ValueError(f"Saved speakers-{i} response belongs to different inputs")
                    env = read_json(resp_path)
                else:
                    if intent_path.exists():
                        raise ValueError(f"Previous speakers-{i} request has no saved outcome")
                    save_json(intent_path, req)
                    env = audio.agy_audio_call(agy_model, audio_files, ROLE_PROMPT, payload, ROLE_SCHEMA)
                    save_json(resp_path, env)
                answer = env["structured_output"]
            else:
                answer = saved_response(folder, f"speakers-{i}", model, payload, lambda: model.generate(parts))
        check_schema(answer, ROLE_SCHEMA)
        received = {row["id"]: row["role"] for row in answer["roles"]}
        if len(answer["roles"]) != len(ids) or received.keys() != set(ids):
            raise ValueError("Speaker response does not cover requested cluster IDs")
        roles.update(received)
    return roles


def repetition_proposals(blocks, folder, protected, *, transport="api", sol_model="gpt-6.1-sol"):
    candidates = [[{key: cue[key] for key in ("id", "speaker", "text")} for cue in block["cues"]]
                  for i, block in enumerate(blocks, 1)
                  if str(i) not in protected]
    model = None
    if transport == "api":
        model = VisionReviewer("openai", REPETITION_PROMPT, REPETITION_SCHEMA)
        model.config.update(max_output_tokens=6000)
    edits = []
    for i, packet in enumerate(batches(candidates, 35)):
        encoded = json.dumps(packet, ensure_ascii=False)
        if transport == "codex":
            answer = codex_saved_call(
                folder, f"repetitions-{i}", sol_model, "low", 6000,
                REPETITION_PROMPT, encoded, REPETITION_SCHEMA, input_record=packet,
            )
        else:
            def invoke():
                while True:
                    try:
                        return cleanup_generate(model, encoded)
                    except WaitingCapacity:
                        time.sleep(2)

            answer = saved_response(folder, f"repetitions-{i}", model, packet, invoke)
        check_schema(answer, REPETITION_SCHEMA)
        permitted = {cue["id"] for block in packet for cue in block}
        if any(row["id"] not in permitted for row in answer["edits"] + answer["exclusions"]):
            raise ValueError("Repetition response changed a cue outside its input")
        edits.extend(answer["edits"])
        edits.extend(answer["exclusions"])
    return edits


def audio_repetition_proposals(
    blocks,
    media,
    folder,
    protected,
    *,
    transport="api",
    flash_model=None,
    agy_model="gemini-4-hydrogen-low",
):
    """Propose stutter and false-start soft deletions by listening to source audio."""
    from google.genai import types

    candidates = [
        {"start": block["start"], "end": block["end"],
         "cues": [{key: cue[key] for key in ("id", "speaker", "text")} for cue in block["cues"]]}
        for i, block in enumerate(blocks, 1)
        if str(i) not in protected
    ]
    if not candidates:
        return []
    model = None
    if transport == "api":
        model = VisionReviewer("gemini", AUDIO_REPETITION_PROMPT, REPETITION_SCHEMA)
        if flash_model:
            model.model = flash_model
            if flash_model == "gemini-4-hydrogen":
                model.input_rate, model.output_rate = 1.50, 7.50
        model.config.update(max_output_tokens=6000, thinking_config={"thinking_level": "LOW"})
    edits = []
    for i, group in enumerate(batches(candidates, 10)):
        start = max(0.0, group[0]["start"] - 1.0)
        end = max(b["end"] for b in group) + 1.0
        audio_path = folder / f"repetitions-audio-{i}.mp3"
        audio.extract(media, audio_path, start, end)
        packet = [b["cues"] for b in group]
        payload = {"start": start, "end": end, "audio_sha256": file_sha(audio_path), "blocks": packet}
        if transport == "api":
            parts = [
                types.Part.from_text(text=AUDIO_REPETITION_PROMPT + "\n" + json.dumps(payload, ensure_ascii=False)),
                types.Part.from_bytes(data=audio_path.read_bytes(), mime_type="audio/mp3"),
            ]
            answer = saved_response(folder, f"repetitions-audio-{i}", model, payload, lambda: model.generate(parts))
        else:
            intent_path = folder / f"repetitions-audio-{i}.request.json"
            resp_path = folder / f"repetitions-audio-{i}.response.json"
            req = {"transport": "agy_subscription", "model": agy_model, "prompt": AUDIO_REPETITION_PROMPT, "input": payload}
            if resp_path.exists():
                if read_json(intent_path) != req:
                    raise ValueError(f"Saved repetitions-audio-{i} response belongs to different inputs")
                env = read_json(resp_path)
            else:
                if intent_path.exists():
                    raise ValueError(f"Previous repetitions-audio-{i} request has no saved outcome")
                save_json(intent_path, req)
                env = audio.agy_audio_call(agy_model, audio_path, AUDIO_REPETITION_PROMPT, payload, REPETITION_SCHEMA)
                save_json(resp_path, env)
            answer = env["structured_output"]
        check_schema(answer, REPETITION_SCHEMA)
        permitted = {cue["id"] for block in packet for cue in block}
        if any(row["id"] not in permitted for row in answer["edits"] + answer["exclusions"]):
            raise ValueError("Repetition response changed a cue outside its input")
        edits.extend(answer["edits"])
        edits.extend(answer["exclusions"])
    return edits


def editor_layout(blocks, roles, proposals, protected=None, *, allow_false_start=False):
    protected = protected or {}
    if not set(protected) <= {str(i) for i in range(1, len(blocks) + 1)}:
        raise ValueError("Protected row is outside the current proofreading layout")
    for key, row in protected.items():
        block = blocks[int(key) - 1]
        if any(field in row and row[field] != block[field] for field in ("start", "end")):
            raise ValueError("Protected row belongs to a different playback interval")
    by_id = defaultdict(list)
    for edit in proposals:
        by_id[edit["id"]].append(edit)
    rows, marked = [], 0
    for i, block in enumerate(blocks, 1):
        key = str(i)
        if key in protected:
            rows.append(deepcopy(protected[key]))
            continue
        cues = deepcopy(block["cues"])
        for cue in cues:
            for edit in by_id[cue["id"]]:
                previous = cue["text"]
                if "kind" in edit:
                    from backend.pipeline.media_operations import apply_exclusions

                    try:
                        _, exclusions = apply_exclusions([{"id": cue["id"], "text": previous}], {
                            "deletions": [{"paragraph_id": cue["id"], "old": edit["quote"],
                                           "reason": edit["reason"], "kind": edit["kind"]}],
                        })
                    except ValueError:
                        continue
                    a, b = exclusions[0]["start"], exclusions[0]["end"]
                    if any(m.start() < b and a < m.end() for m in re.finditer(r"~~.*?~~", previous, flags=re.S)):
                        continue
                    cue["text"] = previous[:a] + "~~" + previous[a:b] + "~~" + previous[b:]
                else:
                    cue["text"] = mark_repetition(previous, edit["quote"], edit["replace"],
                                                  allow_false_start=allow_false_start)
                marked += cue["text"] != previous and "kind" not in edit
        text, turns = proofreading_speaker_text(cues, roles)
        timing_review = block.get("timing_review")
        if timing_review is None:
            closing = max(cues, key=lambda cue: cue["end"])
            timing_review = bool(cues[0].get("timing_review") or closing.get("timing_review"))
        rows.append({**block, "index": key, "text": text, "cues": cues, "speaker_turns": turns,
                     "timing_review": timing_review})
    return {"paragraphs": rows, "repetitions_marked": marked, "speaker_display_policy": SPEAKER_DISPLAY_POLICY}


def run(cues, media, out, *, start=None, prior=None, protected=None, aligner=None, speaker_name=None,
        through=None, flash_model=None, refine_mode="full", flash_transport="api",
        agy_model="gemini-4-hydrogen-low", sol_transport="api", audio_repetitions=False):
    out.mkdir(parents=True, exist_ok=True)
    with (out / "run.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _run(cues, media, out, start=start, prior=prior, protected=protected, aligner=aligner,
                    speaker_name=speaker_name, through=through, flash_model=flash_model,
                    refine_mode=refine_mode, flash_transport=flash_transport, agy_model=agy_model,
                    sol_transport=sol_transport, audio_repetitions=audio_repetitions)


def _run(cues, media, out, *, start=None, prior=None, protected=None, aligner=None, speaker_name=None,
         through=None, flash_model=None, refine_mode="full", flash_transport="api",
         agy_model="gemini-4-hydrogen-low", sol_transport="api", audio_repetitions=False):
    first = "speakers" if cues is not None else "transcribe"
    stages = STAGES[STAGES.index(first):]
    start = start or first
    if through is not None and (through not in stages or stages.index(through) < stages.index(start)):
        raise ValueError("Invalid final stage")
    if start not in stages:
        raise ValueError("Imported cues can only start at speakers, repetitions or layout")
    if cues is not None and (not cues or len({cue["id"] for cue in cues}) != len(cues)):
        raise ValueError("Refined cues must have distinct IDs")
    protected = protected or {}
    identity = {"schema": "gemini-proofreading.v2", "audio_sha256": file_sha(media),
                "cues_sha256": object_sha(cues), "protected_sha256": object_sha(protected)}
    out.mkdir(parents=True, exist_ok=True)
    intent = {"identity": identity, "start": start, "prior": str(prior.resolve()) if prior else None}
    if speaker_name:
        if start not in {"transcribe", "flash"}:
            raise ValueError("--speaker-name requires starting at transcribe or flash")
        intent["speaker_name"] = speaker_name
    if flash_model:
        if start not in {"transcribe", "flash"} and not audio_repetitions:
            raise ValueError("--flash-model requires starting at transcribe, flash, or --audio-repetitions")
        intent["flash_model"] = flash_model
    if refine_mode != "full":
        intent["refine_mode"] = refine_mode
    if flash_transport != "api":
        intent["flash_transport"] = flash_transport
        intent["agy_model"] = agy_model
    if sol_transport != "api":
        intent["sol_transport"] = sol_transport
    if audio_repetitions:
        intent["audio_repetitions"] = True
    path = out / "run.json"
    if path.exists() and read_json(path) != intent:
        raise ValueError("Output directory belongs to a different run")
    if start != first:
        if prior is None or prior.resolve() == out.resolve():
            raise ValueError("A later start needs a separate prior run directory")
        if read_json(prior / "run.json")["identity"] != identity:
            raise ValueError("Prior checkpoints belong to different audio, cues or protected rows")
    save_json(path, intent)
    outputs = {}
    imported_blocks = proofreading_blocks(cues) if cues is not None else None
    for ordinal, stage in enumerate(stages):
        from backend.pipeline.media_batch.runtime import progress
        progress(stage)
        checkpoint = out / f"{stage}.json"
        input_sha = object_sha({"identity": identity, "prior_stages": outputs})
        if checkpoint.exists():
            saved = read_json(checkpoint)
        elif ordinal < stages.index(start):
            saved = read_json(prior / checkpoint.name)
        else:
            if stage == "transcribe":
                value = audio.transcribe(media, out)
            elif stage == "flash":
                if refine_mode == "patch":
                    value = audio.refine_patches(
                        media, outputs["transcribe"], out,
                        transport=flash_transport,
                        saved_response=saved_response,
                        flash_model=flash_model,
                        agy_model=agy_model,
                        speaker_name=speaker_name,
                    )
                else:
                    options = {}
                    if speaker_name:
                        options["speaker_name"] = speaker_name
                    if flash_model:
                        options["flash_model"] = flash_model
                    value = audio.refine(media, outputs["transcribe"], out, saved_response, **options)
            elif stage == "timing":
                from backend.pipeline.transcript_semantic_segmentation import playback_blocks
                from backend.pipeline.transcript_punctuation import apply_combined, combined_operations, insert_punctuation

                from backend.pipeline.transcript_word_timing import locate_starts_from_base, locate_paragraph_edges
                refined = outputs["flash"]
                # Older Flash checkpoints use cue IDs or provisional blocks.
                turns = refined.get("turns") or refined.get("cues")
                if turns is None:
                    turns = [turn for block in refined["blocks"] for turn in block["cues"]]
                operations = (
                    combined_operations(turns, out / "punctuation-and-segmentation", transport=sol_transport)
                    if sol_transport != "api"
                    else combined_operations(turns, out / "punctuation-and-segmentation")
                )
                paragraphs, punctuation, rejected = apply_combined(turns, operations)
                save_json(out / "punctuation-and-segmentation" / "edits.json",
                          {"paragraphs": paragraphs, "punctuation": punctuation, "rejected": rejected})
                words = outputs["transcribe"]["words"]
                base_turns = refined.get("base_turns") or [
                    {**turn, "text": turn.get("base", turn["text"])} for turn in turns
                ]
                mapped = locate_starts_from_base(paragraphs, turns, words, base_turns)
                exact = locate_paragraph_edges(paragraphs, turns, words, starts_only=True)
                starts = [
                    a or ({"start": b["start"], "method": "exact_word_match"}
                          if b["start"] is not None else None)
                    for a, b in zip(mapped, exact, strict=True)
                ]
                blocks = playback_blocks(paragraphs, turns)
                insert_punctuation(paragraphs, blocks, punctuation)
                value = audio.align_starts(media, {**refined, "blocks": blocks},
                                           out, aligner, starts)
                value["segmentation"] = "combined-punctuation-start-timing.v3"
            else:
                blocks = imported_blocks if cues is not None else outputs["timing"]["blocks"]
                if stage == "speakers":
                    cues_for_roles = [turn for block in blocks for turn in block["cues"]]
                    value = (
                        speaker_roles(cues_for_roles, media, out, transport=flash_transport, agy_model=agy_model)
                        if flash_transport != "api"
                        else speaker_roles(cues_for_roles, media, out)
                    )
                elif stage == "repetitions":
                    if audio_repetitions:
                        value = audio_repetition_proposals(
                            blocks, media, out, protected,
                            transport=flash_transport,
                            flash_model=flash_model,
                            agy_model=agy_model,
                        )
                    else:
                        value = (
                            repetition_proposals(blocks, out, protected, transport=sol_transport)
                            if sol_transport != "api"
                            else repetition_proposals(blocks, out, protected)
                        )
                else:
                    value = editor_layout(blocks, outputs["speakers"],
                                          outputs["repetitions"], protected,
                                          allow_false_start=audio_repetitions)
                    if cues is None:
                        value.update(omissions_for_review=outputs["timing"]["omissions_for_review"],
                                     coverage=outputs["timing"]["coverage"])
            saved = {"input_sha256": input_sha, "value": value, "output_sha256": object_sha(value)}
        if saved["input_sha256"] != input_sha or saved["output_sha256"] != object_sha(saved["value"]):
            raise ValueError(f"Invalid {stage} checkpoint")
        if stage == "timing" and saved["value"].get("segmentation") != "combined-punctuation-start-timing.v3":
            raise ValueError("Legacy timing checkpoint: restart at timing in a new output directory")
        if stage == "layout" and saved["value"].get("speaker_display_policy") != SPEAKER_DISPLAY_POLICY:
            raise ValueError("Legacy speaker layout checkpoint: restart at layout in a new output directory (no model calls)")
        save_json(checkpoint, saved)
        outputs[stage] = saved["value"]
        if stage == through:
            return outputs[stage]
    return outputs["layout"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("media", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--cues", type=Path, help="Import already refined and timed cues")
    parser.add_argument("--aligner-python", type=Path)
    parser.add_argument("--from-stage", choices=STAGES)
    parser.add_argument("--speaker-name", help="Known lecturer name for Flash, e.g. 王守仁（王教授）")
    parser.add_argument("--flash-model", help="Override Gemini refinement model, e.g. gemini-3.8-flash or gemini-4-hydrogen")
    parser.add_argument("--refine-mode", choices=["full", "patch"], default="full")
    parser.add_argument("--flash-transport", choices=["api", "agy"], default="api")
    parser.add_argument("--agy-model", default="gemini-4-hydrogen-low")
    parser.add_argument("--sol-transport", choices=["api", "codex"], default="api",
                        help="Use codex subscription for gpt-6.1-sol punctuation and soft deletions")
    parser.add_argument("--audio-repetitions", action="store_true",
                        help="Listen to source audio for stutter and false-start soft deletions")
    parser.add_argument("--prior-run", type=Path)
    parser.add_argument("--protected", type=Path, help="JSON object mapping paragraph numbers to protected rows")
    args = parser.parse_args()
    result = run(read_json(args.cues) if args.cues else None, args.media, args.out,
                 start=args.from_stage, prior=args.prior_run, aligner=args.aligner_python,
                 protected=read_json(args.protected) if args.protected else None,
                 speaker_name=args.speaker_name, flash_model=args.flash_model,
                 refine_mode=args.refine_mode, flash_transport=args.flash_transport,
                 agy_model=args.agy_model, sol_transport=args.sol_transport,
                 audio_repetitions=args.audio_repetitions)
    print(json.dumps({"paragraphs": len(result["paragraphs"]), "repetitions_marked": result["repetitions_marked"]}))


if __name__ == "__main__":
    main()
