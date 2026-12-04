"""Collect reusable audio evidence for one recording's soft deletions."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path

from backend.pipeline.listening_cut_evidence import produce
from backend.pipeline.slide_pilot_models import VisionReviewer
from backend.pipeline.transcript_gemini_proofreading import saved_response


def review_in(folder):
    from google.genai import types

    def review(prompt, schema, clips):
        model = VisionReviewer("gemini", prompt, schema)
        parts = [types.Part.from_text(text=prompt)]
        binding = {}
        for label, audio in clips:
            parts.extend((types.Part.from_text(text=label),
                          types.Part.from_bytes(data=audio, mime_type="audio/wav")))
            binding[label] = hashlib.sha256(audio).hexdigest()
        packet = {"clips": binding, "schema": schema}
        name = clips[0][0]
        previous = folder / f"{name}.request.json"
        if previous.exists() and json.loads(previous.read_text()) != {
            "model": model.model, "prompt": prompt, "config": model.config, "input": packet
        }:
            name += "-" + hashlib.sha256(json.dumps([prompt, packet, model.config],
                                                    sort_keys=True).encode()).hexdigest()
        return saved_response(folder, name, model, packet,
                              lambda: model.generate(parts))

    return review


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("title")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / ".review.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print(produce(args.data, args.title, args.out, review_in(args.out)))
