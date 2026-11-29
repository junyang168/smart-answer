from backend.pipeline import series_unit_reader as r


def test_api_source_times_are_seconds_and_old_clock_strings_still_parse():
    assert r._parse_clock_seconds(2676.0) == 2676.0
    assert r._parse_clock_seconds("44:36") == 2676.0
    assert r._parse_clock_seconds(None) is None


def test_native_slide_rows_are_labelled_and_lose_colour_marks():
    md = dict(native_slide=True, modality="visual", visual_locator="slide:c-0150", slide_time_ms=2690000,
              text="太24:34 【黃】這世代【/黃】", time=2676.0)
    png = dict(native_slide=True, modality="visual", visual_locator="slide:c-0017", slide_time_ms=340080,
               text="[投影片 L1 slide:c-0017]", time=300.0)
    assert r._row_text(md) == "〔投影片 c-0150〕太24:34 這世代" and r._row_start(md) == 2690.0
    assert r._row_text(png) == "〔投影片 c-0017：圖〕"
    assert r._row_text(dict(text="他的話", time="00:05")) == "他的話"
