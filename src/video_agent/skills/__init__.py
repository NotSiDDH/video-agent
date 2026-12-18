"""Skills system: bundled HyperFrames skills and validated third-party SKILL.md installs."""

from .manager import SkillInstallError, SkillManager, format_skill_list
from .validator import (
    HIGH_RISK_PERMISSIONS,
    PERMISSION_DESCRIPTIONS,
    ValidationResult,
    parse_frontmatter,
    validate_skill_file,
    validate_skill_text,
)

__all__ = [
    "SkillManager",
    "SkillInstallError",
    "ValidationResult",
    "validate_skill_text",
    "validate_skill_file",
    "parse_frontmatter",
    "format_skill_list",
    "PERMISSION_DESCRIPTIONS",
    "HIGH_RISK_PERMISSIONS",
]
