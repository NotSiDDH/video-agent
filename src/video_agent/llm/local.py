"""Offline Local Director — a deterministic rule-based provider.

It implements the exact same ``LLMProvider`` interface as Gemini (neutral
history in, ``ModelResponse`` with tool calls out), so the agent loop, tool
registry, persistence, UI and CLI behave identically. It is intended for
offline demos, tests and environments without an API key — it makes no attempt
to be a general conversationalist. The UI and docs label it clearly.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..cancellation import CancellationToken
from .base import LOCAL_MODEL_ID, LOCAL_MODEL_LABEL, LLMProvider, ModelResponse, ToolCall, new_call_id


def _parse(content: str) -> dict[str, Any]:
    try:
        data = json.loads(content)
        return data if isinstance(data, dict) else {"ok": True, "value": data}
    except Exception:
        return {"ok": False, "error": str(content)[:200]}


def _turn_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect tool calls and results since the last user chat message."""
    start = 0
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if msg.get("role") == "user":
            start = idx + 1
            break
    calls: list[dict[str, Any]] = []
    for msg in messages[start:]:
        role = msg.get("role")
        if role == "assistant":
            for call in msg.get("tool_calls") or []:
                calls.append({"name": call.get("name"), "arguments": call.get("arguments") or {}, "result": None})
        elif role == "tool":
            results = msg.get("results") or []
            for res in results:
                content = res.content if hasattr(res, "content") else res.get("content", "")
                parsed = res.parsed() if hasattr(res, "parsed") else _parse(str(content))
                for entry in reversed(calls):
                    if entry["result"] is None:
                        entry["result"] = parsed if isinstance(parsed, dict) else {"ok": True, "value": parsed}
                        break
    return calls


def _last_result(calls: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for entry in reversed(calls):
        if entry["name"] == name and entry["result"] is not None:
            return entry["result"]
    return None


def _calls_made(calls: list[dict[str, Any]], name: str) -> int:
    return sum(1 for c in calls if c["name"] == name)


def _wants(text: str, *words: str) -> bool:
    lowered = text.lower()
    return any(w in lowered for w in words)


def _requested_duration(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|\s)?\s*(?:seconds?|secs?|s)\b", text.lower())
    if m:
        try:
            value = float(m.group(1))
            if 2 <= value <= 900:
                return value
        except ValueError:
            pass
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|\s)?\s*(?:minutes?|mins?)\b", text.lower())
    if m:
        try:
            value = float(m.group(1)) * 60
            if 5 <= value <= 3600:
                return value
        except ValueError:
            pass
    return None


def _quoted(text: str) -> str | None:
    for pattern in (r'"([^"\n]{2,80})"', r"“([^”\n]{2,80})”", r"'([^'\n]{2,80})'"):
        m = re.search(pattern, text)
        if m:
            return m.group(1).strip()
    m = re.search(r"\btitl(?:e|ed|ing)\s+(?:it\s+|the\s+\w+\s+)?([A-Z][^.,;!\n]{2,60})", text)
    if m:
        return m.group(1).strip()
    return None


def _caption_style(text: str) -> str:
    lowered = text.lower()
    if any(w in lowered for w in ("bold", "social", "tiktok", "reel", "shorts", "punchy", "energetic")):
        return "bold"
    if any(w in lowered for w in ("editorial", "documentary", "serif", "elegant", "film festival")):
        return "editorial"
    if any(w in lowered for w in ("minimal", "clean", "subtle")):
        return "minimal"
    return "glass"


def _format_seconds(value: float) -> str:
    return f"{value:.1f}s".replace(".0s", "s")


