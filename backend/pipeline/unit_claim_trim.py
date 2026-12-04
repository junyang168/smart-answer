"""Cut the last sentence off one Claim of a generated unit argument (#913), and nothing else.

Used when a reviewer finds that a Claim's final sentence misstates what he said and the same point is
already written correctly by another Claim of the unit. The edit is deletion only: the new statement must
be the old one up to a sentence end, so no word is added. The files derived from the candidate (blind
reading, receipt, Markdown) are rebuilt from it, every file that described the old text is moved to
``pre-trim/<sha>/``, and ``trims.json`` records before, after, both candidate digests and who authorised it.

The fidelity check binds to the exact candidate, so it must be run again afterwards (``--phase a`` then
``--phase b`` of series_unit_pipeline). The round-trip files keep describing the text before the cut; the
record says so and a reader should not take them as a check of the trimmed text.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

from backend.pipeline import claim_unit_argument as unit_arg
from backend.pipeline import evidence_refresh as artifacts

SENTENCE_ENDS = "。；！？"
# Files that describe the old candidate; moved aside rather than deleted.
STALE = ("unit-argument.json", "unit-argument-reading.json", "unit-argument-receipt.json", "unit-argument.md",
         "fidelity_summary.json", "fidelity/prefilter.json", "fidelity/fidelity-final.json")


def trim(unit_dir: Path, claim_id: str, dropped: str, *, reason: str, authorized_by: str) -> dict[str, Any]:
    unit_dir = Path(unit_dir)
    candidate = json.loads((unit_dir / "unit-argument.json").read_text(encoding="utf-8"))
    receipt = json.loads((unit_dir / "unit-argument-receipt.json").read_text(encoding="utf-8"))
    before_sha = artifacts.digest(candidate)
    if before_sha != receipt["candidate_sha256"]:
        raise ValueError("unit-argument.json is not the candidate its receipt describes")
    old = candidate["claims"][claim_id]["statement"]
    if candidate["nodes"][claim_id]["statement"] != old:
        raise ValueError(f"{claim_id}: claims and nodes disagree on the statement")
    if not dropped or not old.endswith(dropped):
        raise ValueError(f"{claim_id}: the statement does not end with the sentence to drop")
    new = old[: len(old) - len(dropped)]
    if not new.strip() or new[-1] not in SENTENCE_ENDS or old[: len(new)] != new:
        raise ValueError(f"{claim_id}: the cut must leave whole sentences that were already there")

    archive = unit_dir / "pre-trim" / before_sha[:12]
    if archive.exists():
        raise ValueError(f"already trimmed from this candidate: {archive}")
    for rel in STALE:
        src = unit_dir / rel
        if src.exists():
            (archive / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(archive / rel))

    candidate["claims"][claim_id]["statement"] = new
    candidate["nodes"][claim_id]["statement"] = new
    after_sha = artifacts.digest(candidate)
    artifacts.save(unit_dir / "unit-argument.json", candidate)
    artifacts.save(unit_dir / "unit-argument-reading.json", unit_arg.blind_reading(candidate))
    new_receipt = {**receipt, "candidate_sha256": after_sha}
    artifacts.save(unit_dir / "unit-argument-receipt.json", new_receipt)
    (unit_dir / "unit-argument.md").write_text(unit_arg.render(candidate, new_receipt), encoding="utf-8")

    log_path = unit_dir / "trims.json"
    log = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
    entry = dict(claim_id=claim_id, before=old, after=new, dropped=dropped, reason=reason, authorized_by=authorized_by,
                 candidate_sha256_before=before_sha, candidate_sha256_after=after_sha, archive=str(archive),
                 roundtrip_describes_candidate=before_sha)
    log.append(entry)
    artifacts.save(log_path, log)
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit-dir", type=Path, required=True)
    parser.add_argument("--claim", required=True, help="Claim id inside the unit, e.g. C007")
    parser.add_argument("--drop", required=True, help="The exact last sentence to remove")
    parser.add_argument("--reason", required=True)
    parser.add_argument("--authorized-by", required=True)
    args = parser.parse_args(argv)
    print(json.dumps(trim(args.unit_dir, args.claim, args.drop, reason=args.reason, authorized_by=args.authorized_by),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
