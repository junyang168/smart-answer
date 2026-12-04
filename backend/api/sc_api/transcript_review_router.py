"""Authenticated review routes shared by the application and isolated local trials."""

import json
import hashlib
import hmac
import os
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from backend.pipeline.source_projection import live_script
from .transcript_review import ReviewStore, ReviewError
from .roles import current_beta_access


def authenticated_actor(request: Request, body: bytes = b""):
    secret = os.getenv("TRANSCRIPT_REVIEW_ACTION_SECRET")
    if not secret:
        raise HTTPException(503, "圖文審核身份驗證尚未設定")
    actor = request.headers.get("x-review-actor", "")
    timestamp = request.headers.get("x-review-time", "")
    try:
        valid = abs(time.time() - int(timestamp)) < 90
    except ValueError:
        valid = False
    path = request.scope.get("raw_path", request.url.path.encode()).decode("ascii")
    query = request.scope.get("query_string", b"").decode("ascii")
    if query:
        path += "?" + query
    message = "\n".join(
        (request.method, path, actor, timestamp, hashlib.sha256(body).hexdigest())
    )
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    if (
        not actor
        or not valid
        or not hmac.compare_digest(
            expected, request.headers.get("x-review-signature", "")
        )
    ):
        raise HTTPException(401, "請登入後再操作")
    return actor


