"""HyperFrames engine integration and master-composition generation."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..cancellation import CancellationToken
from ..config import get_paths
from ..logging_setup import get_logger
from ..project import timeline_duration
from ..utils import atomic_write_json, atomic_write_text, resolve_inside
from .ffmpeg import run_process
from .subtitles import CAPTION_STYLE_SPECS, group_transcript

log = get_logger("hyperframes")

RenderProgress = Callable[[float, str], None]
PINNED_VERSION = "0.10.46"
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class HyperFramesError(RuntimeError):
    pass


def _parse_json_output(text: str) -> dict[str, Any]:
    """Extract the first valid JSON object from CLI output that may contain log lines."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise HyperFramesError("Command did not return JSON output")


def _clean_accent(value: str | None) -> str:
    return value if value and HEX_RE.match(value) else "#4C8DFF"


class HyperFramesEngine:
    """Thin, cancellable wrapper around the real HyperFrames CLI."""

    def __init__(self, cache_dir: str | Path | None = None, node_bin: str | None = None) -> None:
        paths = get_paths()
        self.cache_dir = Path(cache_dir or paths.hyperframes_cache)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.cache_dir, 0o700)
        except OSError:
            pass
        self.node_bin = node_bin or os.environ.get("AUTEUR_NODE") or shutil.which("node") or "node"

    # -- discovery -----------------------------------------------------
    def command(self) -> list[str] | None:
        env_bin = os.environ.get("HYPERFRAMES_BIN") or os.environ.get("AUTEUR_HYPERFRAMES_BIN")
        if env_bin:
            path = Path(env_bin).expanduser()
            if path.exists():
                if path.suffix.lower() in {".mjs", ".js", ".cjs"}:
                    return [self.node_bin, str(path)]
                if os.name == "nt" and path.suffix.lower() in {".cmd", ".bat"}:
                    return ["cmd", "/c", str(path)]
                return [str(path)]
            found = shutil.which(env_bin)
            if found:
                return [found]
        # Repository-local install (npm install in the source checkout).
        repo_root = Path(__file__).resolve().parents[3]
        for candidate in (
            repo_root / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
            Path.cwd() / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
        ):
            if candidate.exists():
                return [self.node_bin, str(candidate)]
        found = shutil.which("hyperframes")
        if found:
            if found.lower().endswith((".cmd", ".bat")):
                return ["cmd", "/c", found]
            return [found]
        npx = shutil.which("npx")
        if npx:
            return [npx, "--no-install", "hyperframes"]
        return None

    def is_available(self) -> bool:
        return self.command() is not None and bool(shutil.which(self.node_bin) or Path(self.node_bin).exists())

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.setdefault("HYPERFRAMES_CACHE_DIR", str(self.cache_dir))
        env["NO_COLOR"] = "1"
        env["FORCE_COLOR"] = "0"
        return env

    async def version(self, token: CancellationToken | None = None) -> str | None:
        cmd = self.command()
        if not cmd:
            return None
        try:
            result = await run_process([*cmd, "--version"], token=token, timeout=30, env=self._env())
            if result.returncode == 0:
                match = re.search(r"(\d+\.\d+\.\d+)", result.stdout + "\n" + result.stderr)
                return match.group(1) if match else result.stdout.strip()
        except Exception as exc:
            log.debug("hyperframes version check failed: %s", exc)
        return None

    async def doctor(self, token: CancellationToken | None = None) -> dict[str, Any]:
        cmd = self.command()
        if not cmd:
            return {"ok": False, "available": False, "error": "HyperFrames CLI not found (set HYPERFRAMES_BIN or run npm install)."}
        try:
            result = await run_process([*cmd, "doctor", "--json"], token=token, timeout=45, env=self._env())
            data = _parse_json_output(result.stdout + "\n" + result.stderr)
            data["available"] = True
            data["version"] = await self.version(token=token)
            return data
        except Exception as exc:
            return {"ok": False, "available": False, "error": str(exc)}

    async def ensure_chrome(self, token: CancellationToken | None = None) -> dict[str, Any]:
        cmd = self.command()
        if not cmd:
            raise HyperFramesError("HyperFrames CLI not found")
        result = await run_process([*cmd, "browser", "ensure"], token=token, timeout=600, env=self._env())
        return {
            "ok": result.returncode == 0,
            "stdout": result.stdout[-2000:],
            "stderr": result.stderr[-2000:],
        }

    async def check(
        self,
        project_dir: str | Path,
        *,
        token: CancellationToken | None = None,
        timeout: float = 240,
    ) -> dict[str, Any]:
        cmd = self.command()
        if not cmd:
            return {"ok": False, "available": False, "error": "HyperFrames CLI not found"}
        try:
            result = await run_process(
                [*cmd, "check", "--json", str(project_dir)],
                token=token,
                timeout=timeout,
                env=self._env(),
            )
            raw = _parse_json_output(result.stdout + "\n" + result.stderr)
            raw.setdefault("ok", False)
            raw["returncode"] = result.returncode
            raw["available"] = True
            return raw
        except Exception as exc:
            return {"ok": False, "available": True, "error": str(exc)}

    async def render(
        self,
        project_dir: str | Path,
        output: str | Path,
        *,
        quality: str = "delivery",
        fps: int = 30,
        token: CancellationToken | None = None,
        on_progress: RenderProgress | None = None,
        workers: str | int | None = None,
        allow_retry_chrome: bool = True,
    ) -> dict[str, Any]:
        cmd = self.command()
        if not cmd:
            raise HyperFramesError("HyperFrames CLI not found. Install it with `npm install` or `npm install -g hyperframes@0.10.46`.")
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        quality = quality if quality in {"draft", "looks", "delivery"} else "delivery"
        args = [
            *cmd,
            "render",
            str(project_dir),
            "-o",
            str(output),
            "--quality",
            quality,
            "--fps",
            str(int(fps)),
            "--strict",
            "--no-best-effort",
        ]
        if workers:
            args += ["--workers", str(workers)]

        percent_re = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
        frame_re = re.compile(r"(?:frame|Rendering)\s+(\d+)\s*/\s*(\d+)", re.IGNORECASE)
        state = {"last": -1.0}

        def _emit(pct: float, msg: str) -> None:
            pct = max(0.0, min(99.0, pct))
            if pct - state["last"] >= 0.5 or pct >= 99:
                state["last"] = pct
                if on_progress:
                    try:
                        on_progress(pct, msg)
                    except Exception:
                        pass

        def _scan(line: str) -> None:
            clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip()
            if not clean:
                return
            m = frame_re.search(clean)
            if m and int(m.group(2)) > 0:
                _emit(int(m.group(1)) / int(m.group(2)) * 100.0, clean[:120])
                return
            m = percent_re.search(clean)
            if m:
                _emit(float(m.group(1)), clean[:120])

        def _out(line: str) -> None:
            _scan(line)

        def _err(line: str) -> None:
            _scan(line)

        if on_progress:
            on_progress(0.5, "Starting HyperFrames render")
        result = await run_process(
            args,
            token=token,
            timeout=None,
            env=self._env(),
            on_stdout_line=_out,
            on_stderr_line=_err,
        )
        combined = (result.stdout + "\n" + result.stderr)
        if result.returncode != 0 and allow_retry_chrome and _looks_like_missing_chrome(combined):
            log.info("Chrome missing for HyperFrames; installing headless browser")
            if on_progress:
                on_progress(1.0, "Installing Chromium runtime for HyperFrames")
            await self.ensure_chrome(token=token)
            return await self.render(
                project_dir,
                output,
                quality=quality,
                fps=fps,
                token=token,
                on_progress=on_progress,
                workers=workers,
                allow_retry_chrome=False,
            )
        if result.returncode != 0 or not output.exists() or output.stat().st_size == 0:
            tail = _friendly_tail(combined)
            raise HyperFramesError(f"HyperFrames render failed: {tail}")
        if on_progress:
            on_progress(100.0, "HyperFrames render complete")
        return {"returncode": 0, "stdout": result.stdout, "stderr": result.stderr, "args": args}


