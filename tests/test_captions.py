import logging

from src.captions import cues_in_window, parse_subtitles

SRT_TWO = """1
00:00:01,000 --> 00:00:04,000
First caption

2
00:00:04,500 --> 00:00:08,000
Second caption
"""

VTT_DOC = """WEBVTT
Kind: captions
Language: en

NOTE this is a comment block

cue-1
00:00:01.000 --> 00:00:04.000 align:start position:10%
Hello <i>world</i>

00:01.000 --> 00:02.500
Second line
continues here
"""


def test_parse_srt_two_cues():
    cues = parse_subtitles(SRT_TWO)
    assert len(cues) == 2
    assert cues[0].start_sec == 1.0
    assert cues[0].end_sec == 4.0
    assert cues[0].text == "First caption"
    assert cues[0].midpoint == 2.5
    assert cues[1].midpoint == 6.25
    assert [cue.index for cue in cues] == [1, 2]


def test_parse_srt_with_bom_and_crlf():
    text = "\ufeff" + SRT_TWO.replace("\n", "\r\n")
    cues = parse_subtitles(text)
    assert len(cues) == 2
    assert cues[0].text == "First caption"
    assert cues[1].start_sec == 4.5


def test_parse_vtt_header_notes_settings_and_multiline_text():
    cues = parse_subtitles(VTT_DOC)
    assert len(cues) == 2
    assert cues[0].start_sec == 1.0
    assert cues[0].end_sec == 4.0
    assert cues[0].text == "Hello world"
    # VTT timestamps may omit the hour part
    assert cues[1].start_sec == 1.0
    assert cues[1].end_sec == 2.5
    assert cues[1].text == "Second line continues here"


def test_parse_overlapping_cues_keeps_both():
    text = (
        "1\n00:00:00,000 --> 00:00:03,000\nFirst\n\n"
        "2\n00:00:01,000 --> 00:00:05,000\nSecond overlapping\n"
    )
    cues = parse_subtitles(text)
    assert [cue.text for cue in cues] == ["First", "Second overlapping"]
    assert cues[1].midpoint == 3.0


def test_parse_skips_malformed_block_with_warning(caplog):
    text = (
        "1\n00:00:01,000 --> 00:00:02,000\nGood cue\n\n"
        "2\nnot a timing line\nBroken\n\n"
        "3\n00:00:05,000 --> 00:00:04,000\nEnds before it starts\n\n"
        "4\n00:00:06,000 --> 00:00:07,000\nLast good\n"
    )
    with caplog.at_level(logging.WARNING, logger="src.captions"):
        cues = parse_subtitles(text)
    assert [cue.text for cue in cues] == ["Good cue", "Last good"]
    assert any("timing line" in record.message for record in caplog.records)
    assert any("end before start" in record.message for record in caplog.records)


def test_parse_keeps_zero_length_cue_and_skips_empty_text():
    text = (
        "1\n00:00:05,000 --> 00:00:05,000\nZero length\n\n"
        "2\n00:00:06,000 --> 00:00:07,000\n\n"
        "3\n00:00:08,000 --> 00:00:09,000\n<i>  </i>\n"
    )
    cues = parse_subtitles(text)
    assert len(cues) == 1
    assert cues[0].midpoint == 5.0
    assert cues[0].start_sec == cues[0].end_sec


def test_parse_empty_input():
    assert parse_subtitles(None) == []
    assert parse_subtitles("") == []
    assert parse_subtitles("   \n\n  ") == []


def test_cue_as_dict_shape():
    cue = parse_subtitles(SRT_TWO)[0]
    assert cue.as_dict() == {"startSec": 1.0, "endSec": 4.0, "text": "First caption"}


def test_cues_in_window_filters_by_midpoint():
    cues = parse_subtitles(SRT_TWO)  # midpoints 2.5 and 6.25
    assert len(cues_in_window(cues, 0.0, 5.0)) == 1
    assert len(cues_in_window(cues, 2.5, 6.25)) == 2
    assert cues_in_window(cues, 5.5, 6.0) == []
