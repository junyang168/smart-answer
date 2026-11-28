from backend.pipeline.original_slide_eval import argument_literal, color_spans


def test_accents_and_punctuation_do_not_count_as_argument_errors():
    assert argument_literal('καί（和）：太24：3，')==argument_literal('καὶ(和):太24:3,')
    assert argument_literal('【綠色】καί（和）【/綠色】')==argument_literal('καὶ，和')
    assert color_spans('【綠】καί（和）【/綠】')==color_spans('【綠色】καὶ(和)【/綠色】')


def test_word_changes_color_changes_and_arrows_remain_distinct():
    assert argument_literal('καί')!=argument_literal('κατά')
    assert argument_literal('甲→乙')!=argument_literal('甲←乙')
    assert color_spans('【黃】他們所正看著的聖殿被毀【/黃】')!=color_spans('【黃】他們所正看著的聖殿【/黃】被毀')


def test_equivalent_adjacent_color_tags_do_not_create_false_boundary_errors():
    assert color_spans('【綠】καὶ【/綠】\n【綠】（和）【/綠】') == color_spans('【綠】καί（和）【/綠】')
    assert color_spans('【黃】甲【/黃】乙【黃】丙【/黃】') != color_spans('【黃】甲丙【/黃】')