def _looks_like_missing_chrome(text: str) -> bool:
    lowered = text.lower()
    return any(
        phrase in lowered
        for phrase in (
            "chrome not found",
            "no chrome",
            "browser not available",
            "could not find chrome",
            "chrome executable",
            "browser ensure",
        )
    )


def _friendly_tail(text: str) -> str:
    clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    interesting = [ln for ln in lines if any(k in ln.lower() for k in ("error", "fix:", "fail", "missing", "refused"))]
    chosen = interesting[-3:] if interesting else lines[-4:]
    return " | ".join(chosen)[:900] or "unknown error"


# ---------------------------------------------------------------------------
# Master composition generation
# ---------------------------------------------------------------------------


def _js_str(value: str) -> str:
    return json.dumps(value)


def _position_css(position: str, width: int, height: int) -> str:
    margin_x = int(round(width * 0.06))
    margin_y = int(round(height * 0.055))
    parts: list[str] = []
    x = "center"
    y = "center"
    if "left" in position:
        x = "left"
    elif "right" in position:
        x = "right"
    if "top" in position:
        y = "top"
    elif "bottom" in position:
        y = "bottom"
    if x == "left":
        parts.append(f"left:{margin_x}px")
    elif x == "right":
        parts.append(f"right:{margin_x}px")
    else:
        parts.append("left:50%")
    if y == "top":
        parts.append(f"top:{margin_y}px")
    elif y == "bottom":
        parts.append(f"bottom:{int(round(height * 0.09))}px")
    else:
        parts.append("top:50%")
    transforms = []
    if x == "center":
        transforms.append("translateX(-50%)")
    if y == "center":
        transforms.append("translateY(-50%)")
    if transforms:
        parts.append("transform:" + " ".join(transforms))
    return ";".join(parts)


