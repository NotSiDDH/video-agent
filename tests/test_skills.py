from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from video_agent.skills.validator import (
    _parse_yaml_lite,
    parse_frontmatter,
    scan_text,
    validate_skill_text,
    validate_skill_file,
    ValidationResult,
)
from video_agent.skills.manager import SkillManager, SkillInstallError


def test_yaml_lite_parser():
    yaml_text = """
    name: test-skill
    description: A test skill for validation
    auteur:
      version: "1.0.0"
      permissions:
        - read_project
        - write_project
    """
    parsed = _parse_yaml_lite(yaml_text)
    assert parsed["name"] == "test-skill"
    assert parsed["description"] == "A test skill for validation"
    assert parsed["auteur"]["version"] == "1.0.0"
    assert "read_project" in parsed["auteur"]["permissions"]


def test_parse_frontmatter():
    content = "---\nname: my-skill\ndescription: desc\n---\nBody instructions here."
    meta, body, errors = parse_frontmatter(content)
    assert meta["name"] == "my-skill"
    assert "Body instructions" in body
    assert not errors

    # Missing frontmatter
    m2, b2, errs2 = parse_frontmatter("Just text")
    assert errs2


def test_scan_text_critical():
    danger = "rm -rf /"
    errors, warnings = scan_text(danger)
    assert len(errors) > 0
    assert any("recursive delete" in e for e in errors)

    warn = "eval('print(1)')"
    e2, w2 = scan_text(warn)
    assert len(w2) > 0


def test_validate_skill_text():
    valid_skill = """---
name: good-skill
description: A perfectly valid test skill description.
metadata:
  auteur:
    version: "1.0.0"
    permissions:
      - read_project
    requires:
      binaries:
        - python
---
Follow these safe instructions carefully.
"""
    result = validate_skill_text(valid_skill, check_dependencies=False)
    assert result.ok
    assert result.name == "good-skill"
    assert "read_project" in result.permissions

    invalid_name = """---
name: BAD NAME WITH SPACES
description: Invalid skill name.
---
Instructions.
"""
    res_bad = validate_skill_text(invalid_name, check_dependencies=False)
    assert not res_bad.ok
    assert any("name" in e.lower() for e in res_bad.errors)


def test_skill_manager_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        user_skills = tmp_path / "user_skills"
        user_skills.mkdir()

        # Create a valid third-party skill folder
        skill_dir = user_skills / "sample-skill"
        skill_dir.mkdir()
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text(
            """---
name: sample-skill
description: Sample third party skill description.
metadata:
  auteur:
    permissions:
      - read_project
---
Do sample things.
""",
            encoding="utf-8",
        )

        manager = SkillManager(user_dir=user_skills, bundled_dir=tmp_path / "bundled")
        skills = manager.list_skills(include_project=False)
        assert len(skills) == 1
        assert skills[0]["name"] == "sample-skill"

        rec = manager.get("sample-skill")
        assert rec is not None

        read_res = manager.read_skill("sample-skill")
        assert "Sample third party skill" in read_res["content"]
        assert read_res["untrusted"]

        # Remove skill
        rem = manager.remove("sample-skill")
        assert rem["ok"]
        assert manager.get("sample-skill") is None