def create_review_router(root: Path, *, beta_owner: str | None = None, role_root: Path | None = None, api_base="/api/sc_api", production_root: Path | None = None):
    class PrivateReviewRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()

            async def private_response(request):
                response = await handler(request)
                response.headers["Cache-Control"] = "private, no-store"
                return response

            return private_response

    async def beta_access(request: Request):
        actor = authenticated_actor(request, await request.body())
        allowed = actor == beta_owner
        if role_root is not None:
            try:
                allowed = current_beta_access(role_root, actor) or allowed
            except (OSError, ValueError, KeyError, TypeError):
                raise HTTPException(503, "無法讀取 beta 角色設定")
        if not allowed:
            raise HTTPException(403, "需要 beta tester 角色")
        if os.getenv("TRANSCRIPT_EDITOR_CUTOVER") == "1" and request.method not in ("GET", "HEAD"):
            raise HTTPException(409, "逐字稿編輯入口已移至正式 Editor，請保留本機修改並重新開啟該講道。")

    router = APIRouter(
        dependencies=[Depends(beta_access)] if (beta_owner or role_root is not None) else [],
        route_class=PrivateReviewRoute if (beta_owner or role_root is not None) else APIRoute,
    )
    store = ReviewStore(root, public_api_base=api_base + "/review_public", permission_root=role_root)

    default_store = store

    def store_for(item):
        from .transcript_review import read, file_hash
        marker = read(default_store.folder(item) / "production-link.json")
        if marker is None:
            return default_store
        if (production_root is None or marker.get("schema_version") != "transcript-production-link.v1"
                or marker.get("item") != item
                or marker.get("production_root") != str(Path(production_root).resolve())):
            raise ReviewError(503, "正式稿件移交設定不一致，請聯絡管理員")
        target = ReviewStore(Path(production_root), permission_root=role_root,
            public_api_base="/api/sc_api/review_public")
        receipt = target.folder(item) / "beta-promotion.json"
        value = read(receipt, {})
        if (file_hash(receipt) != marker.get("receipt_sha256")
                or value.get("item") != item or not target.enabled(item)):
            raise ReviewError(503, "正式稿件移交尚未完成")
        return target

    async def payload_from(request):
        try:
            return envelope(await request.json())
        except ValueError as exc:
            raise HTTPException(400, "無效 JSON 修改封包") from exc

    def envelope(payload):
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("version"), str)
            or not isinstance(payload.get("operation_id"), str)
        ):
            raise HTTPException(400, "無效修改封包")
        if "operations" in payload and (
            not isinstance(payload["operations"], list)
            or any(
                not isinstance(op, dict)
                or not isinstance(op.get("id", ""), str)
                or not isinstance(op.get("kind"), str)
                for op in payload["operations"]
            )
        ):
            raise HTTPException(400, "無效修改內容")
        return payload

    def call(fn):
        try:
            return fn()
        except ReviewError as error:
            raise HTTPException(error.status, error.message) from error

    @router.get("/review_items")
    async def review_items(request: Request):
        actor = authenticated_actor(request, await request.body())
        rows = json.loads((store.root / "config/sermon.json").read_text())
        items = []
        for row in rows:
            selected = call(lambda: store_for(row["item"]))
            if selected.enabled(row["item"]):
                selected.require(actor, row["item"])
                _, current = selected.meta(row["item"])
                items.append({key: current.get(key) for key in ("item", "title", "assigned_to_name", "status")})
        return items

    @router.get("/review_mode/{item}")
    def mode(item: str):
        store = call(lambda: store_for(item))
        # Public capability probe only; no identity, source paths or draft text.
        def result():
            store.meta(item)
            if (
                not store.folder(item).exists()
                and not store.candidate_path(item).exists()
            ):
                return {"mode": "legacy"}
            with store.lock(item):
                return {
                    "mode": "review"
                    if store.enabled(item)
                    else "candidate"
                    if store.candidate_path(item).exists()
                    else "legacy"
                }

        return call(result)

    @router.get("/review_candidate/{item}")
    def candidate(item: str, request: Request):
        store = call(lambda: store_for(item))
        return call(lambda: store.candidate(authenticated_actor(request), item))

    @router.post("/review_candidate/{item}")
    async def candidate_command(item: str, request: Request):
        store = call(lambda: store_for(item))
        raw = await request.body()
        actor = authenticated_actor(request, raw)
        payload = await payload_from(request)
        if request.headers.get("if-match", "").strip('"') != payload.get("version"):
            raise HTTPException(412, "缺少正確版本條件")
        return call(lambda: store.candidate_command(actor, item, payload))

    @router.get("/review_document/{item}")
    def document(item: str, request: Request):
        store = call(lambda: store_for(item))
        actor = authenticated_actor(request)
        doc = call(lambda: store.document(actor, item))
        access = {
            k: v
            for k, v in doc.items()
            if k not in ("script", "context", "version", "paragraph_shas", "group_shas", "slide_review_status")
        }
        return JSONResponse(
            {k: doc[k] for k in ("script", "context", "version", "paragraph_shas", "group_shas", "slide_review_status")},
            headers={
                "ETag": '"' + doc["version"] + '"',
                "X-Review-Access": json.dumps(access, ensure_ascii=True),
                "Cache-Control": "no-store",
            },
        )

    @router.patch("/review_document/{item}")
    async def update(item: str, request: Request):
        store = call(lambda: store_for(item))
        raw = await request.body()
        actor = authenticated_actor(request, raw)
        payload = await payload_from(request)
        if request.headers.get("if-match", "").strip('"') != payload.get("version"):
            raise HTTPException(412, "缺少正確版本條件")
        return call(lambda: store.mutate(actor, item, payload))

    @router.post("/review_document/{item}/recover_pending")
    async def recover_pending(item: str, request: Request):
        store = call(lambda: store_for(item))
        from .transcript_recovery import prepare_recovery
        raw = await request.body()
        actor = authenticated_actor(request, raw)
        payload = await payload_from(request)
        if request.headers.get("if-match", "").strip('"') != payload.get("version"):
            raise HTTPException(412, "缺少正確版本條件")
        return call(lambda: prepare_recovery(store, actor, item, payload))

    @router.post("/review_document/{item}/heading_suggestions")
    async def heading_suggestions(item: str, request: Request):
        store = call(lambda: store_for(item))
        from starlette.concurrency import run_in_threadpool
        from backend.pipeline.subtitle_generation import generate_subtitles, SubtitleGenerationError
        from backend.pipeline.source_projection import spoken_source_rows
        raw = await request.body()
        actor = authenticated_actor(request, raw)
        payload = await payload_from(request)
        if request.headers.get("if-match", "").strip('"') != payload.get("version"):
            raise HTTPException(412, "缺少正確版本條件")
        def capture():
            with store.lock(item):
                store.require(actor, item, write=True, epoch=payload.get("epoch"))
                rows, context = store.load(item)
                store.version(rows, context, payload["version"])
                return spoken_source_rows(live_script(rows))
        rows = call(capture)
        try:
            suggestions = await run_in_threadpool(generate_subtitles, rows, subject=item,
                consumer="sermon_editor", trigger="panel")
        except SubtitleGenerationError as exc:
            raise HTTPException(502, f"AI 產生小標題失敗：{exc}") from exc
        except Exception as exc:
            raise HTTPException(502, f"AI 產生小標題失敗：{type(exc).__name__}") from exc
        # Recheck claim/version after the model returns; never offer stale suggestions.
        call(capture)
        return {"version": payload["version"], "insertions": suggestions}

    @router.post("/review_document/{item}/{action}")
    async def command(item: str, action: str, request: Request):
        store = call(lambda: store_for(item))
        raw = await request.body()
        actor = authenticated_actor(request, raw)
        payload = await payload_from(request)
        if request.headers.get("if-match", "").strip('"') != payload.get("version"):
            raise HTTPException(412, "缺少正確版本條件")
        if action == "claim":
            return call(lambda: store.claim(actor, item, payload))
        if action == "publish":
            return call(lambda: store.publish(actor, item, payload))
        raise HTTPException(404, "不支援的操作")

    @router.get("/review_document/{item}/legacy")
    def legacy_document(item: str, request: Request, changes: bool = False):
        selected = call(lambda: store_for(item))
        def result():
            from .legacy_editor_snapshot import legacy_editor_document
            selected.require(authenticated_actor(request), item)
            try:
                return legacy_editor_document(selected.root, item, changes=changes)
            except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
                raise ReviewError(409, "舊稿備份無法讀取或校驗失敗；不會顯示新版稿件") from exc
        return call(result)

    @router.get("/review_document/{item}/baseline")
    def baseline(item: str, request: Request):
        store = call(lambda: store_for(item))
        def result():
            from .transcript_review import read

            with store.lock(item):
                store.require(authenticated_actor(request), item)
                store.load(item)
                return read(store.root / "script_patched" / f"{item}.json", [])

        return call(result)

    @router.get("/review_document/{item}/history")
    def history(item: str, request: Request, before: int = 10**12, grouped: bool = False):
        store = call(lambda: store_for(item))
        return call(
            lambda: store.history(authenticated_actor(request), item, before=before, grouped=grouped)
        )

    @router.get("/review_document/{item}/legacy_history")
    def legacy_history(item: str, request: Request):
        selected = call(lambda: store_for(item))
        def result():
            from .legacy_editor_snapshot import legacy_history
            selected.require(authenticated_actor(request), item)
            folder = selected.folder(item)
            promoted = (folder / "beta-promotion.json").is_file()
            if not promoted and not (folder / "legacy-baseline.json").is_file():
                return None
            try:
                return legacy_history(selected.root, item, include_snapshot=False)
            except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
                raise ReviewError(409, "無法驗證舊版編輯歷史") from exc
        return call(result)

    @router.get("/review_document/{item}/revisions/{revision}")
    def revision(item: str, revision: int, request: Request):
        store = call(lambda: store_for(item))
        return call(
            lambda: store.revision(authenticated_actor(request), item, revision)
        )

    @router.get("/review_document/{item}/operations/{operation_id}")
    def operation(item: str, operation_id: str, request: Request):
        store = call(lambda: store_for(item))
        actor = authenticated_actor(request)

        def result():
            with store.lock(item):
                store.require(actor, item)
                return store.receipt(item, operation_id, actor)

        return call(result)

    @router.get("/review_document/{item}/scripture_references")
    def scripture_references(item: str, request: Request):
        from backend.pipeline.scripture_slide_references import listing
        store = call(lambda: store_for(item))
        return call(lambda: listing(store, item, authenticated_actor(request), asset_url_prefix=f'{api_base}/review_document'))

    @router.get("/review_document/{item}/scripture_references/{event_id}/image")
    def scripture_reference_image(item: str, event_id: str, request: Request):
        from backend.pipeline.scripture_slide_references import image_path
        store = call(lambda: store_for(item))
        path = call(lambda: image_path(store, item, event_id, authenticated_actor(request)))
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store"})

    @router.get("/review_document/{item}/assets/{asset_id}")
    def asset(item: str, asset_id: str, request: Request):
        store = call(lambda: store_for(item))
        path = call(
            lambda: store.asset_path(item, asset_id, actor=authenticated_actor(request))
        )
        return FileResponse(
            path, media_type="image/png", headers={"Cache-Control": "private, no-store"}
        )

    @router.get("/review_document/{item}/assets/{asset_id}/svg")
    def asset_svg(item: str, asset_id: str, request: Request):
        store = call(lambda: store_for(item))
        path = call(
            lambda: store.svg_path(item, asset_id, actor=authenticated_actor(request))
        )
        return FileResponse(
            path, media_type="image/svg+xml", headers={"Cache-Control": "private, no-store"}
        )

    @router.get("/review_document/{item}/media")
    def media(item: str, request: Request):
        store = call(lambda: store_for(item))
        actor = authenticated_actor(request)

        def path():
            with store.lock(item):
                store.require(actor, item)
                _, context = store.load(item)
                playback = context.get("playback_media")
                name = "source.mp4"
                if playback:
                    name = playback.get("file")
                    if (name not in ("playback.mp3", "playback.mp4")
                        or playback.get("source_sha256") != context["source_video_sha256"]):
                        raise ReviewError(409, "播放副本與原始來源不符")
                path = store.folder(item) / name
                if not path.exists():
                    raise ReviewError(404, "此講道沒有本機影片")
                mime = context.get("media_mime_type", "video/mp4")
                if mime not in {"audio/mpeg", "audio/mp4", "audio/wav", "audio/x-wav", "video/mp4"}:
                    raise ReviewError(400, "不支援此媒體格式")
                return path, mime

        source, mime = call(path)
        return FileResponse(
            source,
            media_type=mime,
            headers={"Cache-Control": "private, no-store"},
        )

    @router.get("/review_public/{item}/assets/{asset_id}")
    def public_asset(item: str, asset_id: str):
        store = call(lambda: store_for(item))
        return FileResponse(
            call(lambda: store.asset_path(item, asset_id, public=True)),
            media_type="image/png",
        )

    @router.get("/review_public/{item}")
    def public_document(item: str):
        store = call(lambda: store_for(item))
        def result():
            store.meta(item)
            with store.lock(item):
                pub, snapshot = store.published_snapshot(item)
                # A stable public snapshot; no uncommitted draft or internal actor log.
                c = snapshot["context"]
                return {
                    "metadata": pub["metadata"],
                    "script": live_script(snapshot["script"]),
                    "groups": c["groups"],
                    "visual_assets": {
                        k: {x: a[x] for x in ("visible_text", "image_sha256")}
                        for k, a in c["visual_assets"].items()
                    },
                    "occurrences": c["occurrences"],
                    "paragraph_bindings": c["paragraph_bindings"],
                }

        return call(result)

    @router.get("/slide_sources/{item}")
    def slide_sources(item: str, request: Request):
        store = call(lambda: store_for(item))
        def result():
            actor = authenticated_actor(request)
            with store.lock(item):
                store.require(actor, item)
                from backend.pipeline.slide_material_source import build_slide_material_package
                prefix = "/api" + request.url.path.rsplit("/slide_sources/", 1)[0] + "/review_document"
                return build_slide_material_package(store.root, item, asset_url_prefix=prefix)
        return JSONResponse(call(result), headers={"Cache-Control": "private, no-store"})

    @router.get("/argument_source/{item}")
    def argument_source(item: str, request: Request, include_unconfirmed: bool = False):
        store = call(lambda: store_for(item))

        def result():
            actor = authenticated_actor(request)
            with store.lock(item):
                store.require(actor, item)
                from backend.pipeline.argument_source import build_argument_source_package

                return build_argument_source_package(
                    store.root,
                    item,
                    require_confirmed_visuals=not include_unconfirmed,
                )

        return call(result)

    return router