def _overlay_css(overlay: dict[str, Any], width: int, height: int) -> str:
    x = str(overlay.get("x", "right"))
    y = str(overlay.get("y", "top"))
    margin_x = int(round(width * 0.05))
    margin_y = int(round(height * 0.055))
    parts = []
    if x == "left":
        parts.append(f"left:{margin_x}px")
    elif x == "center":
        parts.append("left:50%")
    else:
        parts.append(f"right:{margin_x}px")
    if y == "top":
        parts.append(f"top:{margin_y}px")
    elif y == "bottom":
        parts.append(f"bottom:{int(round(height * 0.08))}px")
    else:
        parts.append("top:50%")
    transforms = []
    if x == "center":
        transforms.append("translateX(-50%)")
    if y == "center":
        transforms.append("translateY(-50%)")
    if transforms:
        parts.append("transform:" + " ".join(transforms))
    parts.append(f"width:{int(round(width * float(overlay.get('width_ratio', 0.14) or 0.14)))}px")
    parts.append(f"opacity:{float(overlay.get('opacity', 1.0) if overlay.get('opacity') is not None else 1.0):.3f}")
    return ";".join(parts)


def _caption_style_css(style: str, height: int, accent: str) -> tuple[str, int]:
    spec = CAPTION_STYLE_SPECS.get(style, CAPTION_STYLE_SPECS["glass"])
    font_px = max(18, int(round(height * spec["size_ratio"])))
    font = spec["font"]
    weight = 700 if spec["bold"] else 500
    italic = "italic" if spec["italic"] else "normal"
    transform = "uppercase" if spec["uppercase"] else "none"
    letter = f"{spec['letter_spacing']}px"
    rules = [
        f"font-family:'{font}',sans-serif",
        f"font-size:{font_px}px",
        f"font-weight:{weight}",
        f"font-style:{italic}",
        f"text-transform:{transform}",
        f"letter-spacing:{letter}",
        f"color:{spec['primary']}",
    ]
    # Every caption style carries a dark backing so white text stays legible
    # (WCAG AA) over arbitrary footage, including bright frames.
    if style == "glass":
        rules += [
            "background:rgba(8,10,14,0.74)",
            "border:1px solid rgba(255,255,255,0.16)",
            f"border-radius:{int(round(font_px * 0.42))}px",
            f"padding:{int(round(font_px * 0.34))}px {int(round(font_px * 0.68))}px",
            "backdrop-filter:blur(22px) saturate(140%)",
            "-webkit-backdrop-filter:blur(22px) saturate(140%)",
            "box-shadow:0 18px 50px rgba(0,0,0,0.36), inset 0 1px 0 rgba(255,255,255,0.14)",
            f"border-bottom:2px solid {accent}",
            "line-height:1.22",
        ]
    elif style == "minimal":
        rules += [
            "background:rgba(6,8,12,0.58)",
            "backdrop-filter:blur(10px)",
            "-webkit-backdrop-filter:blur(10px)",
            f"border-radius:{max(6, int(round(font_px * 0.22)))}px",
            f"padding:{int(round(font_px * 0.22))}px {int(round(font_px * 0.5))}px",
            "text-shadow:0 1px 2px rgba(0,0,0,0.55)",
            "line-height:1.25",
        ]
    elif style == "bold":
        rules += [
            "background:rgba(6,7,10,0.80)",
            f"border-radius:{max(5, int(round(font_px * 0.12)))}px",
            f"padding:{int(round(font_px * 0.16))}px {int(round(font_px * 0.44))}px",
            f"-webkit-text-stroke:{max(2, int(round(font_px * 0.05)))}px #050608",
            "paint-order:stroke fill",
            "line-height:1.08",
        ]
    else:  # editorial
        rules += [
            "background:rgba(8,9,12,0.74)",
            "border-left:3px solid " + accent,
            f"border-radius:{max(6, int(round(font_px * 0.08)))}px",
            f"padding:{int(round(font_px * 0.22))}px {int(round(font_px * 0.5))}px",
            "backdrop-filter:blur(18px)",
            "-webkit-backdrop-filter:blur(18px)",
            "line-height:1.18",
        ]
    return ";".join(rules), font_px


def _graphic_fonts(style: str) -> tuple[str, str, str]:
    """Return (title family, weight, transform) for graphic styles."""
    if style == "editorial":
        return "'Instrument Serif',serif", "400", "none"
    if style == "bold":
        return "'Inter',sans-serif", "800", "uppercase"
    if style == "minimal":
        return "'Inter',sans-serif", "600", "none"
    if style == "glass":
        return "'Inter',sans-serif", "700", "none"
    return "'Inter',sans-serif", "700", "uppercase"  # cinematic


