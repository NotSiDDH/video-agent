from __future__ import annotations

import pytest
from video_agent.project import (
    new_project_dict,
    new_clip,
    new_graphic,
    clip_raw_duration,
    transition_of,
    reflow_timeline,
    timeline_duration,
    resolve_audio_window,
    find_clip,
    clip_at_time,
    clips_summary,
)


def test_clip_raw_duration():
    clip = {"in": 0.0, "out": 3.0, "speed": 1.5}
    assert clip_raw_duration(clip) == 2.0  # (3.0 - 0.0) / 1.5


def test_transition_of():
    clip = {"transition": {"type": "fade", "duration": 0.5}}
    assert transition_of(clip) == ("fade", 0.5)

    invalid = {"transition": {"type": "badtype", "duration": 1.0}}
    assert transition_of(invalid) == ("fade", 1.0)  # normalized / defaulted

    none_trans = {"transition": {"type": "none", "duration": 0.0}}
    assert transition_of(none_trans) == ("none", 0.0)


def test_reflow_timeline_and_math():
    proj = new_project_dict("Timeline Test")
    c1 = new_clip("video1.mp4", 0.0, 4.0, name="Clip 1")
    c1["transition"] = {"type": "fade", "duration": 1.0}
    c2 = new_clip("video2.mp4", 0.0, 4.0, name="Clip 2")

    proj["timeline"]["clips"] = [c1, c2]
    proj["timeline"]["overlays"] = [{"start": 0.0, "duration": 2.0, "opacity": 0.9, "width_ratio": 0.2}]
    proj["timeline"]["graphics"] = [new_graphic(kind="title", text="Hello", start=0.0, duration=2.0)]
    proj["timeline"]["audio"] = [{"start": 0.0, "volume": 0.5, "fade_in": 0.5, "fade_out": 0.5}]

    total = reflow_timeline(proj)
    # c1 effective = 4.0, c2 effective = 4.0. transition clamped to min(4,4)*0.5 = 2.0, but let's check actual clamping logic:
    # raw=[4.0, 4.0], max_duration = min(4,4)*0.5 = 2.0. Requested transition duration 1.0 <= 2.0, so duration = 1.0.
    # total duration = 4.0 + 4.0 - 1.0 = 7.0.
    assert total == 7.0
    assert timeline_duration(proj) == 7.0

    assert find_clip(proj, c1["id"]) == c1
    assert find_clip(proj, "nonexistent") is None

    at_1 = clip_at_time(proj, 1.0)
    assert at_1["id"] == c1["id"]

    summary = clips_summary(proj)
    assert len(summary) == 2


def test_resolve_audio_window():
    track = {"start": 1.0, "in": 0.0, "out": 5.0, "fit_to_timeline": False, "loop": False}
    window = resolve_audio_window(track, project_duration=10.0, source_duration=10.0)
    assert window["start"] == 1.0
    assert window["active_duration"] == 5.0
    assert window["source_in"] == 0.0
    assert window["source_out"] == 5.0
