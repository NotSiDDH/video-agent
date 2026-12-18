from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from video_agent.project import (
    ASPECT_PRESETS,
    ASPECT_ALIASES,
    default_settings,
    normalize_aspect,
    default_timeline,
    default_memory,
    new_project_dict,
    normalize_project,
    clip_raw_duration,
    transition_of,
    reflow_timeline,
    timeline_duration,
    resolve_audio_window,
    find_clip,
    clip_at_time,
    new_clip,
    new_graphic,
    ProjectStore,
    clips_summary,
)


def test_aspect_normalization():
    assert normalize_aspect("16:9") == "16:9"
    assert normalize_aspect("youtube") == "16:9"
    assert normalize_aspect("vertical") == "9:16"
    assert normalize_aspect("unknown", "16:9") == "16:9"
    assert normalize_aspect(None, "1:1") == "1:1"


def test_default_settings():
    settings = default_settings("16:9", 30)
    assert settings["aspect_ratio"] == "16:9"
    assert settings["width"] == 1920
    assert settings["height"] == 1080
    assert settings["fps"] == 30


def test_new_project_dict():
    proj = new_project_dict("Test Project", "Description", "9:16", 60)
    assert proj["name"] == "Test Project"
    assert proj["description"] == "Description"
    assert proj["settings"]["aspect_ratio"] == "9:16"
    assert proj["settings"]["fps"] == 60
    assert "id" in proj
    assert "created_at" in proj


def test_normalize_project():
    raw = {"name": "  "}
    norm = normalize_project(raw)
    assert norm["name"] == "  "
    assert "timeline" in norm
    assert "media" in norm
    assert "render" in norm
    assert "history" in norm


def test_project_store_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = ProjectStore()
        proj = store.create(tmpdir, "My Proj", "A test project", "16:9", 30)
        assert proj["name"] == "My Proj"
        proj_dir = Path(proj["_dir"])
        assert proj_dir.exists()

        # Load
        loaded = store.load(proj_dir)
        assert loaded["id"] == proj["id"]
        assert loaded["name"] == "My Proj"

        # List
        projects = store.list_projects(tmpdir)
        assert len(projects) == 1
        assert projects[0]["name"] == "My Proj"

        # History
        store.record_history(loaded, "test_action", "Did something")
        assert len(loaded["history"]) >= 2  # created + test_action

        # Memory
        pref = store.add_preference(loaded, "Use fast pacing")
        assert pref["text"] == "Use fast pacing"
        fact = store.add_fact(loaded, "Project is about AI")
        assert fact["text"] == "Project is about AI"
        store.add_summary(loaded, "Summarise", "Summary text")

        mem = store.load_memory(loaded)
        assert len(mem["preferences"]) == 1
        assert len(mem["facts"]) == 1
        assert len(mem["summaries"]) == 1

        # Checkpoints
        cp = store.create_checkpoint(loaded, "Initial Checkpoint")
        assert cp["label"] == "Initial Checkpoint"
        checkpoints = store.list_checkpoints(loaded)
        assert len(checkpoints) == 1

        # Modify and restore
        loaded["name"] = "Changed Name"
        store.save(loaded)
        assert store.load(proj_dir)["name"] == "Changed Name"

        store.restore_checkpoint(loaded, cp["id"])
        assert loaded["name"] == "My Proj"