def _build_css(width: int, height: int, caption_style: str, accent: str) -> str:
    caption_rule, _ = _caption_style_css(caption_style, height, accent)
    vertical = height > width * 1.15
    title_center = int(round(height * (0.074 if vertical else 0.092)))
    title_lower = int(round(height * (0.040 if vertical else 0.044)))
    sub_center = int(round(height * (0.030 if vertical else 0.029)))
    sub_lower = int(round(height * 0.027))
    hpad = int(round(width * 0.08))
    bottom_safe = int(round(height * (0.18 if vertical else 0.11)))
    top_safe = int(round(height * 0.10))
    plate_bg = "rgba(8,10,14,0.74)"
    return f"""
@font-face {{ font-family:'Inter'; src:url('assets/fonts/InterVariable.ttf') format('truetype'); font-weight:100 900; font-style:normal; font-display:block; }}
@font-face {{ font-family:'Instrument Serif'; src:url('assets/fonts/InstrumentSerif-Regular.ttf') format('truetype'); font-weight:400; font-style:normal; font-display:block; }}
@font-face {{ font-family:'Instrument Serif'; src:url('assets/fonts/InstrumentSerif-Italic.ttf') format('truetype'); font-weight:400; font-style:italic; font-display:block; }}
* {{ margin:0; padding:0; box-sizing:border-box; }}
html, body {{ width:{width}px; height:{height}px; overflow:hidden; background:#07080A; font-family:'Inter',sans-serif; -webkit-font-smoothing:antialiased; }}
#root {{ position:relative; width:{width}px; height:{height}px; overflow:hidden; }}
.clip {{ position:absolute; }}
#base-video {{ left:0; top:0; width:{width}px; height:{height}px; object-fit:cover; z-index:0; }}
#graphics-host, #captions-host {{ position:absolute; inset:0; pointer-events:none; }}
#graphics-host {{ z-index:20; }}
#captions-host {{ z-index:60; }}
.overlay {{ z-index:20; }}
.overlay img {{ display:block; width:100%; height:auto; }}
.graphic {{ left:0; top:0; width:{width}px; height:{height}px; display:flex; z-index:30; }}
.graphic-inner {{ position:relative; z-index:1; display:flex; flex-direction:column; }}
.graphic-rule {{ display:block; background:{accent}; border-radius:2px; }}
.graphic-title {{ font-family:'Inter',sans-serif; font-weight:700; color:#F7F9FC; line-height:1.03; letter-spacing:-0.035em; text-wrap:balance; }}
.graphic-subtitle {{ font-family:'Inter',sans-serif; font-weight:500; color:rgba(240,244,252,0.92); letter-spacing:0.08em; text-transform:uppercase; line-height:1.4; }}
.pos-center {{ align-items:center; justify-content:center; text-align:center; padding:0 {hpad}px; }}
.pos-center::before {{ content:""; position:absolute; inset:0; z-index:0; background:radial-gradient(ellipse 66% 50% at 50% 50%, rgba(4,6,10,0.80) 0%, rgba(4,6,10,0.70) 46%, rgba(4,6,10,0.44) 70%, rgba(4,6,10,0.12) 88%, rgba(4,6,10,0) 100%); }}
.pos-center .graphic-inner {{ align-items:center; max-width:{int(width * 0.84)}px; gap:{int(round(height * 0.022))}px; }}
.pos-center .graphic-rule {{ width:{max(30, int(round(width * 0.042)))}px; height:{max(2, int(round(height * 0.0032)))}px; }}
.pos-center .graphic-title {{ font-size:{title_center}px; }}
.pos-center .graphic-subtitle {{ font-size:{sub_center}px; }}
.pos-lower-third {{ left:{hpad}px; right:{hpad}px; top:auto; bottom:{int(round(height * 0.17))}px; width:auto; height:auto; justify-content:flex-start; text-align:left; }}
.pos-lower-third .graphic-inner {{ max-width:{int(width * 0.64)}px; flex-direction:row; align-items:stretch; gap:{int(round(width * 0.02))}px; padding:{int(round(height * 0.026))}px {int(round(width * 0.026))}px; background:{plate_bg}; border:1px solid rgba(255,255,255,0.14); border-radius:{int(round(height * 0.014))}px; backdrop-filter:blur(24px) saturate(140%); -webkit-backdrop-filter:blur(24px) saturate(140%); box-shadow:0 24px 70px rgba(0,0,0,0.42), inset 0 1px 0 rgba(255,255,255,0.12); }}
.pos-lower-third .graphic-rule {{ width:{max(3, int(round(width * 0.003)))}px; flex:none; border-radius:3px; align-self:stretch; }}
.pos-lower-third .graphic-copy {{ display:flex; flex-direction:column; gap:{int(round(height * 0.008))}px; }}
.pos-lower-third .graphic-title {{ font-size:{title_lower}px; letter-spacing:-0.02em; }}
.pos-lower-third .graphic-subtitle {{ font-size:{sub_lower}px; }}
.pos-bottom-left {{ left:{hpad}px; bottom:{bottom_safe}px; top:auto; right:auto; width:{int(width * 0.72)}px; height:auto; justify-content:flex-start; text-align:left; }}
.pos-bottom-right {{ right:{hpad}px; bottom:{bottom_safe}px; top:auto; left:auto; width:{int(width * 0.72)}px; height:auto; justify-content:flex-end; text-align:right; }}
.pos-top-left {{ left:{hpad}px; top:{top_safe}px; bottom:auto; right:auto; width:{int(width * 0.72)}px; height:auto; justify-content:flex-start; text-align:left; }}
.pos-top-right {{ right:{hpad}px; top:{top_safe}px; bottom:auto; left:auto; width:{int(width * 0.72)}px; height:auto; justify-content:flex-end; text-align:right; }}
.pos-bottom-left .graphic-inner, .pos-bottom-right .graphic-inner, .pos-top-left .graphic-inner, .pos-top-right .graphic-inner {{ max-width:100%; gap:{int(round(height * 0.012))}px; padding:{int(round(height * 0.028))}px {int(round(width * 0.028))}px; background:{plate_bg}; border:1px solid rgba(255,255,255,0.13); border-radius:{int(round(height * 0.014))}px; backdrop-filter:blur(22px) saturate(140%); -webkit-backdrop-filter:blur(22px) saturate(140%); box-shadow:0 22px 60px rgba(0,0,0,0.4), inset 0 1px 0 rgba(255,255,255,0.12); }}
.pos-bottom-left .graphic-rule, .pos-bottom-right .graphic-rule, .pos-top-left .graphic-rule, .pos-top-right .graphic-rule {{ width:{max(28, int(round(width * 0.034)))}px; height:{max(2, int(round(height * 0.003)))}px; }}
.pos-bottom-left .graphic-title, .pos-bottom-right .graphic-title, .pos-top-left .graphic-title, .pos-top-right .graphic-title {{ font-size:{title_lower}px; letter-spacing:-0.025em; }}
.pos-bottom-left .graphic-subtitle, .pos-bottom-right .graphic-subtitle, .pos-top-left .graphic-subtitle, .pos-top-right .graphic-subtitle {{ font-size:{sub_lower}px; }}
.style-editorial .graphic-title {{ font-family:'Instrument Serif',serif; font-weight:400; letter-spacing:-0.01em; line-height:1.0; }}
.style-bold .graphic-title {{ font-weight:800; text-transform:uppercase; letter-spacing:-0.02em; }}
.style-minimal .graphic-title {{ font-weight:600; letter-spacing:-0.025em; }}
.style-glass.pos-center .graphic-inner {{ padding:{int(round(height * 0.042))}px {int(round(width * 0.048))}px; background:rgba(8,10,14,0.76); border:1px solid rgba(255,255,255,0.14); border-radius:{int(round(height * 0.026))}px; backdrop-filter:blur(26px) saturate(140%); -webkit-backdrop-filter:blur(26px) saturate(140%); box-shadow:0 30px 90px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.14); }}
.style-editorial.pos-center .graphic-inner {{ padding:{int(round(height * 0.04))}px {int(round(width * 0.05))}px; background:rgba(8,9,12,0.78); border-left:3px solid {accent}; border-radius:8px; backdrop-filter:blur(20px); -webkit-backdrop-filter:blur(20px); }}
.style-bold.pos-center .graphic-inner {{ padding:{int(round(height * 0.034))}px {int(round(width * 0.045))}px; background:rgba(6,7,10,0.78); border-radius:{int(round(height * 0.01))}px; }}
.style-bold.pos-center .graphic-rule {{ display:none; }}
.caption-group {{ left:0; width:{width}px; display:flex; justify-content:center; padding:0 {hpad}px; z-index:60; pointer-events:none; }}
.caption-group.cap-bottom {{ bottom:{bottom_safe}px; align-items:flex-end; }}
.caption-group.cap-top {{ top:{top_safe}px; align-items:flex-start; }}
.caption-group.cap-center {{ top:0; height:{height}px; align-items:center; }}
.caption-box {{ display:inline-block; max-width:100%; text-align:center; {caption_rule}; }}
.caption-word {{ display:inline-block; }}
""".strip()


