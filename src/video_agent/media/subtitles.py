"""Caption grouping, subtitle file writers and ASS styling for FFmpeg fallback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..utils import atomic_write_text

CAPTION_STYLE_LABELS = {
    "glass": "Liquid Glass — translucent pill",
    "minimal": "Minimal — clean lower third",
    "bold": "Bold — punchy social captions",
    "editorial": "Editorial — serif magazine",
}

CAPTION_STYLE_SPECS: dict[str, dict[str, Any]] = {
    "glass": {
        "font": "Inter",
        "size_ratio": 0.040,
        "primary": "#FFFFFF",
        "accent": "#4C8DFF",
        "box": True,
        "box_color": "#0B0D12",
        "box_alpha": 0.64,
        "outline": 0.0,
        "shadow": 0.0,
        "bold": True,
        "italic": False,
        "uppercase": True,
        "letter_spacing": 0.4,
    },
    "minimal": {
        "font": "Inter",
        "size_ratio": 0.036,
        "primary": "#F4F5F7",
        "accent": "#4C8DFF",
        "box": False,
        "box_color": "#000000",
        "box_alpha": 0.0,
        "outline": 1.6,
        "shadow": 1.0,
        "bold": False,
        "italic": False,
        "uppercase": False,
        "letter_spacing": 0.2,
    },
    "bold": {
        "font": "Inter",
        "size_ratio": 0.054,
        "primary": "#FFFFFF",
        "accent": "#FFD84D",
        "box": False,
        "box_color": "#000000",
        "box_alpha": 0.0,
        "outline": 4.0,
        "shadow": 2.0,
        "bold": True,
        "italic": False,
        "uppercase": True,
        "letter_spacing": 0.8,
    },
    "editorial": {
        "font": "Instrument Serif",
        "size_ratio": 0.050,
        "primary": "#FAF7F0",
        "accent": "#4C8DFF",
        "box": True,
        "box_color": "#08090C",
        "box_alpha": 0.55,
        "outline": 0.0,
        "shadow": 0.0,
        "bold": False,
        "italic": True,
        "uppercase": False,
        "letter_spacing": 0.0,
    },
}


def _join_words(words: list[str]) -> str:
    text = ""
    for raw in words:
        word = raw.strip()
        if not word:
            continue
        if not text:
            text = word
        elif word[0] in ",.!?;:%)]}»”’" or (
            text[-1] and ord(text[-1]) > 0x2E80
        ):
            text += word
        else:
            text += " " + word
    return text


def group_transcript(
    transcript: dict[str, Any],
    *,
    max_words: int = 5,
    max_duration: float = 3.4,
    max_chars: int = 34,
) -> list[dict[str, Any]]:
    """Split a Whisper transcript into short, readable caption groups."""
    max_words = max(1, min(12, int(max_words)))
    groups: list[dict[str, Any]] = []
    for segment in transcript.get("segments", []) or []:
        words = [w for w in (segment.get("words") or []) if str(w.get("word", "")).strip()]
        if not words:
            text = str(segment.get("text") or "").strip()
            if text:
                start = float(segment.get("start", 0.0))
                end = max(start + 0.2, float(segment.get("end", start + 0.8)))
                groups.append(
                    {
                        "index": len(groups),
                        "start": round(start, 3),
                        "end": round(end, 3),
                        "text": text,
                        "words": [{"word": w, "start": start, "end": end} for w in text.split()],
                    }
                )
            continue
        chunk: list[dict[str, Any]] = []
        for word in words:
            candidate_words = [*chunk, word]
            candidate_text = _join_words([w["word"] for w in candidate_words])
            gap_break = bool(chunk) and float(word.get("start", 0.0)) - float(chunk[-1].get("end", 0.0)) > 0.75
            too_long = (
                len(candidate_words) > max_words
                or len(candidate_text) > max_chars
                or (candidate_words and float(word.get("end", 0.0)) - float(candidate_words[0].get("start", 0.0)) > max_duration)
            )
            if chunk and (too_long or gap_break):
                groups.append(_make_group(groups, chunk))
                chunk = [word]
            else:
                chunk = candidate_words
        if chunk:
            # Avoid tiny orphan groups by merging a 1-word tail into the previous group
            # when it fits within the duration budget.
            if (
                len(chunk) == 1
                and groups
                and len(groups[-1]["words"]) < max_words + 2
                and float(chunk[0].get("end", 0.0)) - groups[-1]["start"] <= max_duration + 0.8
                and groups[-1]["end"] >= float(chunk[0].get("start", 0.0)) - 0.8
            ):
                merged_words = groups[-1]["words"] + chunk
                groups[-1] = _make_group(groups[:-1], merged_words)
            else:
                groups.append(_make_group(groups, chunk))
    groups.sort(key=lambda g: (g["start"], g["end"]))
    for i, group in enumerate(groups):
        group["index"] = i
    return groups


def _make_group(previous: list[dict[str, Any]], words: list[dict[str, Any]]) -> dict[str, Any]:
    start = float(words[0].get("start", 0.0))
    end = float(words[-1].get("end", start + 0.3))
    if end - start < 0.18:
        end = start + 0.18
    return {
        "index": len(previous),
        "start": round(start, 3),
        "end": round(end, 3),
        "text": _join_words([w["word"] for w in words]),
        "words": [
            {
                "word": str(w.get("word", "")).strip(),
                "start": round(float(w.get("start", start)), 3),
                "end": round(float(w.get("end", end)), 3),
            }
            for w in words
        ],
    }


def _srt_time(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _vtt_time(seconds: float) -> str:
    return _srt_time(seconds).replace(",", ".")


def _ass_time(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_srt(groups: list[dict[str, Any]], uppercase: bool = False) -> str:
    blocks = []
    for index, group in enumerate(groups, start=1):
        text = group["text"].upper() if uppercase else group["text"]
        blocks.append(f"{index}\n{_srt_time(group['start'])} --> {_srt_time(group['end'])}\n{text}\n")
    return "\n".join(blocks)


def build_vtt(groups: list[dict[str, Any]], uppercase: bool = False) -> str:
    lines = ["WEBVTT", ""]
    for index, group in enumerate(groups, start=1):
        text = group["text"].upper() if uppercase else group["text"]
        lines.append(str(index))
        lines.append(f"{_vtt_time(group['start'])} --> {_vtt_time(group['end'])}")
        lines.append(text)
        lines.append("")
    return "\n".join(lines)


def write_subtitle_files(groups: list[dict[str, Any]], directory: str | Path, stem: str = "captions", uppercase: bool = False) -> dict[str, str]:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    srt_path = directory / f"{stem}.srt"
    vtt_path = directory / f"{stem}.vtt"
    atomic_write_text(srt_path, build_srt(groups, uppercase=uppercase))
    atomic_write_text(vtt_path, build_vtt(groups, uppercase=uppercase))
    return {"srt": str(srt_path), "vtt": str(vtt_path)}


# ---------------------------------------------------------------------------
# ASS generation (FFmpeg fallback)
# ---------------------------------------------------------------------------


def _rgb_to_ass(hex_color: str) -> str:
    value = (hex_color or "#FFFFFF").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        value = "FFFFFF"
    r, g, b = value[0:2], value[2:4], value[4:6]
    return f"&H00{b}{g}{r}".upper()


def _with_alpha(ass_color: str, opacity: float) -> str:
    """ASS alpha 00=opaque, FF=transparent. ``opacity`` 0..1."""
    alpha = int(round((1.0 - max(0.0, min(1.0, opacity))) * 255))
    # ass_color like &H00BBGGRR -> replace 00 alpha bytes with computed alpha.
    return "&H" + f"{alpha:02X}" + ass_color[4:]


def _ass_escape(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return text.replace("\n", "\\N")


def _caption_margin_v(height: int, position: str) -> int:
    vertical = height > int(height * 1.0) and height > 0
    if position == "top":
        return int(round(height * 0.11))
    if position == "center":
        return 0
    # Bottom captions: 11% of height, or 18% on vertical videos for platform UI.
    return int(round(height * (0.18 if height > 1080 and height > 1350 else 0.11)))


def build_ass(
    groups: list[dict[str, Any]] | None,
    *,
    style: str = "glass",
    width: int = 1920,
    height: int = 1080,
    position: str = "bottom",
    uppercase: bool = True,
    accent: str | None = None,
    captions_enabled: bool = True,
    graphics: list[dict[str, Any]] | None = None,
) -> str:
    """Create a complete ASS script with caption style(s) and graphics events."""
    style = style if style in CAPTION_STYLE_SPECS else "glass"
    spec = dict(CAPTION_STYLE_SPECS[style])
    spec["uppercase"] = uppercase if style != "editorial" else uppercase and False
    if accent:
        spec["accent"] = accent
    font_size = max(18, int(round(height * spec["size_ratio"])))
    margin_h = int(round(width * 0.08))
    margin_v = _caption_margin_v(height, position)
    alignment = 8 if position == "top" else (5 if position == "center" else 2)
    primary = _rgb_to_ass(spec["primary"])
    back_rgb = _rgb_to_ass(spec["box_color"])
    if spec["box"]:
        border_style = 3
        outline = max(4, int(round(font_size * 0.28)))
        back_colour = _with_alpha(back_rgb, max(0.05, 1.0 - spec["box_alpha"]) if False else spec["box_alpha"])
        # ASS BackColour is drawn with alpha; BorderStyle 3 fills the box with BackColour.
        box_alpha_byte = int(round((1.0 - spec["box_alpha"]) * 255))
        back_colour = "&H" + f"{box_alpha_byte:02X}" + back_rgb[4:]
        outline_colour = "&HFF000000"
    else:
        border_style = 1
        outline = int(round(font_size * (spec["outline"] / 46.0))) or 1
        back_colour = "&H80000000"
        outline_colour = "&H00000000"
    style_line = (
        f"Style: Captions,{spec['font']},{font_size},{primary},{_rgb_to_ass(spec['accent'])},"
        f"{outline_colour},{back_colour},{1 if spec['bold'] else 0},{1 if spec['italic'] else 0},0,0,100,100,"
        f"{spec['letter_spacing']},0,{border_style},{outline},{int(round(spec['shadow'])) if not spec['box'] else 0},"
        f"{alignment},{margin_h},{margin_h},{margin_v},1"
    )

    title_size = max(28, int(round(height * 0.072)))
    sub_size = max(18, int(round(height * 0.026)))
    title_bold = -1
    extra_styles = [
        f"Style: TitleCenter,Inter,{title_size},{_rgb_to_ass('#FFFFFF')},{_rgb_to_ass('#4C8DFF')},&HFF000000,&H78000000,-1,0,0,0,100,100,0,0,1,0,2,5,{int(width*0.08)},{int(width*0.08)},0,1",
        f"Style: TitleLower,Inter,{max(24, int(title_size*0.62))},{_rgb_to_ass('#FFFFFF')},{_rgb_to_ass('#4C8DFF')},&HFF000000,&H78000000,-1,0,0,0,100,100,0,0,1,0,2,1,{margin_h},{margin_h},{int(height*0.15)},1",
        f"Style: GraphicSub,Inter,{sub_size},{_rgb_to_ass('#D5DAE3')},{_rgb_to_ass('#4C8DFF')},&HDF000000,&H78000000,0,0,0,0,100,100,0.4,0,1,0,1,5,{margin_h},{margin_h},0,1",
        f"Style: GraphicSubLower,Inter,{sub_size},{_rgb_to_ass('#D5DAE3')},{_rgb_to_ass('#4C8DFF')},&HDF000000,&H78000000,0,0,0,0,100,100,0.4,0,1,0,1,1,{margin_h},{margin_h},{int(height*0.10)},1",
    ]

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line,
        *extra_styles,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    if captions_enabled and groups:
        for group in groups:
            text = group["text"].upper() if spec["uppercase"] else group["text"]
            fade = "{\\fad(90,110)}" if style in {"glass", "minimal"} else ""
            lines.append(
                f"Dialogue: 3,{_ass_time(group['start'])},{_ass_time(group['end'])},Captions,,0,0,0,,{fade}{_ass_escape(text)}"
            )

    for graphic in graphics or []:
        kind = str(graphic.get("kind", "title"))
        start = float(graphic.get("start", 0.0))
        duration = float(graphic.get("duration", 2.5))
        if duration <= 0.05:
            continue
        end = start + duration
        text = str(graphic.get("text") or "").strip()
        subtitle = str(graphic.get("subtitle") or "").strip()
        if not text and not subtitle:
            continue
        position_name = str(graphic.get("position", "center"))
        lower = kind in {"lower_third", "quote"} or position_name in {"bottom-left", "lower-third", "top-left", "top-right", "bottom-right"}
        main_style = "TitleLower" if lower else "TitleCenter"
        sub_style = "GraphicSubLower" if lower else "GraphicSub"
        effect = "{\\fad(350,350)}"
        if text:
            if kind == "stat":
                style_for_text = "TitleCenter" if not lower else "TitleLower"
                lines.append(
                    f"Dialogue: 2,{_ass_time(start)},{_ass_time(end)},{style_for_text},,0,0,0,,{effect}{_ass_escape(text)}"
                )
            else:
                lines.append(
                    f"Dialogue: 2,{_ass_time(start)},{_ass_time(end)},{main_style},,0,0,0,,{effect}{_ass_escape(text)}"
                )
        if subtitle:
            sub_start = start + (0.35 if text else 0.0)
            if not lower and text:
                # Push the centered subtitle just below the title with an override move.
                lines.append(
                    f"Dialogue: 2,{_ass_time(min(sub_start, end - 0.05))},{_ass_time(end)},GraphicSub,,0,0,0,,{effect}{{\\pos({width // 2},{int(height * 0.57)})}}{_ass_escape(subtitle)}"
                )
            else:
                lines.append(
                    f"Dialogue: 2,{_ass_time(min(sub_start, end - 0.05))},{_ass_time(end)},{sub_style},,0,0,0,,{effect}{_ass_escape(subtitle)}"
                )
    return "\n".join(lines) + "\n"


def write_ass(path: str | Path, content: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, content)
    return path
