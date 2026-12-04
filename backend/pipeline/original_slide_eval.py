"""Deterministic non-error tolerance and bounded focused grading against owner-approved PNG keys."""
import re
import unicodedata

COLOR = re.compile(r'【(/?)(黃|綠|淺藍|藍|紅|白|紫|橙|粉紅|灰|黑)(?:色)?】')


def argument_literal(value):
    """Comparison only: leave saved source bytes intact; accents/punctuation are not errors."""
    value=COLOR.sub('',value)
    result=[]
    for c in unicodedata.normalize('NFD',value):
        if c.isspace() or unicodedata.category(c).startswith('P'):continue
        if unicodedata.combining(c) and any(s in unicodedata.name(c,'') for s in ('ACUTE','GRAVE','CIRCUMFLEX','PERISPOMENI','TONOS')):
            continue
        result.append(c)
    return ''.join(result)


def color_spans(markdown):
    result=[];stack=[];position=0;continuous=False
    for match in COLOR.finditer(markdown):
        text=argument_literal(markdown[position:match.start()])
        if text:
            if stack:
                if continuous and result and result[-1][0]==stack[-1]:
                    result[-1]=(stack[-1],result[-1][1]+text)
                else:result.append((stack[-1],text))
                continuous=True
            else:continuous=False
        if match[1]:
            if not stack or stack.pop()!=match[2]:raise ValueError('Invalid color scopes')
        else:stack.append(match[2])
        position=match.end()
    if stack:raise ValueError('Unclosed color scopes')
    return result


def grade_saved_blind(comparison):
    """Report only the explicit checked facts, never claim a whole lecture semantic pass."""
    rows={row['draft']['index']:row for row in comparison}
    def check(index,phase):
        spans=color_spans(rows[index][phase]['markdown'])
        if index==3:
            return any(c=='綠' and argument_literal('καί和') in t for c,t in spans)
        wanted=argument_literal('他們所正看著的聖殿')
        bad=argument_literal('被毀')
        return any(c=='黃' and wanted in t for c,t in spans) and not any(c=='黃' and bad in t for c,t in spans)
    phases={}
    for phase in ('draft','reviewed'):
        outcomes={str(i):check(i,phase) for i in (3,4)}
        phases[phase]={'covered':sum(outcomes.values()),'missing':sum(not x for x in outcomes.values()),
                       'merged':0,'extra':0,'argument_color_errors':sum(not x for x in outcomes.values()),'facts':outcomes}
    control=[i for i in (17,22,45) if i in rows]
    changed=[i for i in control if argument_literal(rows[i]['draft']['markdown'])!=argument_literal(rows[i]['reviewed']['markdown'])
             or color_spans(rows[i]['draft']['markdown'])!=color_spans(rows[i]['reviewed']['markdown'])]
    return {'scope':'two specified color-boundary facts and three clean controls; not full-lecture semantic grading',
            'policy':'argument-quality.v3','phases':phases,'control_count':len(control),'review_new_control_errors':len(changed),
            'changed_controls':changed,'accent_and_punctuation_error_count':0,
            'note':'Original accent/punctuation differences are retained in saved answers and do not count as errors.'}
