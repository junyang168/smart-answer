"""Use the actual template and rendered line widths to paginate scripture."""
from functools import lru_cache
from itertools import groupby
from math import ceil
from operator import itemgetter
from pptx import Presentation
from backend import ppt_text_layout as layout


@lru_cache(maxsize=8)
def _frame(path, modified):
    from backend.api.ppt_generator import _iter_text_frames
    deck = Presentation(path)
    for slide in deck.slides:
        for frame in _iter_text_frames(slide.shapes):
            if '{scriptureVerses}' in frame.text:
                return frame
    raise ValueError('PPT 樣板缺少讀經文字框，無法安全分頁。')


def scripture_frame(template_path=None):
    from backend.api.config import PPT_TEMPLATE_FILE
    path = template_path if template_path is not None else PPT_TEMPLATE_FILE
    return _frame(str(path), path.stat().st_mtime_ns)


def verse_line(verse):
    return f"{verse.get('chapter', 1)}:{verse.get('verse', 1)} {verse.get('text') or ''}"


def paginate(verses, frame=None):
    if not verses:
        return []
    frame = frame if frame is not None else scripture_frame()
    family = layout.template_font(frame)
    width, _ = layout.frame_extent(frame)
    width = (width-frame.margin_left-frame.margin_right)/12700*.98
    weights = []
    for verse in verses:
        visible = verse_line(verse).split(':',1)[1]
        lines = layout.wrapped_lines(visible,width,family,layout.MAX_BODY_PT)
        weights.append((lines or 1)*layout.MAX_BODY_PT*layout.LINE_HEIGHT + layout.SCRIPTURE_GAP_PT)
    # Minimize pages first, then balance their measured visual heights. A short
    # passage keeps its own slide. Never combine unrelated scripture sections.
    count=len(verses); best={count:(0,0,[])}
    for start in range(count-1,-1,-1):
        choices=[]
        for end in range(min(count,start+7),start,-1):
            lines=[verse_line(v) for v in verses[start:end]]
            if not layout.fits(frame,lines,family,layout.MAX_BODY_PT,scripture=True):
                # An exceptionally long single verse may shrink; whole verses
                # remain intact, and the renderer still checks overflow.
                if end!=start+1 or not any(layout.fits(frame,lines,family,size,scripture=True)
                                         for size in range(layout.MAX_BODY_PT-1,layout.MIN_BODY_PT-1,-1)):
                    continue
            if end in best:
                pages,cost,tail=best[end]
                choices.append((pages+1,cost+sum(weights[start:end])**2,[verses[start:end],*tail]))
        if choices:
            best[start]=min(choices,key=lambda item:(item[0],item[1]))
    if 0 not in best:
        raise layout.PptTextOverflowError('單節讀經經文過長，無法安全分頁；請管理員核對。')
    return best[0][2]


MAX_READERS = 4
MAX_VERSES_PER_READER = 7
SINGLE_READER_VERSE_LIMIT = 5


def minimum_readers(verse_counts):
    total = sum(verse_counts)
    if total == 0:
        return 0
    if total <= SINGLE_READER_VERSE_LIMIT:
        return 1
    count = max(2, ceil(total / MAX_VERSES_PER_READER))
    if count > MAX_READERS:
        raise ValueError('讀經安排超過上限：最多 4 位同工，每人最多 7 節；請管理員調整經文安排。')
    return count


def reader_groups(sections, reader_count):
    verses = [
        (index, verse)
        for index, section in enumerate(sections)
        for verse in (section.get('verses') or [])
    ]
    minimum = minimum_readers([len(verses)])
    if reader_count > MAX_READERS:
        raise ValueError('讀經同工最多 4 位。')
    if reader_count < minimum:
        raise ValueError(f'讀經同工人數不足：這些經文至少需要 {minimum} 位讀經同工。')
    if not verses:
        return []

    target = min(reader_count, len(verses))
    base, extra = divmod(len(verses), target)
    start = 0
    result = []
    for reader_index in range(target):
        end = start + base + (reader_index < extra)
        # A reader can continue across references. Keep each reference separate
        # so the slide renderer retains the correct book and passage label.
        for section, segment in groupby(verses[start:end], key=itemgetter(0)):
            result.append({'section': section, 'verses': [verse for _, verse in segment],
                           'reader_index': reader_index})
        start = end
    return result