class LocalProvider(LLMProvider):
    name = "local"
    model = LOCAL_MODEL_ID
    supports_tools = True
    requires_api_key = False
    is_local = True

    def __init__(self) -> None:
        self.model = LOCAL_MODEL_ID

    async def test_connection(self) -> dict[str, Any]:
        return {"ok": True, "model": self.model, "message": "Local Director is ready (offline, rule-based)."}

    async def list_models(self) -> list[dict[str, str]]:
        return [{"id": LOCAL_MODEL_ID, "label": LOCAL_MODEL_LABEL, "note": "Rule-based offline director; no API key needed"}]

    async def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        token: CancellationToken | None = None,
    ) -> ModelResponse:
        if token and token.cancelled:
            from ..cancellation import OperationCancelled

            raise OperationCancelled("Cancelled")
        user_text = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_text = str(msg.get("content") or "")
                break
        calls = _turn_calls(messages)
        available = {t["name"] for t in tools}

        def call(name: str, args: dict[str, Any] | None = None, text: str = "") -> ModelResponse:
            if name not in available:
                return ModelResponse(text=text or f"The tool `{name}` is not available.", tool_calls=[])
            return ModelResponse(text=text, tool_calls=[ToolCall(id=new_call_id(), name=name, arguments=args or {})])

        # 1. Always start from a fresh project snapshot.
        if _calls_made(calls, "get_project") == 0:
            return call("get_project", {}, "Let me look at the project first.")

        project_result = _last_result(calls, "get_project") or {}
        project = project_result.get("project") or {}
        media: list[dict[str, Any]] = project.get("media") or []
        timeline = project.get("timeline") or {}
        clips: list[dict[str, Any]] = timeline.get("clips") or []
        graphics: list[dict[str, Any]] = timeline.get("graphics") or []
        audios: list[dict[str, Any]] = timeline.get("audio") or []
        captions = timeline.get("captions") or {}
        settings = project.get("settings") or {}
        total = float(timeline.get("duration") or 0.0)

        # Ignore imports triggered outside the agent: pivot on the actual state.
        videos = [m for m in media if m.get("kind") == "video"]
        images = [m for m in media if m.get("kind") == "image"]
        audio_media = [m for m in media if m.get("kind") == "audio"]
        visual_media = videos + images

        if not visual_media and _calls_made(calls, "import_media") == 0:
            return ModelResponse(
                text=(
                    "This project has no video or image media yet. Import some clips or images "
                    "(for example with the Import Media button or `import_media`), then ask me again."
                )
            )

        # 2. Plan.
        if _calls_made(calls, "update_plan") == 0:
            steps = ["Inspect the project and media", "Assemble timeline clips", "Add music bed"]
            if audio_media:
                pass
            else:
                steps.pop()
            if _wants(user_text, "caption", "subtitle"):
                steps.append("Transcribe speech and style captions")
            steps += ["Design titles and motion graphics", "Render a preview and review it", "Render final video and run QA"]
            return call("update_plan", {"steps": steps[:10]}, "Here is my plan:")

        is_followup = _calls_made(calls, "render_final") == 0 and bool(clips) and _calls_made(calls, "add_clip") == 0

        # ------------------------------------------------------------------
        # Follow-up tweaks on an existing timeline
        # ------------------------------------------------------------------
        followup_actions = 0
        if is_followup:
            aspect = None
            if _wants(user_text, "9:16", "vertical", "portrait", "tiktok", "reel", "shorts"):
                aspect = "9:16"
            elif _wants(user_text, "1:1", "square"):
                aspect = "1:1"
            elif _wants(user_text, "4:5"):
                aspect = "4:5"
            elif _wants(user_text, "16:9", "landscape", "youtube", "widescreen"):
                aspect = "16:9"
            current_aspect = settings.get("aspect_ratio")
            if aspect and aspect != current_aspect and _calls_made(calls, "set_project_settings") == 0:
                return call("set_project_settings", {"aspect_ratio": aspect}, f"Switching the project to {aspect}.")
            if _wants(user_text, "remove caption", "no caption", "without caption", "turn off caption", "hide caption"):
                if captions.get("enabled") and _calls_made(calls, "set_captions") == 0:
                    return call("set_captions", {"enabled": False}, "Turning captions off.")
                followup_actions += 1
            elif _wants(user_text, "caption", "subtitle"):
                if not captions.get("enabled") and _calls_made(calls, "set_captions") == 0:
                    transcript = next((m.get("transcript") for m in media if m.get("transcript")), None)
                    if not transcript:
                        # The project snapshot predates a transcribe_media call made in
                        # this turn, so read the fresh transcript path from its result.
                        transcribed = _last_result(calls, "transcribe_media") or {}
                        if transcribed.get("ok") and transcribed.get("transcript"):
                            transcript = str(transcribed["transcript"])
                    if transcript:
                        return call(
                            "set_captions",
                            {"enabled": True, "style": _caption_style(user_text), "transcript": transcript},
                            "Updating caption styling.",
                        )
                followup_actions += 1
            if _wants(user_text, "no music", "remove music", "without music", "remove the music", "mute music"):
                music = next((a for a in audios if a.get("role") == "music"), None)
                if music and _calls_made(calls, "remove_audio") == 0:
                    return call("remove_audio", {"audio_id": music["id"]}, "Removing the music bed.")
                followup_actions += 1
            if _wants(user_text, "quieter music", "lower music", "lower the music", "music down"):
                music = next((a for a in audios if a.get("role") == "music"), None)
                if music and _calls_made(calls, "update_audio") == 0:
                    new_volume = round(max(0.04, float(music.get("volume", 0.22)) * 0.6), 3)
                    return call("update_audio", {"audio_id": music["id"], "volume": new_volume}, "Lowering the music bed.")
                followup_actions += 1
            if _wants(user_text, "louder music", "raise music", "raise the music", "more music"):
                music = next((a for a in audios if a.get("role") == "music"), None)
                if music and _calls_made(calls, "update_audio") == 0:
                    new_volume = round(min(0.8, float(music.get("volume", 0.22)) * 1.35), 3)
                    return call("update_audio", {"audio_id": music["id"], "volume": new_volume}, "Raising the music bed.")
                followup_actions += 1
            wants_render = _wants(user_text, "render", "export", "final", "deliver", "re-render", "rerender", "finish", "mp4")
            if wants_render or (followup_actions > 0 and _calls_made(calls, "set_project_settings") + _calls_made(calls, "set_captions") + _calls_made(calls, "update_audio") + _calls_made(calls, "remove_audio") > 0):
                # fall through to render preview + final below
                pass
            elif followup_actions > 0 or _calls_made(calls, "set_project_settings") > 0 or _calls_made(calls, "set_captions") > 0:
                # A change was requested without an explicit render: apply and render final.
                pass
            elif _calls_made(calls, "render_preview") == 0 and _calls_made(calls, "set_project_settings") == 0:
                return ModelResponse(
                    text=(
                        "The timeline already exists. In offline mode I can make quick tweaks — try "
                        '"re-render the final video", "make it vertical (9:16)", "remove the captions", '
                        '"lower the music" — or switch to Gemini in Settings for open-ended edits.'
                    )
                )

        # ------------------------------------------------------------------
        # Media analysis (scene cuts) for videos missing it
        # ------------------------------------------------------------------
        for m in videos:
            if _calls_made(calls, "analyze_media") > 4:
                break
            already = any(
                c["name"] == "analyze_media" and c["arguments"].get("media_id") == m["id"] for c in calls
            )
            if m.get("scene_count") is None and not already:
                return call("analyze_media", {"media_id": m["id"]}, f"Analysing scenes in {m['name']}.")

        # ------------------------------------------------------------------
        # Transcription (only when captions are wanted or a transcript exists)
        # ------------------------------------------------------------------
        wants_captions = _wants(user_text, "caption", "subtitle", "transcri")
        any_transcript = any(m.get("transcript") for m in media)
        if wants_captions and not any_transcript and _calls_made(calls, "transcribe_media") == 0:
            talk = next((m for m in videos if m.get("has_audio")), None) or next((m for m in audio_media if m.get("duration")), None)
            if talk and _calls_made(calls, "transcribe_media") < 2:
                return call("transcribe_media", {"media_id": talk["id"]}, "Transcribing speech so captions are accurate.")

        # ------------------------------------------------------------------
        # Assemble timeline clips (first run only)
        # ------------------------------------------------------------------
        if not clips:
            target = _requested_duration(user_text)
            speed = 1.0
            usable = [m for m in visual_media if float(m.get("duration") or 0) >= 0.2 or m.get("kind") == "image"]
            if not usable:
                return ModelResponse(text="None of the imported visual clips are long enough to edit (need at least 0.2s).")
            for m in usable:
                already = any(c["name"] == "add_clip" and c["arguments"].get("media_id") == m["id"] for c in calls)
                if already:
                    continue
                if m.get("kind") == "image":
                    dur = target / max(1, len(usable)) if target else 3.0
                    args = {"media_id": m["id"], "out": round(max(1.5, dur), 2), "transition_type": "fade", "transition_duration": 0.4}
                else:
                    src = float(m.get("duration") or 0)
                    want = src
                    if target:
                        want = min(src, max(1.2, target / max(1, len(usable))))
                    args = {"media_id": m["id"], "in": 0.0, "out": round(want, 2), "speed": speed}
                    if len(usable) > 1 and m is not usable[-1]:
                        args["transition_type"] = "fade"
                        args["transition_duration"] = 0.4
                return call("add_clip", args, f"Adding {m['name']} to the timeline.")
            # Every usable clip was added during this turn — refresh the snapshot and continue.
            return call("get_project", {})

        # Add music bed if audio media exists and no audio track yet.
        if audio_media and not audios and _calls_made(calls, "add_audio") == 0:
            music = audio_media[0]
            return call("add_audio", {"media_id": music["id"], "role": "music"}, f"Laying in {music['name']} as a ducked music bed.")

        # Add default crossfades between clips on first assembly.
        if len(clips) > 1 and not is_followup:
            done_ids = {c["arguments"].get("clip_id") for c in calls if c["name"] == "set_transition"}
            for clip in clips[:-1]:
                if clip.get("transition_out", {}).get("type", "none") == "none" and clip["id"] not in done_ids:
                    return call("set_transition", {"clip_id": clip["id"], "type": "fade", "duration": 0.4})

        # Captions.
        if wants_captions and not captions.get("enabled") and not is_followup:
            transcript = next((m.get("transcript") for m in media if m.get("transcript")), None)
            if transcript and _calls_made(calls, "set_captions") == 0:
                return call(
                    "set_captions",
                    {"enabled": True, "style": _caption_style(user_text), "transcript": transcript, "position": "bottom"},
                    "Styling animated captions.",
                )

        # Graphics: title + closing line.
        if not graphics and _calls_made(calls, "add_graphic") == 0 and total >= 0.5:
            title = _quoted(user_text) or str(project.get("name") or "Untitled").replace("-", " ").replace("_", " ").title()
            style = "bold" if _caption_style(user_text) == "bold" else "cinematic"
            words = title.split()
            title = " ".join(words[:6])
            return call(
                "add_graphic",
                {
                    "kind": "title",
                    "text": title,
                    "subtitle": "",
                    "start": 0.0,
                    "duration": round(min(3.0, max(1.2, total * 0.35)), 2),
                    "position": "center",
                    "style": style,
                },
                "Designing an opening title.",
            )
        has_title = any(g.get("kind") == "title" for g in graphics)
        has_closing = any(g.get("kind") in {"outro", "quote"} for g in graphics)
        if has_title and not has_closing and total >= 7.0 and _calls_made(calls, "add_graphic") == 1:
            closing = _quoted(user_text) if len([g for g in graphics if g.get("kind") == "title"]) else None
            closing_text = "Thanks for watching" if not closing or closing == (graphics[0].get("text") if graphics else "") else closing
            return call(
                "add_graphic",
                {
                    "kind": "outro",
                    "text": closing_text,
                    "subtitle": "",
                    "start": round(max(0.0, total - 2.6), 2),
                    "duration": 2.6,
                    "position": "center",
                    "style": "cinematic",
                },
                "",
            )

        # Preview render.
        previews = [c for c in calls if c["name"] == "render_preview" and c["result"] is not None]
        if not previews:
            return call("render_preview", {"scale": 0.5}, "Rendering a preview to check the edit.")

        last_preview = previews[-1]["result"] or {}
        if not last_preview.get("ok"):
            return ModelResponse(
                text=(
                    "The preview render failed: "
                    + str(last_preview.get("error") or "unknown error")
                    + ".\n\nI have not started the final render. Fix the issue above (or switch to Gemini in Settings for deeper troubleshooting) and ask me to try again."
                )
            )

        # Final render (and one QA-driven retry).
        finals = [c for c in calls if c["name"] == "render_final" and c["result"] is not None]
        if not finals:
            return call("render_final", {}, "The preview rendered cleanly. Running the final render and QA now.")

        last_final = finals[-1]["result"] or {}
        if last_final.get("ok") and not last_final.get("qa_ok"):
            failures = " ".join(str(f) for f in (last_final.get("qa_failures") or []))
            removed = _calls_made(calls, "remove_graphic") > 0
            if not removed and ("black" in failures.lower() or "caption" in failures.lower() or "graphic" in failures.lower()) and graphics:
                # Try removing the closing graphic, a common source of overlay/blank issues.
                target = next((g for g in reversed(graphics) if g.get("kind") in {"outro", "quote"}), graphics[-1])
                return call(
                    "remove_graphic",
                    {"graphic_id": target["id"]},
                    f"The QA check flagged an issue ({failures[:160]}). Removing the closing graphic and re-rendering.",
                )
            if removed and _calls_made(calls, "render_final") == 1:
                return call("render_final", {}, "Re-rendering after the fix.")

        return ModelResponse(text=self._final_summary(project, calls, last_final))

    # ------------------------------------------------------------------
    def _final_summary(self, project: dict[str, Any], calls: list[dict[str, Any]], last_final: dict[str, Any]) -> str:
        if not last_final:
            return "The edit is assembled, but the final render did not run. Ask me to re-render when ready."
        qa_ok = bool(last_final.get("qa_ok"))
        export = last_final.get("export") or "exports/"
        lines: list[str] = []
        if qa_ok:
            lines.append("Done — the final video is rendered and passed every QA check.")
        else:
            failures = last_final.get("qa_failures") or []
            lines.append("The final render finished, but QA flagged issues that still need attention:")
            lines.extend(f"- {f}" for f in failures[:6])

        def count(name: str) -> int:
            return sum(1 for c in calls if c["name"] == name)

        timeline = project.get("timeline") or {}
        clip_count = len(timeline.get("clips") or []) + count("add_clip") - count("remove_clip")
        audio_count = len(timeline.get("audio") or []) + count("add_audio") - count("remove_audio")
        graphic_count = len(timeline.get("graphics") or []) + count("add_graphic") - count("remove_graphic")
        captions = timeline.get("captions") or {}
        captions_on = bool(captions.get("enabled"))
        for c in calls:
            if c["name"] == "set_captions" and c["result"] and c["result"].get("ok") and "enabled" in c["arguments"]:
                captions_on = bool(c["arguments"]["enabled"])
        total = float(last_final.get("duration") or timeline.get("duration") or 0.0)
        lines.append("")
        lines.append(
            f"Edit: {max(0, clip_count)} clip(s), {max(0, audio_count)} audio track(s), {max(0, graphic_count)} graphic(s), "
            f"captions {'on' if captions_on else 'off'}, duration {_format_seconds(total)}."
        )
        lines.append(f"Final video: {export}")
        if last_final.get("bundle"):
            lines.append(f"Editable project bundle: {last_final['bundle']}")
        lines.append(
            f"Format: {last_final.get('width')}×{last_final.get('height')} @ {last_final.get('fps')} fps, rendered with {last_final.get('engine')}."
        )
        lines.append("")
        lines.append("_Offline Local Director — rule-based edit. Switch to Gemini in Settings for open-ended creative requests._")
        return "\n".join(lines)
