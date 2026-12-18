"""Validation and static safety scanning for SKILL.md files.

Third-party skills are treated as untrusted input: their text is scanned for
dangerous instructions before they are allowed into the workspace, and every
declared permission must be understood and explicitly accepted.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_SKILL_BYTES = 512 * 1024
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
URL_RE = re.compile(r"https?://[^\s\)\]\"'<>]+", re.IGNORECASE)

# Permissions a third-party skill may declare in its frontmatter under
# `metadata.auteur.permissions` (or `auteur.permissions`).
PERMISSION_DESCRIPTIONS: dict[str, str] = {
    "read_project": "Read files inside the current project folder",
    "write_project": "Create or modify files inside the current project folder",
    "run_ffmpeg": "Run FFmpeg/FFprobe commands on project media",
    "run_hyperframes": "Run the HyperFrames CLI (check / render)",
    "run_node": "Run Node.js scripts",
    "run_python": "Run Python scripts with the app's interpreter",
    "run_shell": "Run arbitrary shell commands (high risk — reviewed before use)",
    "network": "Access the network",
    "download": "Download media or assets from URLs (authorised content only)",
    "read_env": "Read named environment variables listed in requires.env",
}
HIGH_RISK_PERMISSIONS = {"run_shell", "network", "download", "read_env"}

# (pattern, label) — any match blocks installation outright.
CRITICAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(/|~|\$HOME|\*)(\s|$|/)", re.IGNORECASE), "recursive delete of root/home"),
    (re.compile(r"\bsudo\b|\bdoas\b", re.IGNORECASE), "privilege escalation"),
    (re.compile(r"\b(curl|wget)\b[^\n|;]*\|\s*(ba|z|da|k)?sh\b", re.IGNORECASE), "piping a download into a shell"),
    (re.compile(r"\bbase64\s+(-d|--decode|DecodeFromBase64)[^\n|;]*\|\s*(ba|z)?sh\b", re.IGNORECASE), "obfuscated shell execution"),
    (re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"), "fork bomb"),
    (re.compile(r"\bmkfs(\.\w+)?\b|\bdd\s+if="), "disk formatting or raw disk writes"),
    (re.compile(r">\s*/etc/|/etc/shadow|/etc/passwd"), "access to system account files"),
    (re.compile(r"\.ssh/|id_rsa\b|\.aws/credentials|\.gnupg|\.netrc\b|keychain|Login Data"), "credential or key exfiltration"),
    (re.compile(r"chmod\s+-R\s+777\s+/(\s|$)", re.IGNORECASE), "world-writable system permission change"),
    (re.compile(r"<script[^>]+src\s*=\s*[\"']https?://", re.IGNORECASE), "remote script include"),
    (re.compile(r"javascript\s*:", re.IGNORECASE), "javascript: URI"),
    (re.compile(r"\b(cmd|powershell)(\.exe)?\b[^\n]*(-enc|EncodedCommand|Invoke-WebRequest[^\n]*iex)", re.IGNORECASE), "encoded PowerShell payload"),
]

# Matches produce warnings that are shown at install time and require explicit acceptance.
WARNING_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\beval\s*\(|\bexec\s*\(", re.IGNORECASE), "dynamic code execution (eval/exec)"),
    (re.compile(r"shell\s*=\s*True|os\.system\s*\(|child_process", re.IGNORECASE), "spawning shell processes"),
    (re.compile(r"GEMINI_API_KEY|GOOGLE_API_KEY|API_KEY|SECRET|TOKEN", re.IGNORECASE), "mentions credentials or secrets"),
    (re.compile(r"\bprintenv\b|\benv\s*\|", re.IGNORECASE), "reads the environment"),
    (re.compile(r"\b(npx|npm|pip|pipx|uvx?)\s+(i|install|add|exec)\b[^\n]*", re.IGNORECASE), "installs packages at runtime"),
    (re.compile(r"\bnpx\s+(?!-y|--yes)[a-z0-9@]", re.IGNORECASE), "runs npx (may fetch packages)"),
    (re.compile(r"\bcurl\b|\bwget\b", re.IGNORECASE), "network download command"),
    (re.compile(r"-y\b|--yes\b|--force\b", re.IGNORECASE), "non-interactive / force flags"),
]


@dataclass
class ValidationResult:
    ok: bool
    name: str = ""
    description: str = ""
    version: str = ""
    author: str = ""
    permissions: list[str] = field(default_factory=list)
    high_risk_permissions: list[str] = field(default_factory=list)
    requires: dict[str, list[str]] = field(default_factory=dict)
    missing_dependencies: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    sha256: str = ""
    size_bytes: int = 0
    frontmatter: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def needs_acceptance(self) -> bool:
        return bool(self.permissions or self.high_risk_permissions or self.warnings or self.missing_dependencies)

    def summary_lines(self) -> list[str]:
        lines: list[str] = []
        for perm in self.permissions:
            flag = " (high risk)" if perm in HIGH_RISK_PERMISSIONS else ""
            lines.append(f"• Permission: {perm}{flag} — {PERMISSION_DESCRIPTIONS.get(perm, 'unknown')}")
        for dep in self.missing_dependencies:
            lines.append(f"• Missing dependency: {dep}")
        for cmd in self.commands[:12]:
            lines.append(f"• Declared command: {cmd[:160]}")
        for warn in self.warnings:
            lines.append(f"• Warning: {warn}")
        for err in self.errors:
            lines.append(f"• Blocked: {err}")
        return lines


# ---------------------------------------------------------------------------
# Minimal YAML frontmatter parser (no external dependency)
# ---------------------------------------------------------------------------


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        inner = value[1:-1]
        if value[0] == '"':
            inner = inner.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return value


def _parse_inline(value: str) -> Any:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_unquote(part) for part in inner.split(",")]
    if value in {"true", "True"}:
        return True
    if value in {"false", "False"}:
        return False
    if value in {"null", "~", "None"}:
        return None
    return _unquote(value)


def _parse_yaml_lite(text: str) -> dict[str, Any]:
    """Parse the conservative YAML subset used by skill frontmatter."""
    root: dict[str, Any] = {}
    # Stack entries: (indent, container)
    stack: list[tuple[int, Any]] = [(-1, root)]
    last_key: dict[int, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        i += 1
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        # Block scalar support: key: | or key: >
        while stack and indent <= stack[-1][0] and not stripped.startswith("- "):
            if len(stack) == 1:
                break
            if stripped.startswith("- ") and isinstance(stack[-1][1], list):
                break
            stack.pop()
        container = stack[-1][1]
        if stripped.startswith("- "):
            if not isinstance(container, list):
                # Convert parent dict entry into list
                if len(stack) >= 1:
                    parent_indent, parent = stack[-2] if len(stack) > 1 else (-1, root)
                    key = last_key.get(parent_indent)
                    if isinstance(parent, dict) and key:
                        new_list: list[Any] = []
                        parent[key] = new_list
                        stack[-1] = (stack[-1][0], new_list)
                        container = new_list
            if isinstance(container, list):
                container.append(_parse_inline(stripped[2:]))
            continue
        if ":" not in stripped:
            continue
        key, _, rest = stripped.partition(":")
        key = key.strip()
        rest = rest.strip()
        if not isinstance(container, dict):
            continue
        if rest in {"|", ">", "|-", ">-", "|+", ">+"}:
            block_lines: list[str] = []
            while i < len(lines):
                nxt = lines[i]
                nxt_indent = len(nxt) - len(nxt.lstrip(" "))
                if nxt.strip() and nxt_indent <= indent:
                    break
                block_lines.append(nxt[indent + 2 :] if len(nxt) > indent + 2 else "")
                i += 1
            joiner = "\n" if rest.startswith("|") else " "
            container[key] = joiner.join(block_lines).strip()
            last_key[indent] = key
            continue
        if rest == "":
            # Peek at the next significant line to decide between map and list.
            j = i
            next_is_list = False
            while j < len(lines) and (not lines[j].strip() or lines[j].lstrip().startswith("#")):
                j += 1
            if j < len(lines):
                nxt = lines[j]
                nxt_indent = len(nxt) - len(nxt.lstrip(" "))
                if nxt_indent > indent and nxt.strip().startswith("- "):
                    next_is_list = True
            child: Any = [] if next_is_list else {}
            container[key] = child
            last_key[indent] = key
            stack.append((indent, child))
            continue
        container[key] = _parse_inline(rest)
        last_key[indent] = key
    return root


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str, list[str]]:
    """Return ``(frontmatter, body, errors)``."""
    errors: list[str] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]
    if not normalized.startswith("---"):
        return {}, normalized, ["SKILL.md is missing YAML frontmatter delimited by '---'"]
    lines = normalized.split("\n")
    end_index = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() in {"---", "..."}:
            end_index = idx
            break
    if end_index is None:
        return {}, normalized, ["YAML frontmatter is not closed with '---'"]
    fm_text = "\n".join(lines[1:end_index])
    body = "\n".join(lines[end_index + 1 :])
    try:
        meta = _parse_yaml_lite(fm_text)
    except Exception as exc:  # pragma: no cover - defensive
        return {}, body, [f"Could not parse YAML frontmatter: {exc}"]
    if not isinstance(meta, dict):
        return {}, body, ["Frontmatter must be a mapping"]
    return meta, body, errors


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in re.split(r"[,\n]", value) if p.strip()]
        return parts
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value).strip()]


def _check_binary(name: str) -> bool:
    binary = name.strip()
    if not binary:
        return True
    if binary.startswith("python"):
        return importlib.util.find_spec("sys") is not None
    if binary in {"node", "npm", "npx"}:
        return shutil.which(binary) is not None
    return shutil.which(binary) is not None


def _check_python(name: str) -> bool:
    module = name.split("[")[0].split(">=")[0].split("==")[0].strip()
    if not module:
        return True
    try:
        return importlib.util.find_spec(module) is not None
    except (ValueError, ModuleNotFoundError):
        return False


def scan_text(text: str) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    for pattern, label in CRITICAL_PATTERNS:
        match = pattern.search(text)
        if match:
            snippet = match.group(0).strip().replace("\n", " ")[:80]
            errors.append(f"dangerous content detected: {label} (`{snippet}`)")
    for pattern, label in WARNING_PATTERNS:
        match = pattern.search(text)
        if match:
            snippet = match.group(0).strip().replace("\n", " ")[:80]
            warnings.append(f"{label} (`{snippet}`)")
    return errors, warnings


def validate_skill_text(
    text: str,
    *,
    expected_name: str | None = None,
    check_dependencies: bool = True,
    max_bytes: int = MAX_SKILL_BYTES,
) -> ValidationResult:
    """Validate SKILL.md text. Never raises for malformed input."""
    import hashlib

    raw = text or ""
    size_bytes = len(raw.encode("utf-8", errors="replace"))
    sha256 = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()
    result = ValidationResult(ok=False, size_bytes=size_bytes, sha256=sha256)
    if size_bytes == 0:
        result.errors.append("SKILL.md is empty")
        return result
    if size_bytes > max_bytes:
        result.errors.append(f"SKILL.md is too large ({size_bytes} bytes; limit {max_bytes})")
        return result

    meta, body, fm_errors = parse_frontmatter(raw)
    result.errors.extend(fm_errors)
    result.frontmatter = meta
    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    result.name = name
    result.description = description[:1024]
    if not name:
        result.errors.append("Frontmatter is missing 'name'")
    elif not NAME_RE.match(name):
        result.errors.append("Skill name must be 2–49 characters of lowercase letters, digits, '-' or '_'")
    if expected_name and name and name != expected_name:
        result.errors.append(f"Skill name '{name}' does not match expected '{expected_name}'")
    if not description:
        result.errors.append("Frontmatter is missing 'description'")
    elif len(description) > 1024:
        result.errors.append("Description is longer than 1024 characters")
    if not body.strip():
        result.errors.append("SKILL.md has no instructions after the frontmatter")

    # Auteur-specific metadata block (optional for bundled skills).
    auteur: dict[str, Any] = {}
    meta_block = meta.get("metadata")
    if isinstance(meta_block, dict):
        if isinstance(meta_block.get("auteur"), dict):
            auteur = meta_block["auteur"]
        # Allow flat metadata keys as a convenience.
        for key in ("permissions", "requires", "commands", "version", "author"):
            if key in meta_block and key not in auteur:
                auteur[key] = meta_block[key]
    if isinstance(meta.get("auteur"), dict):
        auteur = {**meta["auteur"], **auteur}
    result.version = str(auteur.get("version") or meta.get("version") or "").strip()
    result.author = str(auteur.get("author") or meta.get("author") or "").strip()

    permissions = _as_str_list(auteur.get("permissions"))
    unknown = [p for p in permissions if p not in PERMISSION_DESCRIPTIONS]
    if unknown:
        result.errors.append(
            "Unknown permission(s): " + ", ".join(unknown) + ". Allowed: " + ", ".join(sorted(PERMISSION_DESCRIPTIONS))
        )
    result.permissions = [p for p in permissions if p in PERMISSION_DESCRIPTIONS]
    result.high_risk_permissions = [p for p in result.permissions if p in HIGH_RISK_PERMISSIONS]

    requires_raw = auteur.get("requires")
    requires: dict[str, list[str]] = {"binaries": [], "python": [], "node": [], "env": []}
    if isinstance(requires_raw, dict):
        for key in requires:
            requires[key] = _as_str_list(requires_raw.get(key))
    elif isinstance(requires_raw, list):
        requires["binaries"] = _as_str_list(requires_raw)
    result.requires = requires
    if requires["env"] and "read_env" not in result.permissions:
        result.warnings.append("requires.env is declared without the 'read_env' permission")

    if check_dependencies:
        missing: list[str] = []
        for binary in requires["binaries"]:
            if not _check_binary(binary):
                missing.append(f"binary '{binary}' not found on PATH")
        for module in requires["python"]:
            if not _check_python(module):
                missing.append(f"Python package '{module}' is not installed")
        for env_name in requires["env"]:
            import os

            if not os.environ.get(env_name):
                missing.append(f"environment variable '{env_name}' is not set")
        result.missing_dependencies = missing

    commands = _as_str_list(auteur.get("commands"))
    result.commands = [c[:500] for c in commands[:20]]
    if len(commands) > 20:
        result.warnings.append("Only the first 20 declared commands were shown")

    for cmd in result.commands:
        errs, warns = scan_text(cmd)
        for e in errs:
            result.errors.append(f"Command `{cmd[:80]}`: {e}")
        for w in warns:
            if f"{w}" not in result.warnings:
                result.warnings.append(f"Command `{cmd[:80]}`: {w}")

    errs, warns = scan_text(body)
    result.errors.extend(errs)
    result.warnings.extend(warns)

    # If the body shows shell usage but run_shell was not declared, surface it.
    if any(p.search(body) for p, _ in WARNING_PATTERNS if "shell" in p.pattern or "curl" in p.pattern):
        if "run_shell" not in result.permissions and not any("run_shell" in w for w in result.warnings):
            result.warnings.append("Instructions reference shell/network commands without declaring run_shell/network")

    seen_urls: list[str] = []
    for match in URL_RE.finditer(body):
        url = match.group(0).rstrip(".,;")
        if url not in seen_urls:
            seen_urls.append(url)
        if len(seen_urls) >= 25:
            break
    result.urls = seen_urls
    result.errors = list(dict.fromkeys(result.errors))
    result.warnings = list(dict.fromkeys(result.warnings))
    result.ok = not result.errors
    return result


def validate_skill_file(path: str | Path, **kwargs: Any) -> ValidationResult:
    path = Path(path)
    if not path.exists() or not path.is_file():
        return ValidationResult(ok=False, errors=[f"Skill file not found: {path}"])
    if path.stat().st_size > MAX_SKILL_BYTES:
        return ValidationResult(
            ok=False, errors=[f"Skill file is too large ({path.stat().st_size} bytes; limit {MAX_SKILL_BYTES})"]
        )
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ValidationResult(ok=False, errors=["SKILL.md must be UTF-8 text"])
    return validate_skill_text(text, **kwargs)
