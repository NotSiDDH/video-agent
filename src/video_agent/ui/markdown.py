"""Lightweight Markdown → HTML rendering for QLabel rich-text chat bubbles."""

from __future__ import annotations

import html
import re

_CODE_FONT = "'JetBrains Mono','DejaVu Sans Mono','Cascadia Mono',monospace"


def _inline(text: str) -> str:
    # Protect inline code first.
    stash: list[str] = []

    def _code(m: re.Match[str]) -> str:
        stash.append(m.group(1))
        return f"\x00{len(stash) - 1}\x00"

    text = re.sub(r"`([^`\n]+)`", _code, text)
    text = html.escape(text, quote=False)
    # Links [label](https://...)
    text = re.sub(
        r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}" style="color:#8FB7FF; text-decoration:none;">{m.group(1)}</a>',
        text,
    )
    # Bare URLs
    text = re.sub(
        r"(?<!\")(?<!>)(https?://[^\s<)\]]+)",
        lambda m: m.group(0)
        if "href=" in text[max(0, m.start() - 12) : m.start()]
        else f'<a href="{html.escape(m.group(1), quote=True)}" style="color:#8FB7FF; text-decoration:none;">{m.group(1)}</a>',
        text,
    )
    text = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__([^_\n]+)__", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"(?<![\w_])_([^_\n]+)_(?![\w_])", r"<i>\1</i>", text)

    def _restore(m: re.Match[str]) -> str:
        return f'<span style="font-family:{_CODE_FONT}; color:#C3D4F0;">{html.escape(stash[int(m.group(1))], quote=False)}</span>'

    return re.sub(r"\x00(\d+)\x00", _restore, text)


def markdown_to_html(text: str) -> str:
    """Convert a practical subset of Markdown into Qt rich-text HTML."""
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    in_code = False
    code_lines: list[str] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p style='margin:0 0 7px 0; line-height:150%;'>" + "<br>".join(_inline(p) for p in paragraph) + "</p>")
            paragraph.clear()

    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            if in_code:
                block = "<br>".join("&nbsp;&nbsp;" + html.escape(cl, quote=False).replace(" ", "&nbsp;") for cl in code_lines)
                out.append(
                    f"<p style='margin:6px 0 8px 0; font-family:{_CODE_FONT}; font-size:11.5px; color:#C7D0DE; "
                    f"background-color:#0E1117; line-height:145%;'>{block}</p>"
                )
                code_lines.clear()
                in_code = False
            else:
                flush_paragraph()
                in_code = True
            i += 1
            continue
        if in_code:
            code_lines.append(line)
            i += 1
            continue
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            i += 1
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush_paragraph()
            out.append("<hr style='border:none; border-top:1px solid rgba(255,255,255,0.10); margin:8px 0;'>")
            i += 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            flush_paragraph()
            level = len(m.group(1))
            size = {1: 16, 2: 14.5, 3: 13.5, 4: 13}[level]
            out.append(
                f"<p style='margin:8px 0 4px 0; font-size:{size}px; font-weight:650; color:#F2F5FA;'>{_inline(m.group(2))}</p>"
            )
            i += 1
            continue
        m = re.match(r"^[-*•]\s+(.*)$", stripped)
        if m:
            flush_paragraph()
            items: list[str] = []
            while i < len(lines):
                mm = re.match(r"^\s*[-*•]\s+(.*)$", lines[i])
                if not mm:
                    break
                items.append(f"<span style='color:#6EA5FF;'>•</span>&nbsp;&nbsp;{_inline(mm.group(1))}")
                i += 1
            out.append(
                "<p style='margin:2px 0 7px 0; line-height:150%;'>" + "<br>".join("&nbsp;&nbsp;" + it for it in items) + "</p>"
            )
            continue
        m = re.match(r"^(\d+)[.)]\s+(.*)$", stripped)
        if m:
            flush_paragraph()
            items2: list[str] = []
            while i < len(lines):
                mm = re.match(r"^\s*(\d+)[.)]\s+(.*)$", lines[i])
                if not mm:
                    break
                items2.append(f"<span style='color:#6EA5FF;'>{mm.group(1)}.</span>&nbsp;&nbsp;{_inline(mm.group(2))}")
                i += 1
            out.append(
                "<p style='margin:2px 0 7px 0; line-height:150%;'>" + "<br>".join("&nbsp;&nbsp;" + it for it in items2) + "</p>"
            )
            continue
        m = re.match(r"^>\s?(.*)$", stripped)
        if m:
            flush_paragraph()
            out.append(
                f"<p style='margin:4px 0 7px 8px; padding-left:8px; color:#A3ACBB; line-height:148%;'>{_inline(m.group(1))}</p>"
            )
            i += 1
            continue
        paragraph.append(stripped)
        i += 1

    if in_code and code_lines:
        block = "<br>".join("&nbsp;&nbsp;" + html.escape(cl, quote=False).replace(" ", "&nbsp;") for cl in code_lines)
        out.append(f"<p style='margin:6px 0 8px 0; font-family:{_CODE_FONT}; font-size:11.5px; color:#C7D0DE; background-color:#0E1117;'>{block}</p>")
    flush_paragraph()
    return "".join(out)