def _graphic_markup(graphic: dict[str, Any]) -> str:
    gid = re.sub(r"[^a-zA-Z0-9_-]", "", str(graphic.get("id", "gfx")))
    kind = str(graphic.get("kind", "title"))
    position = str(graphic.get("position", "center"))
    if kind in {"lower_third", "quote"} and position == "center":
        position = "lower-third"
    style = str(graphic.get("style", "cinematic"))
    if style not in {"glass", "minimal", "editorial", "bold", "cinematic"}:
        style = "cinematic"
    start = float(graphic.get("start", 0.0))
    duration = float(graphic.get("duration", 3.0))
    title = html.escape(str(graphic.get("text") or "").strip())
    subtitle = html.escape(str(graphic.get("subtitle") or "").strip())
    title_html = f'<div class="graphic-title">{title}</div>' if title else ""
    sub_html = f'<div class="graphic-subtitle">{subtitle}</div>' if subtitle else ""
    accent_style = f' style="background:{_clean_accent(graphic.get("accent"))}"'
    inner = (
        f'<div class="graphic-rule"{accent_style}></div>'
        f'<div class="graphic-copy">{title_html}{sub_html}</div>'
    )
    return (
        f'<div id="{gid}" class="clip graphic pos-{position} style-{style}" '
        f'data-start="{start:.3f}" data-duration="{duration:.3f}" data-track-index="4">'
        f'<div class="graphic-inner">{inner}</div></div>'
    )


