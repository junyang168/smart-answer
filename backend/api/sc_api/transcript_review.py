"""Compatible transcript proofreading: canonical arrays + SHA-bound sidecars.

No model calls or knowledge writes. Every writer holds the same workflow lock;
prepared multi-file operations are rolled forward before another command runs.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import quote
import re
import tempfile
import uuid


def encoded(value):
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def same_edit_period(newer, older):
    if (
        not newer
        or newer["kind"] != "edit"
        or older["kind"] != "edit"
        or newer["actor"] != older["actor"]
        or newer["revision"] != older["revision"] + 1
    ):
        return False
    try:
        gap = datetime.fromisoformat(newer["time"]) - datetime.fromisoformat(older["time"])
    except (ValueError, TypeError):
        return False
    return 0 <= gap.total_seconds() < 30 * 60


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def pending_timing_ids(rows,context):
    from backend.pipeline.source_projection import live_text
    timing=context.get('timing_quality') or {}
    holds=pending_source_ids(rows,context)
    if holds:return holds
    if not timing or timing.get('status')=='qualified':return []
    states=timing.get('paragraph_states') or {}
    active=[str(p['index']) for p in rows if p.get('type')!='subtitle' and live_text(p.get('text','')).strip()]
    missing=[pid for pid in active if states.get(pid,{}).get('status')!='qualified']
    if missing:return missing
    bad=[pid for pid,s in states.items() if s.get('status')!='qualified']
    known={str(p['index']) for p in rows}
    if timing.get('status') in ('withheld','editor_draft_only') and bad and all(pid in known and pid not in active for pid in bad):return []
    return ['unresolved_timing_quality']


def pending_source_ids(rows,context):
    from backend.pipeline.source_projection import live_text
    holds=(context.get('timing_quality') or {}).get('source_holds') or {}
    return [str(p['index']) for p in rows if str(p['index']) in holds and live_text(p.get('text','')).strip()]


def read(path, default=None):
    return json.loads(path.read_bytes()) if path.exists() else copy.deepcopy(default)


def atomic(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name, dir=path.parent)
    try:
        os.fchmod(fd, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


from .roles import role_permissions

class ReviewError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)



class ReviewStore:
    def __init__(self, root: Path, *, public_api_base="/api/sc_api/review_public", permission_root: Path | None = None):
        self.root = Path(root)
        self.permission_root = Path(permission_root) if permission_root is not None else self.root
        self.public_api_base = public_api_base

    def folder(self, item):
        if (
            not item
            or item in (".", "..")
            or any(c in item for c in "/\\\x00")
            or len(item) > 240
        ):
            raise ReviewError(400, "無效的講道 ID")
        return self.root / "transcript_review" / item

    def enabled(self, item):
        return (self.folder(item) / "context.json").is_file()

    @contextmanager
    def lock(self, item):
        folder = self.folder(item)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "workflow.lock").open("a+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            if (folder / "production-link.json").exists():
                raise ReviewError(409, "此稿已移交正式資料，請重新載入編輯頁；本機修改仍保留")
            self.recover(item)
            yield

    def recover(self, item):
        for path in sorted((self.folder(item) / "operations").glob("*.prepared.json")):
            op = read(path)
            operation_id = path.name.removesuffix(".prepared.json")
            receipt_path = path.with_name(operation_id + ".json")
            if not receipt_path.exists():
                if any(e["path"] == "config/sermon.json" for e in op["files"]):
                    with (self.root / "config/.sermon-review.lock").open(
                        "a+b"
                    ) as catalog_lock:
                        fcntl.flock(catalog_lock, fcntl.LOCK_EX)
                        self.install(op)
                else:
                    self.install(op)
                atomic(
                    receipt_path,
                    {
                        k: v
                        for k, v in {**op, "state": "committed"}.items()
                        if k != "files"
                    },
                )
            self.remove_prepared(path)

    @staticmethod
    def remove_prepared(path):
        path.unlink(missing_ok=True)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def execute(self, item, operation_id, operation):
        folder = self.folder(item) / "operations"
        pending = folder / f"{operation_id}.prepared.json"
        atomic(pending, operation)
        self.install(operation)
        atomic(
            folder / f"{operation_id}.json",
            {
                k: v
                for k, v in {**operation, "state": "committed"}.items()
                if k != "files"
            },
        )
        self.remove_prepared(pending)
        return operation["result"]

    def journal_entry(self, path, value, item):
        entry = {
            "path": str(path.relative_to(self.root)),
            "before": file_hash(path),
            "value": value,
        }
        if entry["path"] == "config/sermon.json":
            entry["catalog_item"] = item
            entry["before_row"] = next(
                (r for r in read(path, []) if r["item"] == item), None
            )
        return entry

    def install(self, op):
        # Catalog operations compare and replace only their own sermon row.
        # Another sermon's successful edit must survive recovery of this one.
        for entry in op["files"]:
            target = self.root / entry["path"]
            if "catalog_item" in entry:
                item = entry["catalog_item"]
                current = next((r for r in read(target, []) if r["item"] == item), None)
                after = next(r for r in entry["value"] if r["item"] == item)
                valid = current in (entry["before_row"], after)
            else:
                valid = file_hash(target) in (entry["before"], digest(entry["value"]))
            if not valid:
                raise ReviewError(409, "偵測到未預期的檔案版本；修改已保留，請解決衝突")
        for entry in op["files"]:
            target = self.root / entry["path"]
            if "catalog_item" in entry:
                item = entry["catalog_item"]
                rows = read(target, [])
                after = next(r for r in entry["value"] if r["item"] == item)
                rows = [after if r["item"] == item else r for r in rows]
                if all(r["item"] != item for r in rows):
                    rows.append(after)
                if read(target) != rows:
                    atomic(target, rows)
            elif file_hash(target) != digest(entry["value"]):
                atomic(target, entry["value"])

    def permissions(self, actor):
        config = read(self.permission_root / "config/config.json", {})
        return role_permissions(config, actor)

    def meta(self, item):
        rows = read(self.root / "config/sermon.json", [])
        row = next((m for m in rows if m["item"] == item), None)
        if row is None:
            raise ReviewError(404, "找不到講道")
        return rows, row

    def require(self, actor, item, *, write=False, epoch=None):
        permissions = self.permissions(actor)
        _, meta = self.meta(item)
        if not any(p.startswith("read") for p in permissions):
            raise ReviewError(403, "沒有讀取權限")
        if write:
            if meta.get("assigned_to") != actor or not permissions.intersection(
                {"write_owned_item", "write_any_item"}
            ):
                raise ReviewError(403, "只有當前認領人可以修改；管理員請先明確接手")
            if not epoch or epoch != meta.get("assignment_epoch"):
                raise ReviewError(409, "認領已變更，請保留修改並重新載入")
        return meta, permissions

    def load(self, item):
        context = read(self.folder(item) / "context.json")
        if context is None:
            raise ReviewError(404, "此講道尚未採用圖文審核資料")
        rows = read(self.root / "script_review" / f"{item}.json")
        if (
            file_hash(self.root / "script_review" / f"{item}.json")
            != context["script_sha256"]
        ):
            raise ReviewError(409, "逐字稿與審核資料版本不一致；不會覆蓋現有修改")
        return rows, context

    def document(self, actor, item):
        with self.lock(item):
            meta, permissions = self.require(actor, item)
            rows, context = self.load(item)
            value = self.document_value(rows, context)
            return {
                **value,
                "version": digest(value),
                "header": {
                    k: (meta.get(k) or "")[:512]
                    for k in ("title", "assigned_to_name", "assigned_to")
                },
                "actor": actor,
                "epoch": meta.get("assignment_epoch"),
                "can_edit": meta.get("assigned_to") == actor
                and bool(
                    permissions.intersection({"write_owned_item", "write_any_item"})
                ),
                "can_claim": not meta.get("assigned_to")
                and bool(permissions.intersection({"assign_item", "assign_any_item"})),
                "can_takeover": "assign_any_item" in permissions,
                "can_publish": meta.get("assigned_to") == actor
                and "assign_item" in permissions
                and "assign_any_item" not in permissions,
                "published": self.active_publication(item, meta),
                **self.slide_review_projection(item, rows, context),
                **self.target_shas(rows, context),
            }

    def explanation_index(self, item, rows, context, *, committed_imports=None):
        from backend.pipeline.slide_explanation_bindings import resolve_explanation_bindings, explanation_members
        from .slide_review_policy import committed_slide_imports
        bindings = resolve_explanation_bindings(item,rows,context,committed_slide_imports(self,item) if committed_imports is None else committed_imports)
        return {sid: [b['paragraph_id'] for b in explanation_members(value)] for sid,value in bindings.items()}

    def slide_review_projection(self, item, rows, context):
        from .slide_review_policy import committed_slide_imports
        imports = committed_slide_imports(self,item)
        return {"slide_review_status": self.slide_review_status(item,rows,context,committed_imports=imports),
                "slide_explanation_index": self.explanation_index(item,rows,context,committed_imports=imports)}

    def slide_review_status(self, item, rows, context, *, committed_imports=None):
        from .slide_review_policy import slide_review_status
        return slide_review_status(self, item, rows, context, committed_imports=committed_imports)

    def document_value(self, rows, c):
        return {"script": rows, "context": c, **self.target_shas(rows, c)}

    def target_shas(self, rows, c):
        return {
            "paragraph_shas": {
                p["index"]: digest(
                    {"text": p["text"], **c["paragraph_bindings"].get(p["index"], {})}
                )
                for p in rows
            },
            "group_shas": {
                g["id"]: digest(self.group_target(c, g)) for g in c["groups"]
            },
        }

    def active_publication(self, item, meta):
        pub = read(self.root / "script_published" / f"{item}.json", {})
        return bool(
            pub
            and (
                pub.get("metadata", {}).get("review_revision") is not None
                or meta.get("status") == "published"
            )
        )

    def receipt(self, item, operation_id, actor, request=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", operation_id or ""):
            raise ReviewError(400, "缺少有效操作 ID")
        path = self.folder(item) / "operations" / f"{operation_id}.json"
        op = read(path)
        if op:
            if op["actor"] != actor:
                raise ReviewError(403, "此操作不屬於目前使用者")
            if request is not None and op["request_sha256"] != digest(request):
                raise ReviewError(409, "操作 ID 已用於不同修改")
            if op["state"] != "committed":
                raise ReviewError(409, "操作尚待恢復")
            return op["result"]
        return None

    def commit(
        self, item, actor, operation_id, request, rows, context, kind, *, extra=None
    ):
        before_script_sha256 = context["script_sha256"]
        context = copy.deepcopy(context)
        context["revision"] += 1
        if kind != "import_slide_bindings":
            context["script_sha256"] = digest(rows)
        revision = context["revision"]
        folder = self.folder(item)
        if (folder / "revisions" / f"{revision:08}.json").exists():
            raise ReviewError(409, "歷史版本已存在，不覆寫既有版本")
        snapshot = {
            "revision": revision,
            "actor": actor,
            "time": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "operation_id": operation_id,
            "script": rows,
            "context": context,
            "parent_revision_sha256": file_hash(
                folder / "revisions" / f"{revision - 1:08}.json"
            )
            if revision > 1
            else file_hash(folder / "legacy-baseline.json"),
            "before_script_sha256": before_script_sha256,
            "after_script_sha256": context["script_sha256"],
            "before_context_sha256": file_hash(folder / "context.json"),
            "after_context_sha256": digest(context),
            "change_targets": [
                {"kind": op.get("kind"), "id": op.get("id")}
                for op in request.get("operations", [])
            ],
        }
        for path, value in (extra or {}).items():
            if path == self.root / "script_published" / f"{item}.json":
                value["metadata"]["review_snapshot_sha256"] = digest(snapshot)
        result = {
            "revision": revision,
            "version": digest(self.document_value(rows, context)),
            "operation_id": operation_id,
            "revision_sha256": digest(snapshot),
            **self.target_shas(rows, context),
            "reviews": context["reviews"],
            **self.slide_review_projection(item, rows, context),
        }
        if any(op.get("kind") == "resolve_slide_material" for op in request.get("operations", [])):
            result["visual_assets"] = context["visual_assets"]
        if any(op.get("kind") == "paragraph_timing" for op in request.get("operations", [])):
            result["paragraph_bindings"] = context["paragraph_bindings"]
            result["timing_quality"] = context.get("timing_quality")
        if any(op.get("kind") == "resolve_transcript_refinement_issue" for op in request.get("operations", [])):
            result["transcript_refinement"] = context.get("transcript_refinement")
            result["timing_quality"] = context.get("timing_quality")
        if any(op.get("kind") in ("text", "paragraph_review") for op in request.get("operations", [])):
            result["timing_quality"] = context.get("timing_quality")
        files = {}
        if kind != "import_slide_bindings":
            files[self.root / "script_review" / f"{item}.json"] = rows
        files.update({
            folder / "pipeline-document-version.json": {
                "version": result["version"],
                "script_sha256": context["script_sha256"],
                "timings_sha256": digest(context.get("paragraph_bindings", {})),
            },
            folder / "context.json": context,
            folder / "revisions" / f"{revision:08}.json": snapshot,
            **(extra or {}),
        })
        op = {
            "state": "prepared",
            "actor": actor,
            "request_sha256": digest(request),
            "result": result,
            "files": [
                self.journal_entry(path, value, item) for path, value in files.items()
            ],
        }
        return self.execute(item, operation_id, op)

    def version(self, rows, context, expected):
        if not expected or digest(self.document_value(rows, context)) != expected:
            raise ReviewError(412, "稿件已更新；本機修改已保留，請比較後再同步")

    def mutate(self, actor, item, request):
        with self.lock(item):
            self.require(actor, item)
            prior = self.receipt(item, request.get("operation_id"), actor, request)
            if prior:
                return prior
            self.require(actor, item, write=True, epoch=request.get("epoch"))
            rows, c = self.load(item)
            self.version(rows, c, request.get("version"))
            by_id = {p["index"]: p for p in rows}
            for op in request.get("operations", []):
                kind, key = op.get("kind"), op.get("id")
                if kind == "text":
                    if key not in by_id or not isinstance(op.get("text"), str):
                        raise ReviewError(400, "無效段落")
                    if by_id[key]["text"] != op["text"]:
                        before_content_sha256 = digest({"text": by_id[key]["text"], **c["paragraph_bindings"].get(key, {})})
                        by_id[key]["text"] = op["text"]
                        by_id[key]["user_id"] = actor
                        c["reviews"].pop("p:" + key, None)
                        from .transcript_source_review import resolve_asr_notice
                        resolve_asr_notice(c, rows, actor, key, 'human_text_edit', before_content_sha256=before_content_sha256)
                elif kind == "subtitles":
                    from backend.pipeline.sermon_subtitle_persistence import apply_insertions, SubtitlePersistenceError
                    if op.get("source_version") != request.get("version"):
                        raise ReviewError(412, "小標題建議的逐字稿已更新，請重新產生")
                    if any(v.get("kind") == "text" and v.get("id") in c["paragraph_bindings"]
                           for v in request.get("operations", [])):
                        raise ReviewError(412, "請先儲存口述修改，再產生小標題")
                    insertions = op.get("insertions")
                    if (not isinstance(insertions, list) or not 1 <= len(insertions) <= 200
                            or any(not isinstance(v, dict) or not isinstance(v.get("text"), str)
                                   or not isinstance(v.get("after_index"), str) or type(v.get("level")) is not int
                                   for v in insertions)):
                        raise ReviewError(400, "沒有有效的小標題建議")
                    # The shared helper preserves every existing physical row verbatim.
                    try:
                        updated = apply_insertions(rows, insertions,
                            source_sha256=digest({"operation": request["operation_id"], "rows": rows}), user_id=actor)
                    except (SubtitlePersistenceError, TypeError, ValueError) as exc:
                        raise ReviewError(400, str(exc)) from exc
                    rows[:] = updated
                    by_id = {p["index"]: p for p in rows}
                elif kind == "remove_subtitle":
                    if key not in by_id or by_id[key].get("type") != "subtitle":
                        raise ReviewError(400, "只能移除小標題，不能刪除口述段落")
                    rows[:] = [p for p in rows if p["index"] != key]
                    by_id.pop(key)
                    c["reviews"].pop("p:" + key, None)
                elif kind == "resolve_transcript_refinement_issue":
                    from backend.pipeline.transcript_slide_refinement import resolve_issue
                    resolve_issue(c, rows, key, actor, op.get("decision"), op.get("content_sha256"))
                elif kind == "paragraph_timing":
                    self.confirm_paragraph_timing(item, actor, c, by_id.get(key), op)
                elif kind == "paragraph_review":
                    if key not in c["paragraph_bindings"] or op.get("decision") not in (
                        "confirmed",
                        "question",
                        "pending",
                    ):
                        raise ReviewError(400, "無效確認")
                    target = {
                        "text": by_id[key]["text"],
                        **c["paragraph_bindings"].get(key, {}),
                    }
                    if op.get("content_sha256") != digest(target):
                        raise ReviewError(412, "確認內容已改變")
                    if op.get('decision')=='confirmed':
                        from .transcript_source_review import resolve_asr_notice
                        resolve_asr_notice(c, rows, actor, key, 'human_paragraph_review')
                        if key in pending_source_ids(rows,c):
                            raise ReviewError(409,'本段仍有音源不清或實質來源疑點，請先處理對應問題。')
                    c["reviews"]["p:" + key] = {
                        "decision": op["decision"],
                        "sha256": digest(target),
                        "actor": actor,
                        "time": datetime.now(timezone.utc).isoformat(),
                    }
                elif kind == "resolve_slide_material":
                    from backend.pipeline.slide_change_pilot import object_sha
                    from backend.pipeline.original_slide_extraction import validate_markdown
                    asset = c["visual_assets"].get(key)
                    material = (asset or {}).get("source_material")
                    if not material or op.get("decision") not in ("confirm_markdown", "use_original_png"):
                        raise ReviewError(400, "無效投影片人工裁決")
                    if op.get("material_sha256") != object_sha(material):
                        raise ReviewError(412, "待裁決材料版本已改變")
                    if file_hash(self.root / asset["image"]) != asset["image_sha256"]:
                        raise ReviewError(412, "待裁決原圖版本已改變")
                    text = op.get("markdown", "")
                    if not isinstance(text, str) or op["decision"] == "confirm_markdown" and not text.strip():
                        raise ReviewError(400, "請填寫人工裁決後的文字")
                    if op["decision"] == "use_original_png": text = ""
                    try: validate_markdown(text)
                    except ValueError as exc: raise ReviewError(400, "請核對標色範圍的起止標記") from exc
                    asset["manual_resolution"] = {"decision": op["decision"], "markdown": text,
                        "markdown_sha256": hashlib.sha256(text.encode()).hexdigest(),
                        "material_sha256": object_sha(material), "image_sha256": asset["image_sha256"],
                        "actor": actor, "time": datetime.now(timezone.utc).isoformat()}
                    for g in c["groups"]:
                        if any(c["occurrences"][sid]["asset_id"] == key for sid in g["member_ids"]):
                            old = c["reviews"].get("g:" + g["id"], {})
                            if old.get("decision") == "confirmed": c["reviews"].pop("g:" + g["id"], None)
                elif kind == "ocr":
                    asset = c["visual_assets"].get(key)
                    if asset and asset.get("source_material"):
                        raise ReviewError(409, "此附件使用原圖與覆核 Markdown，不能經舊 OCR 區域操作改寫")
                    region = next(
                        (
                            r
                            for r in (asset or {})
                            .get("content", {})
                            .get("text_regions", [])
                            if r["id"] == op.get("region_id")
                        ),
                        None,
                    )
                    if region is None or not isinstance(op.get("text"), str):
                        raise ReviewError(400, "無效 OCR 區域")
                    region["text"] = op["text"]
                    asset["visible_text"] = "\n".join(
                        r["text"] for r in asset["content"]["text_regions"]
                    )
                    asset["svg_review_status"] = "unreviewed_model_candidate"
                    for g in c["groups"]:
                        if any(
                            c["occurrences"][s]["asset_id"] == key
                            for s in g["member_ids"]
                        ):
                            c["reviews"].pop("g:" + g["id"], None)
                elif kind in ("representative", "placement", "hidden", "group_review"):
                    group = next((g for g in c["groups"] if g["id"] == key), None)
                    if group is None:
                        raise ReviewError(400, "無效圖片組")
                    if kind == "representative":
                        if op.get("slide_id") not in group["member_ids"]:
                            raise ReviewError(400, "代表圖必須來自本組原畫面")
                        group["slide_id"] = op["slide_id"]
                    elif kind == "placement":
                        if op.get("paragraph_id") not in c["paragraph_bindings"]:
                            raise ReviewError(400, "無效段落位置")
                        group["before_paragraph_id"] = op["paragraph_id"]
                    elif kind == "hidden":
                        if not isinstance(op.get("hidden"), bool) or not isinstance(
                            op.get("reason"), str
                        ):
                            raise ReviewError(400, "請說明圖片處置")
                        group["hidden"] = op["hidden"]
                        group["reason"] = op["reason"]
                    else:
                        if op.get("decision") == "confirmed" and (
                            (group["hidden"] and not group.get("reason", "").strip())
                            or (
                                not group["hidden"]
                                and group.get("before_paragraph_id") not in by_id
                            )
                        ):
                            raise ReviewError(400, "請先指定有效閱讀位置或隱藏原因")
                        from backend.pipeline.slide_material_resolution import valid_resolution
                        if op.get("decision") == "confirmed" and not group["hidden"] and any(
                            c["visual_assets"][c["occurrences"][sid]["asset_id"]].get("source_material", {}).get("human_review")
                            and not valid_resolution(c["visual_assets"][c["occurrences"][sid]["asset_id"]]) for sid in group["member_ids"]):
                            raise ReviewError(409, "關鍵疑點須先完成人工裁決，不能用一般確認略過")
                        target = self.group_target(c, group)
                        if op.get("content_sha256") != digest(target):
                            raise ReviewError(412, "圖片核對版本已改變")
                        if op.get("decision") not in (
                            "confirmed",
                            "question",
                            "pending",
                        ):
                            raise ReviewError(400, "無效確認")
                        c["reviews"]["g:" + key] = {
                            "decision": op["decision"],
                            "sha256": digest(target),
                            "actor": actor,
                            "time": datetime.now(timezone.utc).isoformat(),
                        }
                    if kind != "group_review":
                        c["reviews"].pop("g:" + key, None)
                elif kind == "bookmark":
                    if key not in c["paragraph_bindings"]:
                        raise ReviewError(400, "無效段落位置")
                    c.setdefault("bookmarks", {})[actor] = key
                elif kind == "metadata":
                    if not isinstance(op.get("value"), dict) or set(op["value"]) - {
                        "title",
                        "summary",
                        "keypoints",
                        "core_bible_verse",
                    }:
                        raise ReviewError(400, "無效講道資料")
                    if any(
                        not isinstance(v, str)
                        for k, v in op["value"].items()
                        if k != "core_bible_verse"
                    ):
                        raise ReviewError(400, "無效講道資料值")
                    if "core_bible_verse" in op["value"] and (
                        not isinstance(op["value"]["core_bible_verse"], list)
                        or any(
                            not isinstance(v, dict)
                            or set(v) - {"book", "chapter_verse", "text"}
                            or any(not isinstance(t, str) for t in v.values())
                            for v in op["value"]["core_bible_verse"]
                        )
                    ):
                        raise ReviewError(400, "無效經文")
                    c["editorial_metadata"].update(op["value"])
                else:
                    raise ReviewError(400, "不支援的修改")
            if not request.get("operations"):
                raise ReviewError(400, "沒有修改")
            return self.commit(
                item, actor, request["operation_id"], request, rows, c, "edit"
            )

    def confirm_paragraph_timing(self, item, actor, context, row, operation):
        if not row or row.get("type") == "subtitle":
            raise ReviewError(400, "無效段落")
        key = row["index"]
        bindings = context["paragraph_bindings"]
        binding = bindings.get(key)
        timing = context.get("timing_quality")
        if key in ((timing or {}).get("source_holds") or {}):
            raise ReviewError(409, "此段音源不清，須先處理原聲問題")
        start, end = operation.get("start_ms"), operation.get("end_ms")
        source = read(self.folder(item) / "source-record.json") or {}
        duration = source.get("duration_ms")
        if not binding or type(start) is not int or type(end) is not int or not (
            type(duration) is int and 0 <= start < end <= duration
        ):
            raise ReviewError(400, "起訖時間無效，請確認時間在錄音範圍內")

        previous = digest({"text": row["text"], **binding})
        binding.update(start_ms=start, end_ms=end)
        review = context["reviews"].get("p:" + key)
        if review and review.get("sha256") == previous:
            review["sha256"] = digest({"text": row["text"], **binding})

        if timing is None:
            timing = context["timing_quality"] = {"status": "qualified"}
        states = timing.setdefault("paragraph_states", {})
        states[key] = {
            **states.get(key, {}),
            "status": "qualified",
            "confirmed_by": actor,
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
        }
        if not timing.get("source_holds") and all(
            states.get(pid, {}).get("status") == "qualified" for pid in bindings
        ):
            timing["status"] = "qualified"

    @staticmethod
    def group_target(c, g):
        return {
            "group": g,
            "assets": {
                c["occurrences"][sid]["asset_id"]: c["visual_assets"][
                    c["occurrences"][sid]["asset_id"]
                ].get("source_material") and {"source_material": c["visual_assets"][c["occurrences"][sid]["asset_id"]]["source_material"],
                   "manual_resolution": c["visual_assets"][c["occurrences"][sid]["asset_id"]].get("manual_resolution")} or c["visual_assets"][c["occurrences"][sid]["asset_id"]].get("content")
                for sid in g["member_ids"]
            },
        }

    def claim(self, actor, item, request):
        with self.lock(item):
            meta, perms = self.require(actor, item)
            prior = self.receipt(item, request.get("operation_id"), actor, request)
            if prior:
                return prior
            rows, c = self.load(item)
            self.version(rows, c, request.get("version"))
            action = request.get("action")
            with (self.root / "config/.sermon-review.lock").open("a+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                metadata, meta = self.meta(item)
                if action == "claim":
                    if (
                        meta.get("assigned_to")
                        or not perms.intersection({"assign_item", "assign_any_item"})
                        or meta.get("status") == "in development"
                    ):
                        raise ReviewError(409, "已被認領或不能認領")
                    meta["assigned_to"] = actor
                elif action == "takeover":
                    if "assign_any_item" not in perms:
                        raise ReviewError(403, "沒有轉交權限")
                    meta["assigned_to"] = actor
                elif action == "unclaim":
                    self.require(actor, item, write=True, epoch=request.get("epoch"))
                    meta["assigned_to"] = None
                else:
                    raise ReviewError(400, "無效認領操作")
                meta["assignment_epoch"] = uuid.uuid4().hex
                config = read(self.permission_root / "config/config.json", {})
                meta["assigned_to_name"] = next(
                    (
                        u.get("name", actor)
                        for u in config.get("users", [])
                        if u["id"] == meta.get("assigned_to")
                    ),
                    None,
                )
                meta["assigned_to_date"] = (
                    datetime.now(timezone.utc).isoformat()
                    if meta["assigned_to"]
                    else None
                )
                meta["status"] = (
                    "published"
                    if self.active_publication(item, meta)
                    else ("assigned" if meta["assigned_to"] else "ready")
                )
                return self.commit(
                    item,
                    actor,
                    request["operation_id"],
                    request,
                    rows,
                    c,
                    action,
                    extra={self.root / "config/sermon.json": metadata},
                )

    def publish(self, actor, item, request):
        with self.lock(item):
            meta, perms = self.require(actor, item)
            prior = self.receipt(item, request.get("operation_id"), actor, request)
            if prior:
                return prior
            self.require(actor, item, write=True, epoch=request.get("epoch"))
            if "assign_item" not in perms or "assign_any_item" in perms:
                raise ReviewError(403, "沒有發佈權限")
            rows, c = self.load(item)
            self.version(rows, c, request.get("version"))
            if pending_source_ids(rows,c):
                raise ReviewError(409,'尚有音源不清的未確認粗稿，不能發佈或作為 Claim 證據。')
            pending_timing=pending_timing_ids(rows,c)
            if pending_timing:
                count=len(pending_timing)
                raise ReviewError(409,f'還有 {count} 段時間邊界尚未通過原聲核對，不能發佈。')
            missing = []
            for p in rows:
                if p.get("type") == "comment":
                    continue
                if p.get("type") == "subtitle":
                    if not p["text"].lstrip("#").strip():
                        raise ReviewError(409, "小標題不能留空，請填寫或移除")
                    continue
                target = {
                    "text": p["text"],
                    **c["paragraph_bindings"].get(p["index"], {}),
                }
                review = c["reviews"].get("p:" + p["index"], {})
                if review.get("decision") != "confirmed" or review.get(
                    "sha256"
                ) != digest(target):
                    missing.append("p:" + p["index"])
            slide_status = self.slide_review_status(item, rows, c)
            for g in c["groups"]:
                if slide_status[g["id"]]["status"] == "requires_review":
                    missing.append("g:" + g["id"])
            if missing:
                raise ReviewError(
                    409,
                    f"還有 {sum(v.startswith('p:') for v in missing)} 段口述、{sum(v.startswith('g:') for v in missing)} 組投影片未確認。請先完成核對。",
                )
            from backend.pipeline.slide_visual_evidence import render_svg

            script = copy.deepcopy(rows)
            for row in script:
                if row.get("type") in {"subtitle", "comment"}:
                    continue
                binding = c["paragraph_bindings"][row["index"]]
                row.update(
                    start_time=binding["start_ms"] / 1000
                    if binding["start_ms"] is not None
                    else None,
                    end_time=binding["end_ms"] / 1000
                    if binding["end_ms"] is not None
                    else None,
                )
                visuals = []
                for g in c["groups"]:
                    if g["hidden"] or g["before_paragraph_id"] != row["index"]:
                        continue
                    asset_id = c["occurrences"][g["slide_id"]]["asset_id"]
                    a = c["visual_assets"][asset_id]
                    if a.get("source_material"):
                        material = a["source_material"]
                        if file_hash(self.root / a["image"]) != a["image_sha256"]:
                            raise ReviewError(409, "原始投影片版本已改變，不能發佈")
                        image_url = f"{self.public_api_base}/{quote(item, safe='')}/assets/{asset_id}"
                        visuals.append(f'<figure data-transcript-slide="v1" data-source-image-sha256="{a["image_sha256"]}">\n<img src="{image_url}" alt="原始投影片（非口述）" />\n<figcaption>原始投影片（非口述）</figcaption>\n</figure>')
                        from backend.pipeline.slide_material_resolution import consumer_markdown
                        markdown = consumer_markdown(a)
                        if markdown is not None:
                            visuals.append("投影片轉錄（非口述）：\n\n" + markdown)
                        continue
                    content = copy.deepcopy(a["content"])
                    content["text_regions"] = [
                        r for r in content["text_regions"] if r["text"].strip()
                    ]
                    regions = {r["id"] for r in content["text_regions"]}
                    content["edges"] = [
                        e
                        for e in content["edges"]
                        if all(
                            e[k] is None or e[k] in regions
                            for k in ("from_region", "to_region")
                        )
                    ]
                    try:
                        if slide_status[g["id"]]["status"] == "automatic":
                            # Publish the exact automatically checked postimage, not a new rendering.
                            svg = (self.root / a["svg_path"]).read_text(encoding="utf-8")
                            if hashlib.sha256(svg.encode()).hexdigest() != a["svg_sha256"]:
                                raise ValueError("Reviewed SVG changed")
                        elif (a.get("display_renderer") == "source-glyphs.v1"
                                and a.get("display_content_sha256") == digest(a["content"])):
                            from backend.pipeline.slide_source_ink import source_ink_svg
                            import cv2
                            path = self.root / a["image"]
                            if file_hash(path) != a["image_sha256"]:
                                raise ValueError("Source image changed")
                            svg = source_ink_svg(cv2.imread(str(path)), content, a["image_sha256"])
                            if not svg or hashlib.sha256(svg.encode()).hexdigest() != a["svg_sha256"]:
                                raise ValueError("Cannot reproduce reviewed source-colour SVG")
                        else:
                            svg = render_svg(
                                content, a["width"], a["height"], a["image_sha256"],
                                allow_text_only=True, white_background=bool(a.get("display_renderer")),
                            )
                    except ValueError as exc:
                        raise ReviewError(
                            422,
                            "投影片文字包含無法輸出的內容，請檢查文字或先隱藏該圖片。",
                        ) from exc
                    image_url = f"{self.public_api_base}/{quote(item, safe='')}/assets/{asset_id}"
                    visuals.append(
                        f'<figure data-transcript-slide="v1" data-source-image-sha256="{a["image_sha256"]}">\n<img src="{image_url}" alt="投影片（非口述）" />\n<figcaption>投影片（非口述）</figcaption>\n<details><summary>投影片文字（機器重建，非口述）</summary>\n{svg}\n</details>\n</figure>'
                    )
                if visuals:
                    row["text"] = "\n\n".join(visuals) + "\n\n" + row["text"]
            from .sermon_publication import publication_fields
            config = read(self.permission_root / "config/config.json", {})
            user = next((u for u in config.get("users", []) if u.get("id") == actor), {})
            publication = publication_fields(actor, user.get("name"), datetime.now(timezone.utc))
            revision = c["revision"] + 1
            pub = {
                "metadata": {
                    **c.get("source_metadata", {}),
                    **c["editorial_metadata"],
                    "author": c.get("source_metadata", {}).get("author_name")
                    or c.get("source_metadata", {}).get("author")
                    or "王守仁",
                    "reviewed_by": actor,
                    **publication,
                    "last_updated": datetime.now(timezone.utc).isoformat(),
                    "status": "published",
                    "title": c["editorial_metadata"].get("title") or item,
                    "review_revision": revision,
                    "review_operation_id": request["operation_id"],
                    "review_context_path": f"transcript_review/{item}/revisions/{revision:08}.json",
                    "source_video_sha256": c["source_video_sha256"],
                    "visual_source_attestations": [],
                    "visual_admission_status": "candidate_requires_source_fidelity_review",
                },
                "script": script,
            }
            with (self.root / "config/.sermon-review.lock").open("a+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                metadata, meta = self.meta(item)
                meta.update(c["editorial_metadata"])
                meta["status"] = "published"
                meta.update(publication)
                return self.commit(
                    item,
                    actor,
                    request["operation_id"],
                    request,
                    rows,
                    c,
                    "publish",
                    extra={
                        self.root / "script_published" / f"{item}.json": pub,
                        self.root / "config/sermon.json": metadata,
                    },
                )

    def history(self, actor, item, *, before=10**12, limit=30, grouped=False):
        with self.lock(item):
            self.require(actor, item)
            self.load(item)
            committed = {}
            for path in (self.folder(item) / "operations").glob("*.json"):
                op = read(path)
                if (
                    op["state"] == "committed"
                    and op["result"].get("revision") is not None
                ):
                    committed[op["result"]["revision"]] = op["result"].get(
                        "revision_sha256"
                    )
            result = []
            page_size = min(max(limit, 1), 100)
            next_before = None
            paragraph_ids = set()
            for path in sorted(
                (self.folder(item) / "revisions").glob("*.json"), reverse=True
            ):
                revision = int(path.stem)
                if revision >= before or revision not in committed:
                    continue
                r = read(path)
                if committed[revision] and digest(r) != committed[revision]:
                    raise ReviewError(409, "歷史版本雜湊不一致，不顯示被改動的紀錄")
                entry = {k: r[k] for k in ("revision", "actor", "time", "kind", "operation_id")}
                if not grouped:
                    result.append(entry)
                    if len(result) >= page_size:
                        break
                    continue
                previous = result[-1]["revisions"][-1] if result else None
                if not same_edit_period(previous, entry):
                    if len(result) == page_size:
                        next_before = previous["revision"]
                        break
                    result.append({"revisions": [], "changed_paragraphs": 0})
                    paragraph_ids = set()
                paragraph_ids.update(
                    target["id"] for target in r.get("change_targets", [])
                    if target.get("kind") in ("text", "paragraph_timing") and target.get("id")
                )
                result[-1]["revisions"].append(entry)
                result[-1]["changed_paragraphs"] = len(paragraph_ids)
            return {"periods": result, "next_before": next_before} if grouped else result

    def published_snapshot(self, item):
        pub = read(self.root / "script_published" / f"{item}.json", {})
        _, meta = self.meta(item)
        if not self.active_publication(item, meta) or "review_revision" not in pub.get(
            "metadata", {}
        ):
            raise ReviewError(404, "尚未發佈圖文版本")
        path = (
            self.folder(item)
            / "revisions"
            / f"{int(pub['metadata']['review_revision']):08}.json"
        )
        expected = pub["metadata"].get("review_snapshot_sha256")
        if expected and file_hash(path) != expected:
            raise ReviewError(409, "已發佈版本的來源快照不一致")
        snapshot = read(path)
        if snapshot is None:
            raise ReviewError(409, "找不到已發佈版本的來源快照")
        return pub, snapshot

    def revision(self, actor, item, revision):
        allowed = {
            r["revision"]
            for r in self.history(actor, item, before=revision + 1, limit=1)
        }
        if revision not in allowed:
            raise ReviewError(404, "找不到已提交的歷史版本")
        return read(self.folder(item) / "revisions" / f"{revision:08}.json")

    def asset_path(self, item, asset_id, *, actor=None, public=False):
        if public:
            self.meta(item)
        with self.lock(item):
            if public:
                _, snapshot = self.published_snapshot(item)
                c = snapshot["context"]
            else:
                self.require(actor, item)
                _, c = self.load(item)
            asset = c["visual_assets"].get(asset_id)
            if asset is None:
                raise ReviewError(404, "找不到原圖")
            path = self.root / asset["image"]
            if file_hash(path) != asset["image_sha256"]:
                raise ReviewError(409, "原圖版本不一致")
            return path

    def svg_path(self, item, asset_id, *, actor=None, public=False):
        if public:
            self.meta(item)
        with self.lock(item):
            if public:
                _, snapshot = self.published_snapshot(item)
                c = snapshot["context"]
            else:
                self.require(actor, item)
                _, c = self.load(item)
            asset = c["visual_assets"].get(asset_id)
            if asset is None or not asset.get("svg_path"):
                raise ReviewError(404, "找不到白底 SVG")
            path = self.root / asset["svg_path"]
            if not path.exists():
                raise ReviewError(404, "找不到白底 SVG")
            if asset.get("svg_sha256") and file_hash(path) != asset["svg_sha256"]:
                raise ReviewError(409, "SVG 版本不一致")
            return path

    def candidate_path(self, item):
        self.folder(item)  # Validate before constructing any path.
        return self.root / "transcript_candidates" / f"{item}.json"

    def register_candidate(self, item, source, *, expected_script_sha256):
        source = Path(source).resolve()
        record = read(source / "full_transcript.json")
        from backend.pipeline.contextual_transcript_timing import require_verified_timing
        try:
            require_verified_timing(source,record,allow_editor_draft=True)
        except (ValueError,OSError,KeyError) as error:
            raise ReviewError(409,'段落時間尚未通過原聲邊界檢查，不能採用候選稿') from error
        layout = read(source / "reading-layout/layout.json")
        if (
            not record
            or not layout
            or layout["source_record_sha256"] != digest_compatible(record)
        ):
            raise ReviewError(409, "候選檔案不完整或版本不符")
        with self.lock(item):
            self.meta(item)
            if self.enabled(item):
                raise ReviewError(409, "已採用的稿件不能重新登記")
            if (
                file_hash(self.root / "script_review" / f"{item}.json")
                != expected_script_sha256
            ):
                raise ReviewError(412, "原稿已更新")
            value = {
                "source": str(source),
                "source_record_sha256": digest(record),
                "source_input_file_sha256": file_hash(source / "full_transcript.json"),
                "source_record_path": f"transcript_review/{item}/source-record.json",
                "layout_sha256": file_hash(source / "reading-layout/layout.json"),
                "expected_script_sha256": expected_script_sha256,
                "source_video_sha256": record["source_sha256"],
            }
            if (source / 'speaker-candidate.json').is_file():
                value['speaker_candidate_sha256'] = file_hash(source / 'speaker-candidate.json')
            path = self.candidate_path(item)
            if path.exists() and read(path) != value:
                previous = read(path)
                # Only enrich an unadopted, otherwise identical candidate with source-bound speaker attribution.
                before = {k: v for k, v in previous.items() if k != 'speaker_candidate_sha256'}
                after = {k: v for k, v in value.items() if k != 'speaker_candidate_sha256'}
                if before != after or previous.get('speaker_candidate_sha256') or not value.get('speaker_candidate_sha256'):
                    raise ReviewError(409, "已有不同候選，請先解決版本差異")
                atomic(self.folder(item) / 'candidate-history' / (digest(previous) + '.json'), previous)
            atomic(path, value)

    def candidate(self, actor, item):
        with self.lock(item):
            meta, perms = self.require(actor, item)
            candidate = read(self.candidate_path(item))
            if not candidate or self.enabled(item):
                raise ReviewError(404, "沒有待採用候選")
            return {
                "header": meta,
                "actor": actor,
                "epoch": meta.get("assignment_epoch"),
                "version": digest({"candidate": candidate, "header": meta}),
                "can_claim": not meta.get("assigned_to")
                and bool(perms.intersection({"assign_item", "assign_any_item"})),
                "can_adopt": meta.get("assigned_to") == actor
                and bool(perms.intersection({"write_owned_item", "write_any_item"})),
                "can_takeover": "assign_any_item" in perms,
                "source_video_sha256": candidate["source_video_sha256"],
            }

    def candidate_command(self, actor, item, request):
        # Candidate commands also use the workflow journal. Adoption never accepts
        # a client-supplied filesystem path or replaces an existing reviewed draft.
        if request.get("action") == "adopt":
            candidate = read(self.candidate_path(item))
            if not candidate:
                raise ReviewError(404, "沒有候選")
            with self.lock(item):
                self.require(actor, item)
                prior = self.receipt(item, request.get("operation_id"), actor, request)
                if prior:
                    return prior
            return self.import_candidate(
                item,
                Path(candidate["source"]),
                expected_script_sha256=candidate["expected_script_sha256"],
                actor=actor,
                request=request,
            )
        with self.lock(item):
            meta, perms = self.require(actor, item)
            prior = self.receipt(item, request.get("operation_id"), actor, request)
            if prior:
                return prior
            candidate = read(self.candidate_path(item))
            if not candidate or self.enabled(item):
                raise ReviewError(409, "候選狀態已改變")
            with (self.root / "config/.sermon-review.lock").open("a+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                metadata, meta = self.meta(item)
                if request.get("version") != digest(
                    {"candidate": candidate, "header": meta}
                ):
                    raise ReviewError(412, "認領狀態已更新")
                action = request.get("action")
                if action == "claim":
                    if (
                        meta.get("assigned_to")
                        or not perms.intersection({"assign_item", "assign_any_item"})
                        or meta.get("status") == "in development"
                    ):
                        raise ReviewError(409, "不能認領")
                    meta["assigned_to"] = actor
                elif action == "takeover":
                    if "assign_any_item" not in perms:
                        raise ReviewError(403, "沒有轉交權限")
                    meta["assigned_to"] = actor
                elif action == "unclaim":
                    self.require(actor, item, write=True, epoch=request.get("epoch"))
                    meta["assigned_to"] = None
                else:
                    raise ReviewError(400, "無效候選操作")
                meta["assignment_epoch"] = uuid.uuid4().hex
                config = read(self.permission_root / "config/config.json", {})
                meta["assigned_to_name"] = next(
                    (
                        u.get("name", actor)
                        for u in config.get("users", [])
                        if u["id"] == meta.get("assigned_to")
                    ),
                    None,
                )
                meta["status"] = "assigned" if meta["assigned_to"] else "ready"
                target = self.root / "config/sermon.json"
                result = {"version": digest({"candidate": candidate, "header": meta})}
                op = {
                    "state": "prepared",
                    "actor": actor,
                    "request_sha256": digest(request),
                    "result": result,
                    "files": [self.journal_entry(target, metadata, item)],
                }
                return self.execute(item, request["operation_id"], op)

    def import_candidate(
        self, item, source: Path, *, expected_script_sha256, actor=None, request=None
    ):
        """Explicit operator import, never a background overwrite. Source folder is local/trusted."""
        import shutil
        from backend.pipeline.slide_change_pilot import read_json

        record = read_json(source / "full_transcript.json")
        from backend.pipeline.contextual_transcript_timing import require_verified_timing
        try:
            require_verified_timing(source,record,allow_editor_draft=True)
        except (ValueError,OSError,KeyError) as error:
            raise ReviewError(409,'段落時間尚未通過原聲邊界檢查，不能採用候選稿') from error
        layout = read_json(source / "reading-layout/layout.json")
        if layout["source_record_sha256"] != digest_compatible(record):
            raise ReviewError(409, "排版與來源版本不同")
        with self.lock(item):
            if actor:
                self.require(actor, item)
                prior = self.receipt(item, request.get("operation_id"), actor, request)
                if prior:
                    return prior
                meta, _ = self.require(
                    actor, item, write=True, epoch=request.get("epoch")
                )
                candidate = read(self.candidate_path(item))
                if request.get("version") != digest(
                    {"candidate": candidate, "header": meta}
                ):
                    raise ReviewError(412, "候選或認領狀態已改變")
                if (
                    digest(record) != candidate["source_record_sha256"]
                    or file_hash(source / "full_transcript.json")
                    != candidate.get("source_input_file_sha256", candidate["source_record_sha256"])
                    or file_hash(source / "reading-layout/layout.json")
                    != candidate["layout_sha256"]
                ):
                    raise ReviewError(409, "候選已變更，拒絕採用")
                if candidate.get('speaker_candidate_sha256') != file_hash(source / 'speaker-candidate.json'):
                    raise ReviewError(409, '講員候選已變更，拒絕採用')
            if self.enabled(item):
                raise ReviewError(409, "候選已採用，不覆寫人工審核稿")
            _, meta = self.meta(item)
            path = self.root / "script_review" / f"{item}.json"
            if file_hash(path) != expected_script_sha256:
                raise ReviewError(412, "原稿已更新")
            if (meta.get("assigned_to") and not actor) or meta.get(
                "status"
            ) == "published":
                raise ReviewError(409, "已認領或已發佈，不取代人工稿")
            baseline = read(path, [])
            patched = read(self.root / "script_patched" / f"{item}.json", baseline)
            if baseline != patched:
                raise ReviewError(409, "已有人工修改，拒絕整份取代")
            folder = self.folder(item)
            atomic(
                folder / "legacy-baseline.json",
                {
                    "script": baseline,
                    "patched": patched,
                    "timeline": read(self.root / "script" / f"{item}.json"),
                },
            )
            from backend.pipeline.transcript_editorial_soft_deletions import editor_paragraphs
            try:
                editorial_paragraphs, hidden_insertions = editor_paragraphs(record, source)
            except ValueError as error:
                raise ReviewError(409, "自動軟刪除與原文不符，拒絕採用") from error
            mapping = {p["id"]: str(i + 1) for i, p in enumerate(editorial_paragraphs)}
            rows = [
                {
                    "index": mapping[p["id"]],
                    "end_index": mapping[p["id"]],
                    "type": "content",
                    "text": p["text"],
                }
                for p in record["paragraphs"]
            ]
            from backend.pipeline.media_batch.speakers import label_rows
            try:
                rows, speaker_attribution = label_rows(
                    source, record, rows, mapping, hidden_insertions=hidden_insertions
                )
            except (ValueError, KeyError) as error:
                raise ReviewError(409, '講員候選與來源不符') from error
            by_index = {r["index"]: r for r in rows}
            rows = [
                by_index[mapping[p["id"]]]
                if mapping[p["id"]] in by_index and speaker_attribution
                else dict(
                    index=mapping[p["id"]], end_index=mapping[p["id"]],
                    type="content", text=p["text"],
                )
                for p in editorial_paragraphs
            ]
            bindings = {
                mapping[p["id"]]: {
                    "source_paragraph_id": p["id"],
                    "start_ms": p["start_ms"],
                    "end_ms": p["end_ms"],
                }
                for p in editorial_paragraphs
            }
            for p in editorial_paragraphs:
                if p.get('excluded_source_context'):
                    bindings[mapping[p['id']]]['excluded_source_context'] = p['excluded_source_context']
            if any(
                p["start_ms"] is None or p["end_ms"] is None
                for p in record["paragraphs"]
            ):
                raise ReviewError(400, "存在時間未定段落")

            def ts(ms):
                ms = int(ms)
                return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

            timeline = {
                "entries": [
                    {
                        "index": mapping[p["id"]],
                        "start": ts(p["start_ms"]),
                        "end": ts(p["end_ms"]),
                        "text": p["text"],
                    }
                    for p in editorial_paragraphs
                ]
            }
            assets = {}
            for a in record["visual_assets"]:
                image = Path(a["original_image"])
                if file_hash(image) != a["image_sha256"]:
                    raise ReviewError(409, "原圖雜湊不同")
                relative = f"transcript_review/{item}/assets/{a['asset_id']}.png"
                dest = self.root / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(image, dest)
                assets[a["asset_id"]] = {
                    "image": relative,
                    "image_sha256": a["image_sha256"],
                    "visible_text": a["visible_text"],
                    "content": a["content"],
                    "width": a["image_width"],
                    "height": a["image_height"],
                    "svg_review_status": "unreviewed_model_candidate",
                }
            occurrences = {
                s["id"]: {**s, "asset_id": "a" + s["slide_sha256"]}
                for s in record["slides"]
            }
            groups = []
            for g in layout["groups"]:
                for i, rep in enumerate(g["representatives"]):
                    groups.append(
                        {
                            "id": g["id"] + ("-" + str(i) if i else ""),
                            "member_ids": g["member_ids"],
                            "slide_id": rep["slide_id"],
                            "before_paragraph_id": mapping.get(
                                rep["before_paragraph_id"]
                            ),
                            "hidden": rep["before_paragraph_id"] is None,
                            "reason": g["reason"],
                            "needs_review": rep["needs_review"],
                        }
                    )
            timing_quality = copy.deepcopy(record.get("timing_quality"))
            if timing_quality and timing_quality.get('source_holds'):
                timing_quality['source_holds']={mapping[pid]:hold for pid,hold in timing_quality['source_holds'].items() if pid in mapping}
                timing_quality['paragraph_states']={mapping[p['id']]:{'status':'withheld' if p['id'] in record['timing_quality']['source_holds'] else 'qualified'} for p in editorial_paragraphs}
            if timing_quality and any(p.get("excluded_only") for p in editorial_paragraphs):
                timing_quality = {
                    **timing_quality, "status": "withheld",
                    "paragraph_states": {
                        mapping[p["id"]]: {
                            "status": "withheld" if p.get("excluded_only") or mapping[p['id']] in (timing_quality.get('source_holds') or {}) else "qualified"
                        }
                        for p in editorial_paragraphs
                    },
                }
            c = {
                "schema_version": "transcript-review-context.v1",
                "revision": 0,
                "script_sha256": digest(rows),
                "source_video_sha256": record["source_sha256"],
                "source_record_sha256": digest(record),
                "media_mime_type": record.get("media_mime_type", "video/mp4"),
                "source_input_file_sha256": file_hash(source / "full_transcript.json"),
                "source_record_path": f"transcript_review/{item}/source-record.json",
                "paragraph_bindings": bindings,
                "timing_quality": timing_quality,
                "editorial_exclusions": record.get('editorial_exclusions', []),
                "source_notices": [{**n,"paragraph_ids":[mapping[x] for x in n.get('paragraph_ids',[]) if x in mapping]} for n in record.get('source_notices',[])],
                "speaker_attribution": speaker_attribution,
                "editorial_metadata": {
                    **{k: meta.get(k) or "" for k in ("title", "summary", "keypoints")},
                    "core_bible_verse": meta.get("core_bible_verse") or [],
                },
                "source_metadata": {
                    k: meta.get(k)
                    for k in (
                        "item",
                        "author",
                        "author_name",
                        "type",
                        "deliver_date",
                        "theme",
                        "source",
                        "series_id",
                    )
                },
                "visual_assets": assets,
                "occurrences": occurrences,
                "groups": groups,
                "reviews": {},
                "visibility": record["visibility"],
            }
            media = source / "source.mp4"
            dest = folder / "source.mp4"
            if not media.exists():
                raise ReviewError(400, "缺少原片，請先保存來源影片")
            if file_hash(media) != record["source_sha256"]:
                raise ReviewError(409, "影片與候選來源雜湊不同")
            if (
                not dest.exists()
                or dest.is_symlink()
                or file_hash(dest) != record["source_sha256"]
            ):
                # Keep a durable media entry; deleting a processing directory must
                # not break a claimed review. Hard-link on one volume, copy otherwise.
                temporary = folder / (".media-" + uuid.uuid4().hex)
                try:
                    try:
                        os.link(media.resolve(), temporary)
                    except OSError:
                        shutil.copyfile(media, temporary)
                    if file_hash(temporary) != record["source_sha256"]:
                        raise ReviewError(409, "保存的影片版本不符")
                    with temporary.open("rb") as stream:
                        os.fsync(stream.fileno())
                    os.replace(temporary, dest)
                finally:
                    temporary.unlink(missing_ok=True)
            # Browser playback may need a codec derivative (e.g. ADPCM WAV).
            # Keep source.mp4 and its original SHA as the source of record.
            playback = read(source / "media-receipt.json")
            if (c["media_mime_type"].startswith("audio/")
                and c["media_mime_type"] != "audio/mpeg"
                and (playback is None or playback.get("mime") != "audio/mpeg")):
                raise ReviewError(409, "音訊須先產生並核驗 MP3 播放副本")
            if playback is not None:
                mime = playback.get("mime")
                playback_path = Path(playback.get("path", ""))
                checks = playback.get("anchors", [])
                if (playback.get("source_sha256") != record["source_sha256"]
                    or mime not in ("audio/mpeg", "video/mp4")
                    or not playback_path.is_file()
                    or file_hash(playback_path) != playback.get("sha256")
                    or abs(playback.get("duration", 0) * 1000 - record["duration_ms"]) > 300
                    or len(checks) != 3
                    or not any(not x.get("silent") for x in checks)
                    or any(not x.get("silent") and (abs(x.get("lag_ms", 9999)) > 50 or x.get("correlation", 0) < .65) for x in checks)):
                    raise ReviewError(409, "播放副本尚未通過原聲時間軸核驗")
                name = "playback.mp3" if mime == "audio/mpeg" else "playback.mp4"
                playback_dest = folder / name
                if not playback_dest.exists():
                    temporary = folder / (".playback-" + uuid.uuid4().hex)
                    try:
                        try: os.link(playback_path, temporary)
                        except OSError: shutil.copyfile(playback_path, temporary)
                        if file_hash(temporary) != playback["sha256"]:
                            raise ReviewError(409, "播放副本保存不符")
                        with temporary.open("rb") as stream: os.fsync(stream.fileno())
                        os.replace(temporary, playback_dest)
                    finally: temporary.unlink(missing_ok=True)
                if playback_dest.is_symlink() or file_hash(playback_dest) != playback["sha256"]:
                    raise ReviewError(409, "既有播放副本已變更")
                c["source_media_mime_type"] = c["media_mime_type"]
                c["media_mime_type"] = mime
                c["playback_media"] = {"file": name, "sha256": playback["sha256"],
                    "source_sha256": record["source_sha256"], "receipt_sha256": file_hash(source / "media-receipt.json")}
            return self.commit(
                item,
                actor or "operator-import",
                request["operation_id"] if request else uuid.uuid4().hex,
                request
                or {
                    "source": c["source_record_sha256"],
                    "expected": expected_script_sha256,
                },
                rows,
                c,
                "adopt",
                extra={
                    folder / "source-record.json": record,
                    folder / "source-layout.json": layout,
                    self.root / "script" / f"{item}.json": timeline,
                    self.root / "script_patched" / f"{item}.json": rows,
                },
            )


def digest_compatible(value):
    # Match the existing pipeline's canonical object hash, not file serialization.
    from backend.pipeline.slide_change_pilot import object_sha

    return object_sha(value)
