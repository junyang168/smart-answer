"""Explicit, resumable Gmail scan import; never changes mailbox state.

Download first, inspect the batch, then run again with --apply --rotate 180.
Chapter is supplied by the owner, not inferred from attachment order.
Uses the existing OCR prompt/model without changing their contract.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, datetime, timedelta
from email.utils import parseaddr
import fcntl
import json
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

if __name__ == "__main__":
    # Load model and data configuration before importing the existing OCR module.
    from dotenv import load_dotenv
    root = Path(__file__).resolve().parents[2]
    load_dotenv(root / "backend" / ".env")
    load_dotenv(root / ".env")

from backend.config.reference_commentary_paths import reference_commentary_paths
from backend.reference_commentary.images import PHOTO_SUFFIXES, PageImage, _run, photo_to_jpeg
from backend.reference_commentary.inbox import load_ledger, save_ledger, process_scan, log, problems_for_folder, write_problems
from backend.reference_commentary.ocr import OcrPage, ocr_page, OCR_MODEL, PROMPT
from backend.reference_commentary.store import _atomic_write, sha256_bytes
from backend.reference_commentary.volumes import resolve_folder
from backend.sunday_assistant.gmail_source import Gmail, configuration, token_path

SUBJECT = "Your scanned files are ready"
SENDER = "junyang168@gmail.com"
ZONE = ZoneInfo("America/Chicago")


def attachment_parts(payload):
    """Walk nested MIME parts, including Gmail's inline attachment data."""
    found = []
    def visit(part):
        name = part.get("filename", "")
        if name and Path(name).suffix.lower() in PHOTO_SUFFIXES:
            body = part.get("body") or {}
            found.append({"part_id": part.get("partId", ""), "filename": name,
                          "attachment_id": body.get("attachmentId"),
                          "inline_data": body.get("data"), "size": int(body.get("size", 0))})
        for child in part.get("parts", []):
            visit(child)
    visit(payload)
    return found


def matching_message(raw, day):
    headers = {h["name"].lower(): h["value"] for h in raw.get("payload", {}).get("headers", [])}
    return (parseaddr(headers.get("from", ""))[1].lower() == SENDER
            and headers.get("subject", "").strip() == SUBJECT
            and datetime.fromtimestamp(int(raw["internalDate"]) / 1000, ZONE).date() == day)


def save_json(path, value):
    _atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def prepared_image(path, rotation):
    if not rotation:
        return photo_to_jpeg(path)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "upright.jpg"
        _run(["sips", "-r", str(rotation), str(path), "--out", str(out)])
        return photo_to_jpeg(out)


def download_batch(client, day, batch, chapter, expected_messages, expected_images):
    manifest_path = batch / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        if (manifest["day"], manifest["chapter"], manifest["mailbox"]) != (day.isoformat(), chapter, client.mailbox):
            raise ValueError("batch identity changed")
    else:
        # Gmail search dates use Pacific midnight; widen then enforce Dallas date locally.
        query = (f'from:{SENDER} subject:"{SUBJECT}" has:attachment '
                 f'after:{(day-timedelta(days=1)):%Y/%m/%d} before:{(day+timedelta(days=2)):%Y/%m/%d}')
        messages, page_token = [], None
        while True:
            params = {"q": query, "maxResults": 100, "includeSpamTrash": "false"}
            if page_token:
                params["pageToken"] = page_token
            result = client.get("messages", **params)
            for row in result.get("messages", []):
                raw = client.get("messages/" + row["id"], format="full")
                if matching_message(raw, day):
                    messages.append(raw)
            page_token = result.get("nextPageToken")
            if not page_token:
                break
        items = []
        for raw in messages:
            for part in attachment_parts(raw["payload"]):
                # Neither email filenames nor part IDs become paths.
                suffix = Path(part["filename"]).suffix.lower()
                key = sha256_bytes(f'{raw["id"]}:{part["part_id"]}'.encode())[:20]
                data = client.attachment(raw["id"], part)
                dest = batch / "attachments" / (key + suffix)
                _atomic_write(dest, data)
                items.append({"message_id": raw["id"], "part_id": part["part_id"],
                              "filename": part["filename"], "file": str(dest.relative_to(batch)),
                              "sha256": sha256_bytes(data), "bytes": len(data)})
        manifest = {"day": day.isoformat(), "chapter": chapter, "mailbox": client.mailbox,
                    "sender": SENDER, "subject": SUBJECT, "message_count": len(messages), "items": items}
        if len(messages) != expected_messages or len(items) != expected_images:
            raise ValueError(f"expected {expected_messages} messages/{expected_images} images; found {len(messages)}/{len(items)}")
        save_json(manifest_path, manifest)
    if manifest["message_count"] != expected_messages or len(manifest["items"]) != expected_images:
        raise ValueError("saved batch count differs from requested scope")
    for item in manifest["items"]:
        if sha256_bytes((batch / item["file"]).read_bytes()) != item["sha256"]:
            raise ValueError("saved attachment hash mismatch")
    return manifest