def generate_master_composition(
    project: dict[str, Any],
    build: Any,
    out_dir: str | Path,
    *,
    draft: bool = False,
) -> dict[str, Any]:
    """Write an editable HyperFrames master project wrapping the compiled base.

    ``build`` is a :class:`video_agent.media.timeline_builder.BuildResult`.
    Returns metadata including caption groups and layout info for QA.
    """
    out_dir = Path(out_dir)
    assets = out_dir / "assets"
    for sub in ("fonts", "vendor", "overlays"):
        (assets / sub).mkdir(parents=True, exist_ok=True)
    project_dir = Path(project["_dir"])
    width, height, fps = int(build.width), int(build.height), int(build.fps)
    total = float(build.total_duration)
    timeline = project.get("timeline", {})
    timeline_duration(project)  # ensure reflowed by caller earlier

    # Copy vendor libraries and bundled fonts into the self-contained project.
    vendor_src = Path(__file__).resolve().parents[1] / "resources" / "vendor" / "gsap.min.js"
    fonts_src = Path(__file__).resolve().parents[1] / "resources" / "fonts"
    if vendor_src.exists():
        shutil.copy2(vendor_src, assets / "vendor" / "gsap.min.js")
    for font_name in ("InterVariable.ttf", "InstrumentSerif-Regular.ttf", "InstrumentSerif-Italic.ttf"):
        if (fonts_src / font_name).exists():
            shutil.copy2(fonts_src / font_name, assets / "fonts" / font_name)
    shutil.copy2(Path(build.base_video), assets / "base.mp4")
    shutil.copy2(Path(build.mix_audio), assets / "mix.wav")

    # Copy logo / image overlays with safe names.
    overlay_markup: list[str] = []
    overlay_layout: list[dict[str, Any]] = []
    for index, overlay in enumerate(timeline.get("overlays", [])):
        rel = overlay.get("source")
        if not rel:
            continue
        src = resolve_inside(project_dir, rel)
        if not src.exists():
            raise HyperFramesError(f"Missing overlay asset: {rel}")
        ext = src.suffix.lower() or ".png"
        name = f"overlay_{index:02d}{ext}"
        shutil.copy2(src, assets / "overlays" / name)
        oid = re.sub(r"[^a-zA-Z0-9_-]", "", str(overlay.get("id", f"ov-{index}")))
        start = max(0.0, float(overlay.get("start", 0.0)))
        duration = float(overlay.get("duration", 1.0))
        if start >= total - 0.05:
            continue
        duration = min(duration, total - start)
        if duration <= 0.05:
            continue
        css = _overlay_css(overlay, width, height)
        overlay_markup.append(
            f'<div id="{oid}" class="clip overlay" data-start="{start:.3f}" data-duration="{duration:.3f}" '
            f'data-track-index="{2 + index}" style="{css}"><img src="assets/overlays/{name}" alt=""/></div>'
        )
        overlay_layout.append({"id": oid, "start": start, "duration": duration, "css": css})

    animation_lines: list[str] = []
    graphics_markup: list[str] = []
    graphics_layout: list[dict[str, Any]] = []
    for index, graphic in enumerate(timeline.get("graphics", [])):
        start = max(0.0, float(graphic.get("start", 0.0)))
        duration = float(graphic.get("duration", 0.0))
        if start >= total - 0.12:
            continue
        duration = min(duration, total - start)
        if duration <= 0.1:
            continue
        gfx = dict(graphic)
        gfx["start"] = start
        gfx["duration"] = duration
        if not gfx.get("id"):
            gfx["id"] = f"gfx-{index}"
        markup = _graphic_markup(gfx)
        graphics_markup.append(markup)
        gid = gfx["id"]
        sel = f"#{gid}"
        end = start + duration
        is_closing = end >= total - 0.15
        in_d = min(0.55, max(0.12, duration * 0.3))
        out_d = min(0.32, max(0.08, duration * 0.18))
        out_start = max(start + in_d + 0.02, end - out_d - 0.02)
        if out_start >= end - 0.02:
            out_start = max(start + 0.02, end - 0.05)
        animation_lines += [
            f'tl.fromTo("{sel} .graphic-rule", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {in_d * 0.8:.3f}, ease: "power3.out" }}, {start + 0.06:.3f});',
            f'tl.fromTo("{sel} .graphic-title", {{ opacity: 0, y: {max(16, int(height * 0.032))} }}, {{ opacity: 1, y: 0, duration: {in_d:.3f}, ease: "power3.out" }}, {start + 0.12:.3f});',
        ]
        if gfx.get("subtitle"):
            animation_lines.append(
                f'tl.fromTo("{sel} .graphic-subtitle", {{ opacity: 0, y: {max(8, int(height * 0.014))} }}, {{ opacity: 1, y: 0, duration: {in_d * 0.85:.3f}, ease: "power2.out" }}, {start + 0.12 + in_d * 0.35:.3f});'
            )
        if not is_closing:
            animation_lines.append(
                f'tl.to("{sel} .graphic-inner", {{ opacity: 0, y: {-max(8, int(height * 0.014))}, duration: {out_d:.3f}, ease: "power2.in" }}, {out_start:.3f});'
            )
        graphics_layout.append(
            {
                "id": gid,
                "kind": gfx.get("kind", "title"),
                "position": gfx.get("position", "center"),
                "start": start,
                "duration": duration,
            }
        )

    # Captions are generated from the configured transcript.
    captions = timeline.get("captions") or {}
    captions_enabled = bool(captions.get("enabled")) and bool(captions.get("transcript"))
    caption_groups: list[dict[str, Any]] = []
    transcript_data: dict[str, Any] | None = None
    if captions_enabled:
        rel = captions.get("transcript")
        tpath = resolve_inside(project_dir, rel) if rel else None
        if tpath and tpath.exists():
            try:
                transcript_data = json.loads(tpath.read_text(encoding="utf-8"))
            except Exception:
                transcript_data = None
        if transcript_data:
            caption_groups = group_transcript(
                transcript_data,
                max_words=int(captions.get("max_words", 5) or 5),
                max_chars=34 if width <= 1200 else 42,
            )
            # Trim captions to the programme duration.
            trimmed = []
            for group in caption_groups:
                if group["start"] >= total - 0.05:
                    continue
                end = min(group["end"], total)
                if end - group["start"] < 0.08:
                    continue
                g = dict(group)
                g["end"] = round(end, 3)
                trimmed.append(g)
            caption_groups = trimmed
        else:
            captions_enabled = False

    caption_style = str(captions.get("style", "glass"))
    if caption_style not in CAPTION_STYLE_SPECS:
        caption_style = "glass"
    accent = _clean_accent(captions.get("accent"))
    caption_position = str(captions.get("position", "bottom"))
    if caption_position not in {"bottom", "top", "center"}:
        caption_position = "bottom"
    caption_upper = bool(captions.get("uppercase", True))

    caption_markup: list[str] = []
    for index, group in enumerate(caption_groups):
        start = float(group["start"])
        end = float(group["end"])
        duration = max(0.1, end - start)
        words = group.get("words") or [{"word": w} for w in group["text"].split()]
        display_text = group["text"].upper() if caption_upper and caption_style != "editorial" else group["text"]
        display_words = display_text.split()
        if len(display_words) == len(words):
            word_spans = []
            for wi, word in enumerate(display_words):
                word_spans.append(f'<span id="cap-{index}-w-{wi}" class="caption-word">{html.escape(word)}</span>')
            inner_html = " ".join(word_spans)
        else:
            inner_html = html.escape(display_text)
        caption_markup.append(
            f'<div id="cap-{index}" class="clip caption-group cap-{caption_position}" '
            f'data-start="{start:.3f}" data-duration="{duration:.3f}" data-track-index="5">'
            f'<div class="caption-box caption-{caption_style}">{inner_html}</div></div>'
        )
        in_d = min(0.2, max(0.06, duration * 0.3))
        out_d = min(0.11, max(0.04, duration * 0.2))
        out_start = max(start + in_d + 0.01, end - out_d - 0.015)
        if out_start > end - 0.04:
            out_start = max(start + 0.01, end - 0.04)
        animation_lines.append(
            f'tl.fromTo("#cap-{index} .caption-box", {{ opacity: 0, y: {max(10, int(height * 0.018))}, scale: 0.97 }}, {{ opacity: 1, y: 0, scale: 1, duration: {in_d:.3f}, ease: "power3.out" }}, {start + 0.005:.3f});'
        )
        if len(display_words) == len(words) and len(display_words) > 1 and len(display_words) <= 8:
            stagger = min(0.045, max(0.012, (in_d * 0.75) / max(1, len(display_words))))
            animation_lines.append(
                f'tl.fromTo("#cap-{index} .caption-word", {{ opacity: 0.25, y: {max(3, int(height * 0.006))} }}, {{ opacity: 1, y: 0, duration: {min(0.16, in_d):.3f}, stagger: {stagger:.3f}, ease: "power2.out" }}, {start + 0.03:.3f});'
            )
        animation_lines.append(
            f'tl.to("#cap-{index} .caption-box", {{ opacity: 0, y: {-max(5, int(height * 0.008))}, duration: {out_d:.3f}, ease: "power1.in" }}, {out_start:.3f});'
        )

    css = _build_css(width, height, caption_style, accent)
    graphics_html = "\n      ".join([*overlay_markup, *graphics_markup])
    captions_html = "\n      ".join(caption_markup)
    animations_js = "\n      ".join(animation_lines)
    html_doc = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={width}, height={height}" />
    <title>{html.escape(str(project.get('name', 'Auteur Project')))} — Auteur master</title>
    <script src="assets/vendor/gsap.min.js"></script>
    <style>
{css}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total:.3f}" data-width="{width}" data-height="{height}" data-fps="{fps}">
      <video id="base-video" class="clip" data-start="0" data-duration="{total:.3f}" data-track-index="0" src="assets/base.mp4" muted playsinline></video>
      <audio id="mix-audio" data-start="0" data-duration="{total:.3f}" data-track-index="1" src="assets/mix.wav" data-volume="1"></audio>
      <div id="graphics-host" data-track-kind="graphics">
      {graphics_html}
      </div>
      <div id="captions-host" data-track-kind="captions">
      {captions_html}
      </div>
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      {animations_js}
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""
    atomic_write_text(out_dir / "index.html", html_doc)
    atomic_write_json(
        out_dir / "hyperframes.json",
        {
            "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
            "paths": {
                "blocks": "compositions",
                "components": "compositions/components",
                "assets": "assets",
            },
            "media": {"autoProxy": False},
        },
    )
    atomic_write_json(
        out_dir / "auteur.json",
        {
            "generated_by": "Auteur",
            "draft": draft,
            "width": width,
            "height": height,
            "fps": fps,
            "duration": total,
            "project_name": project.get("name"),
        },
    )
    bottom_safe = int(round(height * (0.18 if height > width * 1.15 else 0.11)))
    top_safe = int(round(height * 0.10))
    layout = {
        "canvas": {"width": width, "height": height, "fps": fps, "duration": total},
        "captions": {
            "enabled": captions_enabled,
            "style": caption_style,
            "position": caption_position,
            "count": len(caption_groups),
            "safe_margin_bottom_px": bottom_safe,
            "safe_margin_top_px": top_safe,
            "title_safe": {
                "left": int(round(width * 0.10)),
                "right": int(round(width * 0.10)),
                "top": top_safe,
                "bottom": int(round(height * 0.10)),
            },
            "groups": [{"index": g["index"], "start": g["start"], "end": g["end"], "text": g["text"]} for g in caption_groups],
        },
        "overlays": overlay_layout,
        "graphics": graphics_layout,
    }
    atomic_write_json(out_dir / "layout.json", layout)
    return {
        "composition_dir": str(out_dir),
        "index": str(out_dir / "index.html"),
        "layout": layout,
        "caption_groups": caption_groups,
        "captions_enabled": captions_enabled,
        "width": width,
        "height": height,
        "fps": fps,
        "duration": total,
    }


