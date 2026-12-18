from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from video_agent.workspace import ProjectManager, WorkspaceError, media_summary, timeline_summary, project_digest
from video_agent.config import ConfigStore, AppConfig, AppPaths


def test_workspace_manager_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        paths = AppPaths(
            config_dir=Path(tmpdir) / "config",
            data_dir=Path(tmpdir) / "data",
            cache_dir=Path(tmpdir) / "cache",
        )
        config_store = ConfigStore(paths=paths)
        manager = ProjectManager(config=config_store)

        ws = manager.set_workspace(Path(tmpdir) / "projects")
        assert ws.exists()

        proj = manager.create_project("Workspace Proj", description="Testing workspace", aspect="16:9", fps=30)
        assert proj["name"] == "Workspace Proj"

        # List
        projects = manager.list_projects()
        assert len(projects) == 1
        assert projects[0]["name"] == "Workspace Proj"

        # Open
        opened = manager.open_project(proj["_dir"])
        assert opened["id"] == proj["id"]

        # Digest & summaries
        digest = project_digest(opened)
        assert digest["name"] == "Workspace Proj"

        tsum = timeline_summary(opened)
        assert "duration" in tsum

        # Delete
        manager.delete_project(proj["_dir"])
        assert len(manager.list_projects()) == 0
