"""教授的原声，按经文重排——读者侧的读取接口。

这一层不产出任何新的文字，只回答「教授在哪几个地方讲过这段经文」，每一处给一
个能寻址的位置。地址是 `经文 × 讲道 × 起止时间`；文章那边将来引用同一个地址就
能「听教授自己讲这一段」，不必重新设计。

现读现算。一次遍历几千条记录不到一秒，而缓存会在观点层改动之后继续端出旧的分
组——那正是这一页最不该说错的东西。
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from backend.api.config import DATA_BASE_PATH
from backend.api.canonical_repository.postgres_store import PostgresKnowledgeStore
from backend.pipeline import original_audio_index

router = APIRouter(prefix="/public/original-audio", tags=["original-audio"])
_DIAGRAM_FILENAME_RE = re.compile(r"^[0-9a-f]{64}\.png$")


@router.get("/diagrams/{filename}")
def slide_diagram(filename: str) -> FileResponse:
    """Serve content-addressed PNG structural diagrams for listening slides."""
    if not _DIAGRAM_FILENAME_RE.fullmatch(filename):
        raise HTTPException(status_code=404, detail="Diagram not found.")
    path = Path(DATA_BASE_PATH) / "slide_diagrams" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Diagram not found.")
    return FileResponse(
        path,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/passages")
def passages() -> dict[str, Any]:
    """有原声的段落，各有多少可听——文库落地页上那一排。"""

    store = PostgresKnowledgeStore()
    return {"passages": original_audio_index.passage_summaries(store, Path(DATA_BASE_PATH))}


@router.get("/{passage}")
def index(passage: str, source: str | None = None, units: bool = False, legacy: bool = False) -> dict[str, Any]:
    """一段经文底下，教授讲过的每一段。

    只认 `passages()` 列出的段落。任由 URL 指定经文范围的话，`mat-16-14-15` 这
    种没人对过逐字稿的切法也会出一个页面——而「每个入口都对过逐字稿」是这一页
    的验收条件，不是可选项。
    """

    from backend.pipeline import chapter_listening_cuts, chapter_topics, notes_chapter

    data_root = Path(DATA_BASE_PATH)
    from backend.pipeline.chapter_material import CHAPTERS

    has_unit_plan = passage in CHAPTERS and (data_root / 'chapter_exposition' / passage / 'listening-units.json').is_file()
    unit_source = source in (None, '紐約靈命進深會')

    def unit_index():
        from backend.pipeline.chapter_listening_units import build

        plan, held = chapter_listening_cuts.available_plan(data_root, passage)
        result = build(data_root, passage, plan=plan) if held else build(data_root, passage)
        return result, held

    entries = []
    if source != notes_chapter.NOTES_SOURCE and not legacy:
        from backend.pipeline.chapter_preview_publish import catalog, chapter_entries, chapter_playback
        entries = chapter_entries(passage, catalog(data_root), source=source)
        if entries and (units or not has_unit_plan or not unit_source):
            previous = None
            if has_unit_plan and unit_source:
                selected, held = unit_index()
                previous = chapter_listening_cuts.protect(selected, data_root, held_sources=held)
            return chapter_playback(data_root, passage, entries, previous)

    if units:
        if not unit_source or not has_unit_plan:
            raise HTTPException(status_code=404, detail='這一章尚無單元預覽。')
        try:
            found, held = unit_index()
            return chapter_listening_cuts.protect(found, data_root, held_sources=held)
        except (ValueError, FileNotFoundError) as error:
            raise HTTPException(status_code=409, detail='單元材料已變更，須重新核對。') from error

    if source == notes_chapter.NOTES_SOURCE:
        # 教授釋經筆記：AI 朗读母本，另一份章的清单（`notes_chapters.json`）。
        found = original_audio_index.build_notes_index(Path(DATA_BASE_PATH), passage)
        if found is None:
            raise HTTPException(status_code=404, detail="這段經文還沒有筆記的朗讀頁面。")
        return chapter_topics.attach(found, Path(DATA_BASE_PATH), notes=True)
    if passage not in {slug for slug, _ in original_audio_index.passages()}:
        raise HTTPException(status_code=404, detail="這段經文還沒有原聲頁面。")
    store = PostgresKnowledgeStore()
    found = chapter_topics.attach(original_audio_index.build_index(store, data_root, passage), data_root)
    held = []
    if not legacy and unit_source and has_unit_plan:
        from backend.pipeline.chapter_listening_catalog import compose
        try:
            selected, held = unit_index()
            found = compose(found, selected)
        except (ValueError, FileNotFoundError) as error:
            raise HTTPException(status_code=409, detail='單元材料已變更，須重新核對。') from error
    protected = chapter_listening_cuts.protect(found, data_root, held_sources=held)
    return chapter_playback(data_root, passage, entries, protected) if entries else protected
