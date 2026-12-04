"""Match exact edit effects, independent of how much unchanged context is quoted."""

def equivalent_edits(text, proposals, expected, normalize):
    """Grade connected overlapping edit spans against the same original text.

    A model may replace just the wrong letter while the Key quotes the adjoining
    unchanged letter too. Compare both postimages over their union; never match a
    different occurrence or excuse an extra changed letter inside that union.
    """
    intervals=[(e['start'],e['end'],'expected',i) for i,e in enumerate(expected)]
    intervals += [(p['start'],p['end'],'proposal',i) for i,p in enumerate(proposals)
                  if normalize(p['old'])!=normalize(p['new'])]
    intervals.sort();groups=[]
    for node in intervals:
        if groups and node[0]<groups[-1]['end']:
            groups[-1]['end']=max(groups[-1]['end'],node[1]);groups[-1]['nodes'].append(node)
        else:groups.append({'start':node[0],'end':node[1],'nodes':[node]})
    covered=set();extra=[]
    for group in groups:
        lo,hi=group['start'],group['end']
        ei=[n[3] for n in group['nodes'] if n[2]=='expected']
        pi=[n[3] for n in group['nodes'] if n[2]=='proposal']
        def apply(indices,edits):
            result=text[lo:hi]
            for i in sorted(indices,key=lambda i:edits[i]['start'],reverse=True):
                e=edits[i];result=result[:e['start']-lo]+e['new']+result[e['end']-lo:]
            return normalize(result)
        if ei and apply(pi,proposals)==apply(ei,expected):covered.update(ei)
        else:extra.extend(proposals[i] for i in pi)
    return covered,extra
