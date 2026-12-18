from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from video_agent.media.subtitles import (
    group_transcript,
    build_srt,
    build_vtt,
    write_subtitle_files,
    build_ass,
    _rgb_to_ass,
    _with_alpha,
    _ass_escape,
)
from video_agent.workspace import parse_subtitle_text


def test_group_transcript():
    transcript = {
        "segments": [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "Hello world this is a test caption group.",
                "words": [
                    {"word": "Hello", "start": 0.0, "end": 0.4},
                    {"word": "world,", "start": 0.4, "end": 0.9},
                    {"word": "this", "start": 1.0, "end": 1.3},
                    {"word": "is", "start": 1.3, "end": 1.5},
                    {"word": "a", "start": 1.5, "end": 1.6},
                    {"word": "test.", "start": 1.6, "end": 2.0},
                ],
            }
        ]
    }
    groups = group_transcript(transcript, max_words=3)
    assert len(groups) > 0
    assert "Hello" in groups[0]["text"]


def test_srt_and_vtt_builders():
    groups = [
        {"index": 0, "start": 0.5, "end": 2.0, "text": "Hello world", "words": []},
        {"index": 1, "start": 2.5, "end": 4.0, "text": "Second line", "words": []},
    ]
    srt = build_srt(groups, uppercase=True)
    assert "HELLO WORLD" in srt
    assert "00:00:00,500 --> 00:00:02,000" in srt

    vtt = build_vtt(groups, uppercase=False)
    assert vtt.startswith("WEBVTT")
    assert "Hello world" in vtt

    with tempfile.TemporaryDirectory() as tmpdir:
        files = write_subtitle_files(groups, tmpdir, stem="test_caps")
        assert Path(files["srt"]).exists()
        assert Path(files["vtt"]).exists()


def test_ass_styling_and_build():
    assert _rgb_to_ass("#FFFFFF") == "&H00FFFFFF"
    assert _rgb_to_ass("FF0000") == "&H000000FF"
    assert _with_alpha("&H00FFFFFF", 0.5) is not None
    assert _ass_escape("Line 1\nLine 2 {bracket}") == "Line 1\\NLine 2 \\{bracket\\}"

    groups = [
        {"index": 0, "start": 0.0, "end": 2.0, "text": "Caption text", "words": []}
    ]
    graphics = [
        {"kind": "title", "text": "Title Text", "subtitle": "Subtitle text", "start": 0.0, "duration": 3.0}
    ]
    ass_content = build_ass(
        groups,
        style="glass",
        width=1920,
        height=1080,
        position="bottom",
        uppercase=True,
        graphics=graphics,
    )
    assert "[Script Info]" in ass_content
    assert "CAPTION TEXT" in ass_content
    assert "Title Text" in ass_content


def test_parse_subtitle_text():
    srt_content = """1
00:00:01,000 --> 00:00:04,000
Imported subtitle text line.
"""
    transcript = parse_subtitle_text(srt_content)
    assert transcript["engine"] == "imported-subtitles"
    assert len(transcript["segments"]) == 1
    assert "Imported subtitle" in transcript["text"]