def apply_batch(paths, batch, manifest, rotation, *, assignments=None, ocr=ocr_page):
    if assignments is None:
        assignments = {i["sha256"]: manifest["chapter"] for i in manifest["items"]}
    if set(assignments) != {i["sha256"] for i in manifest["items"]}:
        raise ValueError("chapter assignments must cover exactly the saved attachments")
    for chapter in assignments.values():
        resolve_folder("Matthew", f"ch{chapter:02d}")
    settings = {"rotation": rotation, "assignments": assignments, "model": OCR_MODEL,
                "prompt_sha256": sha256_bytes(PROMPT.encode())}
    paths.root.mkdir(parents=True, exist_ok=True)
    with paths.lock.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        settings_file = batch / "apply-settings.json"
        if settings_file.exists() and json.loads(settings_file.read_text()) != settings:
            raise ValueError("saved batch settings changed; reconcile before applying")
        save_json(settings_file, settings)
        ledger = load_ledger(paths)
        def prepare(item):
            digest = item["sha256"]
            chapter = assignments[digest]
            volume, _ = resolve_folder("Matthew", f"ch{chapter:02d}")
            previous = ledger["scans"].get(digest)
            if previous:
                if previous["volume_id"] != volume.volume_id or previous["chapter"] != chapter:
                    raise ValueError("attachment already assigned elsewhere")
                return item, None, None
            jpeg = prepared_image(batch / item["file"], rotation)
            cache_key = sha256_bytes(jpeg + OCR_MODEL.encode() + PROMPT.encode())
            cache = batch / "ocr" / (cache_key + ".json")
            if cache.exists():
                result = OcrPage(**json.loads(cache.read_text()))
            else:
                result = ocr(jpeg)
                save_json(cache, asdict(result))
            log(f'{item["filename"]} ({digest[:12]}) -> p. {result.printed_page}')
            return item, jpeg, result
        # Only OCR runs concurrently. Page-store and shared-ledger writes are serial.
        with ThreadPoolExecutor(max_workers=2) as pool:
            for item, jpeg, result in pool.map(prepare, manifest["items"]):
                chapter = assignments[item["sha256"]]
                folder = paths.inbox / "Matthew" / f"ch{chapter:02d}"
                dest = folder / (manifest["day"] + "-" + Path(item["file"]).name)
                raw = (batch / item["file"]).read_bytes()
                _atomic_write(dest, raw)
                if jpeg is None:
                    continue
                provenance = {"gmail_message_id": item["message_id"], "gmail_part_id": item["part_id"],
                              "gmail_filename": item["filename"], "mailbox": manifest["mailbox"],
                              "rotation": rotation, "chapter_assignment": "explicit batch assignment"}
                entry = process_scan(paths, dest, "Matthew", folder.name, raw,
                                     scan=lambda _: [PageImage(jpeg, None)], ocr=lambda _: result,
                                     source_metadata=provenance)
                ledger["scans"][item["sha256"]] = entry
                save_ledger(paths, ledger)
        entries = [ledger["scans"][i["sha256"]] for i in manifest["items"]]
        problems = problems_for_folder(entries, [])
        for chapter in set(assignments.values()):
            folder_entries = [e for e in entries if e["chapter"] == chapter]
            write_problems(paths.inbox / "Matthew" / f"ch{chapter:02d}", problems_for_folder(folder_entries, []))
        report = {"attachments": len(entries), "pages": sorted({p["printed_page"] for e in entries for p in e["pages"]}, key=lambda p: int(p) if p.isdigit() else -1),
                  "unassigned": sum(len(e["unassigned"]) for e in entries), "problems": problems}
        save_json(batch / "report.json", report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--chapter", required=True, type=int)
    parser.add_argument("--expected-messages", required=True, type=int)
    parser.add_argument("--expected-images", required=True, type=int)
    parser.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=0)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--assignments", type=Path, help="optional JSON: original SHA-256 -> verified chapter")
    args = parser.parse_args()
    resolve_folder("Matthew", f"ch{args.chapter}")
    paths = reference_commentary_paths()
    batch = paths.root / "gmail-imports" / f"{args.date}-ch{args.chapter:02d}"
    config = configuration()
    if not config:
        raise ValueError("Gmail is not configured")
    client = Gmail(SENDER, token_path(config, SENDER))
    manifest = download_batch(client, args.date, batch, args.chapter, args.expected_messages, args.expected_images)
    log(f'saved {len(manifest["items"])} attachments to {batch}; apply={args.apply}')
    if args.apply:
        assignments = json.loads(args.assignments.read_text()) if args.assignments else None
        log(str(apply_batch(paths, batch, manifest, args.rotate, assignments=assignments)))


if __name__ == "__main__":
    main()
