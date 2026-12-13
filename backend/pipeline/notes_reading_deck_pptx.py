"""Native editable PowerPoint (.pptx) exporter for ``notes_manuscript`` Visual Reading Decks (#999).

Takes the reader-safe payload produced by ``build_reading_deck_api_payload`` and exports a
16:9 widescreen dark-theme ``.pptx`` matching the web Visual Reading Deck design, with native
PowerPoint tables, cards, columns, 4-stage flow boxes, and ``reading_notes`` in Speaker Notes.
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

# Palette aligned with ReadingDeckViewer.tsx / ChapterSlide.tsx
SLATE_950 = RGBColor(2, 6, 23)       # #020617
SLATE_900 = RGBColor(15, 23, 42)     # #0f172a
SLATE_800 = RGBColor(30, 41, 59)     # #1e293b
SLATE_700 = RGBColor(51, 65, 85)     # #334155
SLATE_400 = RGBColor(148, 163, 184)  # #94a3b8
SLATE_200 = RGBColor(226, 232, 240)  # #e2e8f0
WHITE = RGBColor(255, 255, 255)

AMBER_950 = RGBColor(48, 25, 6)      # warm dark amber card highlight
AMBER_500 = RGBColor(245, 158, 11)   # #f59e0b
AMBER_400 = RGBColor(251, 191, 36)   # #fbbf24
AMBER_300 = RGBColor(252, 211, 77)   # #fcd34d
AMBER_200 = RGBColor(253, 230, 138)  # #fde68a

FONT_SANS = "PingFang TC"
FONT_SERIF = "Songti TC"

_INLINE_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)")


def _strip_markdown(text: str) -> str:
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", text or "")
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\*([^*]+)\*", r"\1", s)
    return s.strip()


def _add_inline_runs(
    paragraph: Any,
    text: str,
    *,
    font_size: int,
    base_color: RGBColor = SLATE_200,
    bold_color: RGBColor = AMBER_200,
    font_name: str = FONT_SANS,
    base_bold: bool = False,
) -> None:
    """Parse ``**bold**``, ``*italic*``, and `` `code` `` into styled pptx runs."""
    raw = text or ""
    last = 0
    for match in _INLINE_RE.finditer(raw):
        if match.start() > last:
            run = paragraph.add_run()
            run.text = raw[last : match.start()]
            run.font.name = font_name
            run.font.size = Pt(font_size)
            run.font.color.rgb = base_color
            run.font.bold = base_bold
        token = match.group(0)
        run = paragraph.add_run()
        run.font.name = font_name
        run.font.size = Pt(font_size)
        if token.startswith("**") and token.endswith("**"):
            run.text = token[2:-2]
            run.font.bold = True
            run.font.color.rgb = bold_color
        elif token.startswith("`") and token.endswith("`"):
            run.text = token[1:-1]
            run.font.color.rgb = AMBER_300
            run.font.bold = base_bold
        else:
            run.text = token[1:-1]
            run.font.italic = True
            run.font.color.rgb = base_color
            run.font.bold = base_bold
        last = match.end()
    if last < len(raw) or not raw:
        run = paragraph.add_run()
        run.text = raw[last:]
        run.font.name = font_name
        run.font.size = Pt(font_size)
        run.font.color.rgb = base_color
        run.font.bold = base_bold


def _set_slide_bg(slide: Any, color: RGBColor = SLATE_950) -> None:
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def _add_rect(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    *,
    fill_color: RGBColor,
    border_color: RGBColor | None = None,
    border_pt: float = 1.0,
    rounded: bool = True,
) -> Any:
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(
        shape_type, Inches(left), Inches(top), Inches(width), Inches(height)
    )
    if rounded:
        shape.adjustments[0] = 0.04
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill_color
    if border_color is not None:
        shape.line.color.rgb = border_color
        shape.line.width = Pt(border_pt)
    else:
        shape.line.fill.background()
    return shape


def _add_textbox(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    *,
    vertical_anchor: MSO_ANCHOR = MSO_ANCHOR.TOP,
) -> Any:
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = vertical_anchor
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    return tf


def _add_cover_slide(prs: Presentation, payload: dict[str, Any]) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _set_slide_bg(slide, SLATE_950)

    # Top amber bar
    _add_rect(slide, 0.0, 0.0, 13.333, 0.10, fill_color=AMBER_400, rounded=False)

    # Badge
    tf_badge = _add_textbox(slide, 0.9, 1.15, 11.5, 0.45)
    p = tf_badge.paragraphs[0]
    _add_inline_runs(
        p,
        "王守仁教授聖經講論文庫  ·  釋經筆記圖文精讀",
        font_size=14,
        base_color=AMBER_300,
        base_bold=True,
    )

    # Main Title
    tf_title = _add_textbox(slide, 0.9, 1.75, 11.5, 1.45)
    p = tf_title.paragraphs[0]
    _add_inline_runs(
        p,
        str(payload.get("deck_title") or ""),
        font_size=36,
        base_color=WHITE,
        font_name=FONT_SERIF,
        base_bold=True,
    )

    # Subtitle / passage
    sub_parts = [p for p in [payload.get("passage"), payload.get("subtitle")] if p]
    if sub_parts:
        tf_sub = _add_textbox(slide, 0.9, 3.25, 11.5, 0.65)
        p = tf_sub.paragraphs[0]
        _add_inline_runs(p, "  ·  ".join(str(x) for x in sub_parts), font_size=17, base_color=SLATE_200)

    # Section outline card
    sections = payload.get("sections") or []
    if sections:
        _add_rect(
            slide,
            0.9,
            4.15,
            11.5,
            2.35,
            fill_color=SLATE_900,
            border_color=SLATE_700,
            border_pt=1.0,
        )
        tf_sec = _add_textbox(slide, 1.15, 4.30, 11.0, 2.05)
        p0 = tf_sec.paragraphs[0]
        _add_inline_runs(p0, "本篇精讀脈絡", font_size=12, base_color=AMBER_300, base_bold=True)
        p0.space_after = Pt(6)
        sec_font = 12 if len(sections) <= 7 else 11
        for sec in sections[:9]:
            p = tf_sec.add_paragraph()
            p.space_after = Pt(3)
            _add_inline_runs(p, f"•  {sec.get('title', '')}", font_size=sec_font, base_color=SLATE_200)

    # Footer disclaimer
    tf_foot = _add_textbox(slide, 0.9, 6.85, 11.5, 0.35)
    p = tf_foot.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    _add_inline_runs(p, "要點為編輯整理，非原話", font_size=11, base_color=SLATE_400)


def _render_table(
    slide: Any,
    headers: list[str],
    rows: list[list[str]],
    *,
    top: float,
    height: float,
) -> None:
    ncols = len(headers)
    nrows = len(rows) + 1
    left = 0.75
    width = 11.83
    shape = slide.shapes.add_table(
        nrows, ncols, Inches(left), Inches(top), Inches(width), Inches(height)
    )
    table = shape.table

    # Smart column widths: keep first column compact when 3+ columns
    if ncols >= 3:
        first_w = width * 0.22
        rest_w = (width - first_w) / (ncols - 1)
        table.columns[0].width = Inches(first_w)
        for c in range(1, ncols):
            table.columns[c].width = Inches(rest_w)
    else:
        col_w = width / max(1, ncols)
        for c in range(ncols):
            table.columns[c].width = Inches(col_w)

    body_font = 13 if nrows <= 5 else (12 if nrows <= 7 else 11)

    for c_idx, h_text in enumerate(headers):
        cell = table.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = SLATE_800
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.margin_left = Inches(0.12)
        cell.margin_right = Inches(0.12)
        cell.margin_top = Inches(0.08)
        cell.margin_bottom = Inches(0.08)
        p = cell.text_frame.paragraphs[0]
        _add_inline_runs(p, str(h_text), font_size=body_font, base_color=AMBER_300, base_bold=True)

    for r_idx, row in enumerate(rows):
        row_bg = SLATE_900 if r_idx % 2 == 0 else SLATE_950
        for c_idx in range(ncols):
            val = str(row[c_idx]) if c_idx < len(row) else ""
            cell = table.cell(r_idx + 1, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = row_bg
            cell.vertical_anchor = MSO_ANCHOR.TOP
            cell.margin_left = Inches(0.12)
            cell.margin_right = Inches(0.12)
            cell.margin_top = Inches(0.08)
            cell.margin_bottom = Inches(0.08)
            p = cell.text_frame.paragraphs[0]
            _add_inline_runs(
                p,
                val,
                font_size=body_font,
                base_color=WHITE if c_idx == 0 else SLATE_200,
                base_bold=(c_idx == 0),
            )


def _render_cards(
    slide: Any,
    cards: list[dict[str, Any]],
    *,
    top: float,
    height: float,
) -> None:
    count = len(cards)
    gap = 0.25
    total_w = 11.83
    card_w = (total_w - gap * (count - 1)) / count
    left_start = 0.75

    for i, card in enumerate(cards):
        left = left_start + i * (card_w + gap)
        _add_rect(
            slide,
            left,
            top,
            card_w,
            height,
            fill_color=SLATE_900,
            border_color=SLATE_700,
            border_pt=1.0,
        )
        # Number badge
        badge = slide.shapes.add_shape(
            MSO_SHAPE.OVAL, Inches(left + 0.20), Inches(top + 0.22), Inches(0.36), Inches(0.36)
        )
        badge.fill.solid()
        badge.fill.fore_color.rgb = AMBER_950
        badge.line.color.rgb = AMBER_400
        badge.line.width = Pt(1.0)
        bp = badge.text_frame.paragraphs[0]
        bp.alignment = PP_ALIGN.CENTER
        _add_inline_runs(bp, str(i + 1), font_size=12, base_color=AMBER_300, base_bold=True)

        tf_h = _add_textbox(slide, left + 0.66, top + 0.20, card_w - 0.84, 0.75)
        hp = tf_h.paragraphs[0]
        _add_inline_runs(
            hp,
            str(card.get("heading") or ""),
            font_size=15,
            base_color=AMBER_200,
            font_name=FONT_SERIF,
            base_bold=True,
        )

        body_text = str(card.get("body") or "")
        body_font = 13 if len(body_text) < 120 else 12
        tf_b = _add_textbox(slide, left + 0.20, top + 0.98, card_w - 0.40, height - 1.15)
        bp2 = tf_b.paragraphs[0]
        _add_inline_runs(bp2, body_text, font_size=body_font, base_color=SLATE_200)


def _render_stages(
    slide: Any,
    stages: list[dict[str, Any]],
    *,
    top: float,
    height: float,
) -> None:
    count = len(stages)
    gap = 0.20
    total_w = 11.83
    stage_w = (total_w - gap * (count - 1)) / count
    left_start = 0.75

    for i, stage in enumerate(stages):
        left = left_start + i * (stage_w + gap)
        is_accent = bool(stage.get("accent"))
        _add_rect(
            slide,
            left,
            top,
            stage_w,
            height,
            fill_color=AMBER_950 if is_accent else SLATE_900,
            border_color=AMBER_400 if is_accent else SLATE_700,
            border_pt=1.5 if is_accent else 1.0,
        )
        # Stage label pill
        tf_lbl = _add_textbox(slide, left + 0.16, top + 0.18, stage_w - 0.32, 0.48)
        lp = tf_lbl.paragraphs[0]
        _add_inline_runs(
            lp,
            str(stage.get("label") or f"階段 {i + 1}"),
            font_size=13,
            base_color=AMBER_300,
            base_bold=True,
        )

        # Stage lines
        lines = [str(x) for x in (stage.get("lines") or []) if str(x).strip()]
        total_chars = sum(len(x) for x in lines)
        line_font = 13 if total_chars < 90 else (12 if total_chars < 150 else 11)
        tf_body = _add_textbox(slide, left + 0.16, top + 0.72, stage_w - 0.32, height - 0.88)
        for l_idx, line in enumerate(lines):
            p = tf_body.paragraphs[0] if l_idx == 0 else tf_body.add_paragraph()
            p.space_after = Pt(6)
            _add_inline_runs(p, line, font_size=line_font, base_color=SLATE_200)


def _render_columns(
    slide: Any,
    columns: list[dict[str, Any]],
    *,
    top: float,
    height: float,
) -> None:
    count = len(columns)
    gap = 0.30
    total_w = 11.83
    col_w = (total_w - gap * (count - 1)) / count
    left_start = 0.75

    for i, col in enumerate(columns):
        left = left_start + i * (col_w + gap)
        is_hi = bool(col.get("highlight"))
        _add_rect(
            slide,
            left,
            top,
            col_w,
            height,
            fill_color=AMBER_950 if is_hi else SLATE_900,
            border_color=AMBER_400 if is_hi else SLATE_700,
            border_pt=1.5 if is_hi else 1.0,
        )
        tf_h = _add_textbox(slide, left + 0.24, top + 0.20, col_w - 0.48, 0.55)
        hp = tf_h.paragraphs[0]
        _add_inline_runs(
            hp,
            str(col.get("heading") or ""),
            font_size=16,
            base_color=AMBER_300 if is_hi else WHITE,
            font_name=FONT_SERIF,
            base_bold=True,
        )

        bullets = [str(b) for b in (col.get("bullets") or []) if str(b).strip()]
        footnote = str(col.get("footnote") or "").strip()
        total_chars = sum(len(b) for b in bullets)
        b_font = 13 if total_chars < 180 and len(bullets) <= 5 else 12
        body_h = height - (1.35 if footnote else 0.90)
        tf_b = _add_textbox(slide, left + 0.24, top + 0.78, col_w - 0.48, max(1.0, body_h))
        for b_idx, bullet in enumerate(bullets):
            p = tf_b.paragraphs[0] if b_idx == 0 else tf_b.add_paragraph()
            p.space_after = Pt(6)
            _add_inline_runs(p, f"•  {bullet}", font_size=b_font, base_color=SLATE_200)

        if footnote:
            tf_fn = _add_textbox(slide, left + 0.24, top + height - 0.55, col_w - 0.48, 0.45)
            fp = tf_fn.paragraphs[0]
            _add_inline_runs(fp, footnote, font_size=11, base_color=SLATE_400)


def _add_content_slide(prs: Presentation, slide_data: dict[str, Any], total: int) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _set_slide_bg(slide, SLATE_950)

    sec_title = str(slide_data.get("section_title") or "")
    idx = int(slide_data.get("index", 0))
    sec_slide_idx = int(slide_data.get("section_slide_index", 1))
    sec_slide_cnt = int(slide_data.get("section_slide_count", 1))

    # Top header bar
    tf_meta_l = _add_textbox(slide, 0.75, 0.22, 9.0, 0.35)
    pl = tf_meta_l.paragraphs[0]
    meta_label = sec_title
    if sec_slide_cnt > 1:
        meta_label = f"{sec_title}   ({sec_slide_idx}/{sec_slide_cnt})"
    _add_inline_runs(pl, meta_label, font_size=11, base_color=AMBER_300, base_bold=True)

    tf_meta_r = _add_textbox(slide, 10.5, 0.22, 2.08, 0.35)
    pr = tf_meta_r.paragraphs[0]
    pr.alignment = PP_ALIGN.RIGHT
    _add_inline_runs(pr, f"第 {idx + 1} / {total} 頁", font_size=11, base_color=SLATE_400)

    _add_rect(slide, 0.75, 0.58, 11.83, 0.015, fill_color=SLATE_800, rounded=False)

    # Slide title
    tf_title = _add_textbox(slide, 0.75, 0.68, 11.83, 0.68)
    pt = tf_title.paragraphs[0]
    _add_inline_runs(
        pt,
        str(slide_data.get("title") or ""),
        font_size=24,
        base_color=WHITE,
        font_name=FONT_SERIF,
        base_bold=True,
    )

    body_top = 1.42
    banner = str(slide_data.get("banner") or "").strip()
    if banner:
        _add_rect(
            slide,
            0.75,
            1.38,
            11.83,
            0.52,
            fill_color=AMBER_950,
            border_color=AMBER_500,
            border_pt=0.75,
        )
        tf_ban = _add_textbox(slide, 0.92, 1.44, 11.50, 0.42, vertical_anchor=MSO_ANCHOR.MIDDLE)
        pb = tf_ban.paragraphs[0]
        _add_inline_runs(pb, banner, font_size=12, base_color=AMBER_200)
        body_top = 2.02

    callout = str(slide_data.get("callout") or "").strip()
    body_bottom = 5.95 if callout else 6.75
    body_h = max(2.2, body_bottom - body_top)

    layout = str(slide_data.get("layout") or "")
    headers = slide_data.get("table_headers") or []
    rows = slide_data.get("table_rows") or []
    cards = slide_data.get("cards") or []
    stages = slide_data.get("stages") or []
    columns = slide_data.get("columns") or []

    if layout in ("comparison_table", "table_callout") and headers:
        _render_table(slide, headers, rows, top=body_top, height=body_h)
    elif layout == "three_cards" and cards:
        _render_cards(slide, cards, top=body_top, height=body_h)
    elif layout == "four_stage_flow" and stages:
        _render_stages(slide, stages, top=body_top, height=body_h)
    elif layout in ("two_column", "word_study_split") and columns:
        _render_columns(slide, columns, top=body_top, height=body_h)

    if callout:
        _add_rect(slide, 0.75, 6.08, 11.83, 0.72, fill_color=SLATE_900, rounded=True)
        _add_rect(slide, 0.75, 6.08, 0.09, 0.72, fill_color=AMBER_400, rounded=False)
        tf_c = _add_textbox(slide, 0.98, 6.12, 11.45, 0.64, vertical_anchor=MSO_ANCHOR.MIDDLE)
        pc = tf_c.paragraphs[0]
        _add_inline_runs(pc, "核心結論  ", font_size=13, base_color=AMBER_300, base_bold=True)
        _add_inline_runs(pc, callout, font_size=13, base_color=WHITE)

    # Footer
    _add_rect(slide, 0.75, 6.94, 11.83, 0.015, fill_color=SLATE_800, rounded=False)
    tf_fl = _add_textbox(slide, 0.75, 7.00, 8.5, 0.32)
    pfl = tf_fl.paragraphs[0]
    _add_inline_runs(pfl, sec_title, font_size=10, base_color=SLATE_400)

    tf_fr = _add_textbox(slide, 9.5, 7.00, 3.08, 0.32)
    pfr = tf_fr.paragraphs[0]
    pfr.alignment = PP_ALIGN.RIGHT
    _add_inline_runs(pfr, "要點為編輯整理，非原話", font_size=10, base_color=SLATE_400)

    # Speaker notes (精讀導言)
    notes_list = [_strip_markdown(str(n)) for n in (slide_data.get("reading_notes") or []) if str(n).strip()]
    if notes_list:
        notes_slide = slide.notes_slide
        notes_tf = notes_slide.notes_text_frame
        notes_tf.text = "【精讀導言】\n" + "\n\n".join(notes_list)


def build_reading_deck_pptx_bytes(payload: dict[str, Any]) -> bytes:
    """Build a native 16:9 ``.pptx`` binary from a ``build_reading_deck_api_payload`` dict."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    _add_cover_slide(prs, payload)
    slides = payload.get("slides") or []
    total = len(slides)
    for slide_data in slides:
        _add_content_slide(prs, slide_data, total)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def export_reading_deck_pptx(series_dir: Path, out_path: Path) -> Path:
    """Export a staged ``unit_argument_series/<series>`` reading deck directly to ``out_path``."""
    from backend.pipeline.notes_reading_deck_renderer import build_reading_deck_api_payload

    payload = build_reading_deck_api_payload(series_dir)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(build_reading_deck_pptx_bytes(payload))
    return out_path
