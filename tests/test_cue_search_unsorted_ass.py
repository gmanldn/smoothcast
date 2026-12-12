"""Subtitle moment search over an out-of-order ASS file (#5762, #5150).

ASS Dialogue lines are routinely authored out of time order (typesetting and
sign layers come last). Search must still return the *earliest* matching moments
first and honour the result cap against time, not file order.
"""
import cue_search
import subtitle_encoding as se

ASS = """[Script Info]
ScriptType: v4.00+

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:10:00.00,0:10:02.00,Default,,0,0,0,,The harbour at dusk, finally
Dialogue: 0,0:00:05.00,0:00:07.00,Default,,0,0,0,,{\\i1}Harbour{\\i0} lights, first sight
Dialogue: 0,0:05:00.00,0:05:02.00,Default,,0,0,0,,Nothing relevant here
Dialogue: 0,0:02:30.00,0:02:31.00,Default,,0,0,0,,harbour, again
"""


def test_out_of_order_ass_hits_are_time_ordered_and_cap_keeps_earliest():
    cues = se._parse_timed_cues(ASS, ".ass")
    hits = cue_search.search_cues(cues, "HARBOUR")
    assert [h[0] for h in hits] == [5.0, 150.0, 600.0]
    assert hits[0][1] == "Harbour lights, first sight"
    assert [h[0] for h in cue_search.search_cues(cues, "harbour", limit=2)] == [5.0, 150.0]