def generate_preview_only_composition(
    project: dict[str, Any],
    *,
    text: str = "Auteur",
    out_dir: str | Path | None = None,
) -> Path:
    """Create a tiny standalone HyperFrames motion-graphic composition."""
    paths = get_paths()
    out = Path(out_dir) if out_dir else paths.cache_dir / "compositions" / f"graphic-{int(time.time())}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
    (out / "assets" / "fonts").mkdir(parents=True, exist_ok=True)
    vendor_src = Path(__file__).resolve().parents[1] / "resources" / "vendor" / "gsap.min.js"
    fonts_src = Path(__file__).resolve().parents[1] / "resources" / "fonts"
    if vendor_src.exists():
        shutil.copy2(vendor_src, out / "assets" / "vendor" / "gsap.min.js")
    for f in ("InterVariable.ttf", "InstrumentSerif-Regular.ttf"):
        if (fonts_src / f).exists():
            shutil.copy2(fonts_src / f, out / "assets" / "fonts" / f)
    escaped = html.escape(text)
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="UTF-8"/><meta name="viewport" content="width=1280, height=720"/>
<script src="assets/vendor/gsap.min.js"></script>
<style>
@font-face {{ font-family:'Inter'; src:url('assets/fonts/InterVariable.ttf') format('truetype'); font-weight:100 900; font-display:block; }}
* {{ margin:0; padding:0; box-sizing:border-box; }}
html, body {{ width:1280px; height:720px; overflow:hidden; background:#07080A; font-family:'Inter',sans-serif; }}
#root {{ position:relative; width:1280px; height:720px; display:flex; align-items:center; justify-content:center; background:radial-gradient(circle at 30% 20%, #101827 0%, #07080A 62%); }}
#title {{ position:relative; font-size:96px; font-weight:700; letter-spacing:-0.04em; color:#F7F9FC; }}
#rule {{ position:absolute; left:50%; top:58%; width:96px; height:4px; margin-left:-48px; background:#4C8DFF; border-radius:2px; }}
</style></head>
<body><div id="root" data-composition-id="main" data-start="0" data-duration="2" data-width="1280" data-height="720" data-fps="30">
<div id="title" class="clip" data-start="0" data-duration="2" data-track-index="0">{escaped}</div>
</div><script>
const tl = gsap.timeline({{ paused: true }});
tl.fromTo("#title", {{ opacity: 0, y: 36 }}, {{ opacity: 1, y: 0, duration: 0.6, ease: "power3.out" }}, 0);
window.__timelines = window.__timelines || {{}};
window.__timelines["main"] = tl;
tl.seek(0);
</script></body></html>
"""
    atomic_write_text(out / "index.html", doc)
    atomic_write_json(out / "hyperframes.json", {"paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"}, "media": {"autoProxy": False}})
    return out
