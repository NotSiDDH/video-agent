"""Command-line interface for Auteur (also usable headlessly inside Docker)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any

from . import APP_NAME, __version__
from .agent import AuteurAgent, describe_tool_call
from .cancellation import CancellationToken, OperationCancelled
from .config import ConfigStore, get_paths
from .logging_setup import get_logger, setup_logging
from .llm import LLMError, create_provider
from .llm.base import LOCAL_MODEL_ID, LOCAL_MODEL_LABEL
from .media.ffmpeg import find_ffmpeg, find_ffprobe, run_process
from .media.hyperframes import HyperFramesEngine
from .media.renderer import RenderError, RenderManager, check_findings_summary
from .media.transcription import whisper_available
from .project import ASPECT_PRESETS, timeline_duration
from .secrets_store import SecretStore
from .skills.manager import SkillManager, format_skill_list
from .skills.validator import HIGH_RISK_PERMISSIONS, PERMISSION_DESCRIPTIONS
from .tools import ToolContext, default_registry
from .utils import format_duration, slugify
from .workspace import ProjectManager, WorkspaceError

log = get_logger("cli")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CANCELLED = 130


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _supports_color() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(text: str, code: str) -> str:
    if not _supports_color():
        return text
    return f"\x1b[{code}m{text}\x1b[0m"


def _bold(text: str) -> str:
    return _c(text, "1")


def _dim(text: str) -> str:
    return _c(text, "2")


def _green(text: str) -> str:
    return _c(text, "32")


def _red(text: str) -> str:
    return _c(text, "31")


def _yellow(text: str) -> str:
    return _c(text, "33")


def _blue(text: str) -> str:
    return _c(text, "34")


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


# ---------------------------------------------------------------------------
# Project resolution
# ---------------------------------------------------------------------------

def resolve_project(arg: str, workspace: str | None = None, manager: ProjectManager | None = None) -> dict[str, Any]:
    manager = manager or ProjectManager()
    candidate = Path(arg).expanduser()
    if candidate.exists():
        if (candidate / "project.json").exists():
            return manager.store.load(candidate)
        raise WorkspaceError(f"'{candidate}' is not an Auteur project (no project.json).")
    ws = Path(workspace).expanduser() if workspace else manager.workspace_dir
    projects = manager.list_projects(ws)
    target_slug = slugify(arg, "", max_length=80)
    for item in projects:
        folder = Path(item["dir"]).name
        if folder == target_slug or folder == arg or item.get("name", "").strip().lower() == arg.strip().lower():
            return manager.store.load(item["dir"])
    names = ", ".join(p["name"] for p in projects[:12]) or "none"
    raise WorkspaceError(f"Project '{arg}' was not found in {ws}. Available projects: {names}. Pass a project folder path or create one with `auteur new`.")


def ensure_project(args: argparse.Namespace, manager: ProjectManager) -> dict[str, Any]:
    new_name = getattr(args, "new", None)
    workspace = getattr(args, "workspace", None)
    if new_name:
        project = manager.create_project(
            new_name,
            description=getattr(args, "description", "") or "",
            aspect=getattr(args, "aspect", None) or manager.config.default_aspect,
            fps=int(getattr(args, "fps", None) or manager.config.default_fps),
            workspace=workspace,
        )
        print(f"{_green('Created project')} {_bold(project['name'])} → {project['_dir']}")
        return project
    project_arg = getattr(args, "project", None)
    if not project_arg:
        raise WorkspaceError("Specify a project folder/slug, or pass --new NAME to create one.")
    return resolve_project(project_arg, workspace, manager)


def build_provider(args: argparse.Namespace, config_store: ConfigStore):
    requested = (getattr(args, "provider", None) or "auto").lower()
    model = getattr(args, "model", None)
    provider_name = config_store.config.provider if requested == "auto" else requested
    if provider_name == "local":
        from .llm.local import LocalProvider

        return LocalProvider()
    from .llm.gemini import GeminiProvider

    secrets = SecretStore(get_paths())
    key = secrets.get_gemini_key()
    if not key:
        raise LLMError(
            "No Gemini API key is configured. Set GEMINI_API_KEY, save one in Settings, or pass --provider local to use the offline Local Director.",
            code="missing_api_key",
        )
    return GeminiProvider(api_key=key, model=model or config_store.config.model or "gemini-2.5-flash")


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------

def _version_tuple(text: str) -> tuple[int, ...]:
    import re

    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return ()
    return tuple(int(x) for x in m.groups() if x is not None)


async def gather_doctor_report() -> dict[str, Any]:
    paths = get_paths()
    config_store = ConfigStore(paths)
    secrets = SecretStore(paths)
    checks: list[dict[str, Any]] = []

    def add(name: str, status: str, detail: str, hint: str = "") -> None:
        checks.append({"name": name, "status": status, "detail": detail, "hint": hint})

    py_ok = sys.version_info >= (3, 12)
    add("Python", "ok" if py_ok else "fail", f"{platform.python_version()} ({sys.executable})", "Auteur requires Python 3.12 or newer.")

    ffmpeg = find_ffmpeg()
    if ffmpeg:
        try:
            res = await run_process([ffmpeg, "-version"], timeout=15)
            first = (res.stdout or res.stderr).splitlines()[0] if (res.stdout or res.stderr) else "ffmpeg"
            add("FFmpeg", "ok", f"{first[:90]} — {ffmpeg}")
        except Exception as exc:
            add("FFmpeg", "warn", f"Found at {ffmpeg} but could not run: {exc}")
    else:
        add("FFmpeg", "fail", "ffmpeg not found", "Install FFmpeg and make sure it is on PATH (or set AUTEUR_FFMPEG).")
    ffprobe = find_ffprobe()
    add("FFprobe", "ok" if ffprobe else "fail", ffprobe or "ffprobe not found", "" if ffprobe else "Install FFmpeg (includes ffprobe).")

    node = os.environ.get("AUTEUR_NODE") or shutil.which("node")
    if node:
        try:
            res = await run_process([node, "--version"], timeout=15)
            ver_text = res.stdout.strip()
            ver = _version_tuple(ver_text)
            ok = ver >= (22, 19)
            add("Node.js", "ok" if ok else "warn", f"{ver_text} — {node}", "" if ok else "HyperFrames requires Node.js 22.19 or newer.")
        except Exception as exc:
            add("Node.js", "warn", f"Found at {node} but could not run: {exc}")
    else:
        add("Node.js", "warn", "node not found", "Install Node.js 22.19+ to enable HyperFrames motion graphics (FFmpeg fallback still works).")

    engine = HyperFramesEngine(cache_dir=paths.hyperframes_cache, node_bin=node or None)
    cmd = engine.command()
    if cmd:
        version = await asyncio.wait_for(engine.version(), timeout=40)
        if version:
            pinned = config_store.config.hyperframes_version
            note = "pinned" if version == pinned else f"pinned: {pinned}"
            add("HyperFrames CLI", "ok", f"v{version} ({note}) — {' '.join(cmd)}")
        else:
            add("HyperFrames CLI", "fail", f"Found command but --version failed: {' '.join(cmd)}", "Run `npm install` in the repository or `npm install -g hyperframes@0.10.46`.")
        try:
            doc = await asyncio.wait_for(engine.doctor(), timeout=60)
            sub_checks = doc.get("checks") or []
            required_failures = [c for c in sub_checks if isinstance(c, dict) and c.get("ok") is False and not c.get("optional")]
            optional_warnings = [str(c.get("name")) for c in sub_checks if isinstance(c, dict) and c.get("ok") is False and c.get("optional")]
            chrome_ok = next((c for c in sub_checks if isinstance(c, dict) and str(c.get("name", "")).lower() == "chrome"), None)
            if required_failures:
                first = required_failures[0]
                detail = f"{first.get('name')}: {first.get('detail')}"
                hint = str(first.get("hint") or "")
                if str(first.get("name", "")).lower() == "/dev/shm":
                    hint = "Small /dev/shm on this host. Renders still work for short clips; for reliability run Docker with shm_size: 1gb (docker compose sets this)."
                add("HyperFrames runtime", "warn", detail[:160], hint[:200])
            elif not sub_checks and not doc.get("ok"):
                add("HyperFrames runtime", "warn", str(doc.get("error") or "doctor reported issues")[:160])
            else:
                chrome_state = "found" if chrome_ok and chrome_ok.get("ok") else "installs automatically on first render"
                warn_note = f" · optional not installed: {', '.join(optional_warnings[:3])}" if optional_warnings else ""
                add("HyperFrames runtime", "ok", f"render-ready · headless Chrome {chrome_state}{warn_note}")
        except Exception as exc:
            add("HyperFrames runtime", "warn", f"doctor did not complete: {exc}")
    else:
        add(
            "HyperFrames CLI",
            "warn",
            "not found",
            "Motion graphics need HyperFrames: run `npm install` (pins hyperframes 0.10.46) or set HYPERFRAMES_BIN. Rendering falls back to FFmpeg only if allowed.",
        )

    whisper_ok, whisper_backend = whisper_available()
    add("Whisper", "ok" if whisper_ok else "warn", whisper_backend if whisper_ok else "not installed", "" if whisper_ok else "Install faster-whisper (requirements.txt) for transcription and captions.")

    key = secrets.get_gemini_key()
    backend = secrets.describe_backend()
    if key:
        masked = f"{key[:4]}…{key[-4:]}" if len(key) > 10 else "configured"
        add("Gemini API key", "ok", f"{masked} via {backend}")
    else:
        add("Gemini API key", "info", "not configured", "Optional — add one in Settings, or use the offline Local Director.")
    provider = config_store.config.provider
    add("Provider", "ok" if provider == "local" or key else "warn", f"{provider} / {config_store.config.model}" + (" (offline Local Director)" if provider == "local" else ""))

    try:
        usage = shutil.disk_usage(str(paths.data_dir))
        add("Disk space", "ok" if usage.free > 1_000_000_000 else "warn", f"{usage.free / 1_073_741_824:.1f} GB free at {paths.data_dir}")
    except Exception:
        pass
    add("Config directory", "ok", str(paths.config_dir))
    add("Workspace", "ok" if Path(config_store.config.workspace_dir).exists() else "info", config_store.config.workspace_dir)

    ok = all(c["status"] != "fail" for c in checks)
    return {"ok": ok, "version": __version__, "platform": platform.platform(), "checks": checks, "config": config_store.config.to_dict()}


async def cmd_doctor(args: argparse.Namespace) -> int:
    report = await gather_doctor_report()
    if args.json:
        _print_json(report)
        return EXIT_OK if report["ok"] else EXIT_ERROR
    print(_bold(f"{APP_NAME} {report['version']} — environment check") + _dim(f"  ({report['platform']})"))
    print()
    icons = {"ok": _green("✓"), "warn": _yellow("!"), "fail": _red("✗"), "info": _dim("•")}
    for check in report["checks"]:
        print(f" {icons.get(check['status'], '•')} {_bold(check['name']):<26} {check['detail']}")
        if check.get("hint"):
            print(f"   {' ' * 26} {_dim(check['hint'])}")
    print()
    if report["ok"]:
        print(_green("Core requirements are satisfied."))
    else:
        print(_red("Some required components are missing — see hints above."))
    return EXIT_OK if report["ok"] else EXIT_ERROR


# ---------------------------------------------------------------------------
# projects / new / import
# ---------------------------------------------------------------------------

async def cmd_projects(args: argparse.Namespace) -> int:
    manager = ProjectManager()
    projects = manager.list_projects(args.workspace)
    if args.json:
        _print_json(projects)
        return EXIT_OK
    if not projects:
        print(f"No projects in {args.workspace or manager.workspace_dir} yet. Create one with: auteur new \"My Film\"")
        return EXIT_OK
    print(_bold(f"Projects in {args.workspace or manager.workspace_dir}"))
    for item in projects:
        dur = item.get("duration") or 0
        slug = Path(item["dir"]).name
        state = "rendered" if item.get("last_export") else "no render"
        print(f"  • {_bold(item['name'])}  {_dim('[' + slug + ']')}  {item.get('aspect_ratio', '16:9')} · {item.get('clip_count', 0)} clips, {format_duration(dur)}, {state}")
        print(f"    {_dim(item['dir'])}")
    return EXIT_OK


async def cmd_new(args: argparse.Namespace) -> int:
    manager = ProjectManager()
    if args.aspect and args.aspect not in ASPECT_PRESETS and args.aspect not in {"landscape", "vertical", "square", "cinematic", "youtube", "tiktok", "shorts", "reels"}:
        print(_red(f"Unknown aspect '{args.aspect}'. Choose from {', '.join(ASPECT_PRESETS)}."))
        return EXIT_USAGE
    project = manager.create_project(
        args.name,
        description=args.description or "",
        aspect=args.aspect or manager.config.default_aspect,
        fps=args.fps or manager.config.default_fps,
        workspace=args.workspace,
    )
    if args.json:
        _print_json({"ok": True, "project": project["_dir"], "name": project["name"], "slug": project["slug"]})
    else:
        print(f"{_green('Created project')} {_bold(project['name'])} ({project['settings']['aspect_ratio']}, {project['settings']['width']}×{project['settings']['height']} @ {project['settings']['fps']}fps)")
        print(f"  {project['_dir']}")
    return EXIT_OK


async def cmd_import(args: argparse.Namespace) -> int:
    manager = ProjectManager()
    project = resolve_project(args.project, workspace=getattr(args, "workspace", None), manager=manager)
    results = []
    for path in args.files:
        try:
            res = await manager.import_media(project, path, analyze=not args.no_analyze)
            results.append(res)
            if not args.json:
                if res["status"] == "duplicate":
                    print(f"  = {res['message']}")
                elif res["status"] == "imported":
                    m = res["media"]
                    print(f"  + {_green('Imported')} {m['name']} → {m['path']} ({m['kind']}, {format_duration(m['duration'])}) id={m['id']}")
                else:
                    print(f"  + {_green('Imported subtitles')} {res['transcript']} ({res['segments']} cues)")
        except WorkspaceError as exc:
            results.append({"status": "error", "path": path, "error": str(exc)})
            if not args.json:
                print(f"  ✗ {path}: {exc}")
    if args.json:
        _print_json({"ok": all(r["status"] != "error" for r in results), "results": results})
    return EXIT_OK if all(r["status"] != "error" for r in results) else EXIT_ERROR


# ---------------------------------------------------------------------------
# run (agent)
# ---------------------------------------------------------------------------

def make_cli_event_sink(*, json_events: bool, quiet: bool):
    state = {"tools": 0, "started": {}}

    def sink(event_type: str, payload: dict[str, Any]) -> None:
        if json_events:
            print(json.dumps({"event": event_type, **payload}, ensure_ascii=False, default=str), flush=True)
            return
        if quiet:
            return
        if event_type == "plan":
            print(_dim("Plan:"))
            for idx, step in enumerate(payload.get("steps") or [], 1):
                print(f"  {idx}. {step}")
            print()
        elif event_type == "assistant_message" and not payload.get("final"):
            text = " ".join(str(payload.get("text") or "").split())
            if text:
                print(f"{_blue('◆')} {text}")
        elif event_type == "tool_started":
            state["started"][payload.get("call_id")] = time.time()
        elif event_type == "tool_finished":
            state["tools"] += 1
            elapsed = float(payload.get("elapsed_ms") or 0) / 1000.0
            icon = _green("✓") if payload.get("ok") else _red("✗")
            summary = str(payload.get("summary") or "").strip().replace("\n", " ")
            if len(summary) > 140:
                summary = summary[:139] + "…"
            line = f"  {icon} {payload.get('label')}"
            if elapsed >= 0.2:
                line += _dim(f" ({elapsed:.1f}s)")
            if summary and not payload.get("ok"):
                line += f" — {_red(summary)}"
            elif summary and payload.get("name") not in {"get_project", "add_clip", "update_plan", "set_transition"}:
                line += _dim(f" — {summary}")
            print(line, flush=True)
        elif event_type == "status" and payload.get("status") in {"cancelled", "error"}:
            print(_red(f"■ {payload.get('label')}"), flush=True)

    return sink


async def run_agent_request(
    project: dict[str, Any],
    request: str,
    *,
    provider,
    manager: ProjectManager,
    config_store: ConfigStore,
    sink,
    token: CancellationToken | None = None,
):
    agent = AuteurAgent(manager, provider, config_store=config_store)
    return await agent.run(project, request, token=token, event_sink=sink)


def _media_paths(args: argparse.Namespace) -> list[str]:
    raw = getattr(args, "media", None) or []
    paths: list[str] = []
    for item in raw:
        paths.extend([p for p in item if p])
    # Support both repeated --media a.mp4 --media b.mp3 and --media a.mp4 b.mp3
    extra = getattr(args, "extra_media", None) or []
    paths.extend(extra)
    return paths


async def cmd_run(args: argparse.Namespace) -> int:
    manager = ProjectManager()
    config_store = manager.config_store
    request = (args.request or "").strip()
    try:
        if args.new:
            if not request:
                raise WorkspaceError("Pass the edit request as the final argument, e.g. auteur run --new \"Launch Film\" \"Make a 20 second teaser\".")
            project = ensure_project(args, manager)
        else:
            if not request:
                raise WorkspaceError("Pass a request, e.g. auteur run my-film \"Trim the intro and add captions\".")
            project = ensure_project(args, manager)
        for media_path in _media_paths(args):
            res = await manager.import_media(project, media_path)
            if args.json_events:
                print(json.dumps({"event": "media_imported", **res}, default=str), flush=True)
            elif not args.quiet:
                if res["status"] == "duplicate":
                    print(f"  = {res['message']}")
                elif res["status"] == "imported":
                    print(f"  + {_green('Imported')} {res['media']['name']} ({res['media']['kind']}, {format_duration(res['media']['duration'])})")
                elif res.get("transcript"):
                    print(f"  + {_green('Imported subtitles')} {res['transcript']}")
        provider = build_provider(args, config_store)
    except (WorkspaceError, LLMError) as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return EXIT_ERROR

    if not args.quiet and not args.json_events:
        pname = "Local Director (offline)" if getattr(provider, "is_local", False) else f"{provider.name}:{provider.model}"
        print(_dim(f"Project: {project['_dir']}"))
        print(_dim(f"Provider: {pname}"))
        print()
    sink = make_cli_event_sink(json_events=args.json_events, quiet=args.quiet)
    token = CancellationToken()
    loop = asyncio.get_running_loop()

    def _on_sigint() -> None:
        if not token.cancelled:
            print(_yellow("\nStopping after the current step…"), file=sys.stderr)
            token.cancel()
        else:
            raise KeyboardInterrupt

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_sigint)
        except (NotImplementedError, RuntimeError, ValueError):  # pragma: no cover - Windows
            pass

    try:
        result = await run_agent_request(project, request, provider=provider, manager=manager, config_store=config_store, sink=sink, token=token)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
    if args.json_events:
        print(json.dumps({"event": "result", **result.to_dict()}, ensure_ascii=False, default=str), flush=True)
    elif args.quiet:
        if result.final_text:
            print(result.final_text)
        elif result.error:
            print(result.error, file=sys.stderr)
    else:
        print()
        if result.final_text:
            print(result.final_text)
        if result.error and not result.cancelled:
            print(_red(f"\nError: {result.error}"), file=sys.stderr)
        elif result.cancelled:
            print(_yellow("\nStopped. Completed work has been saved."), file=sys.stderr)
        print(_dim(f"\n{len(result.tool_calls)} steps · {result.duration:.1f}s · project saved at {project['_dir']}"))
    if result.cancelled:
        return EXIT_CANCELLED
    return EXIT_OK if result.ok else EXIT_ERROR


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------

async def cmd_render(args: argparse.Namespace) -> int:
    manager = ProjectManager()
    try:
        project = resolve_project(args.project, workspace=args.workspace, manager=manager)
    except WorkspaceError as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return EXIT_ERROR
    if not project.get("timeline", {}).get("clips"):
        print(_red("The timeline has no clips. Add clips first (use `auteur run` or the UI)."), file=sys.stderr)
        return EXIT_ERROR
    if args.quality:
        project["settings"]["render_quality"] = args.quality
    if args.aspect:
        from .project import normalize_aspect

        resolved = normalize_aspect(args.aspect, project["settings"].get("aspect_ratio", "16:9"))
        w, h = ASPECT_PRESETS[resolved]
        project["settings"].update({"aspect_ratio": resolved, "width": w, "height": h})
    renderer = RenderManager(manager.store)
    token = CancellationToken()
    last = {"line": "", "pct": -1}

    def on_progress(pct: float, label: str) -> None:
        if args.json:
            return
        if abs(pct - last["pct"]) >= 1.0 or label != last["line"]:
            last["pct"], last["line"] = pct, label
            sys.stdout.write(f"\r  {pct:5.1f}%  {label[:70]:<70}")
            sys.stdout.flush()

    try:
        if args.preview:
            result = await renderer.render_preview(project, token=token, on_progress=on_progress, scale=float(args.scale or 0.5))
        else:
            result = await renderer.render_final(project, token=token, on_progress=on_progress)
    except OperationCancelled:
        print(_yellow("\nRender cancelled."), file=sys.stderr)
        return EXIT_CANCELLED
    except RenderError as exc:
        if not args.json:
            print()
        print(_red(f"Render failed: {exc}"), file=sys.stderr)
        return EXIT_ERROR
    if not args.json:
        print()
    if args.json:
        if args.preview:
            _print_json({"ok": True, "kind": "preview", "preview": result["preview"], "engine": result["engine"], "width": result["width"], "height": result["height"], "duration": result["duration"]})
        else:
            _print_json(
                {
                    "ok": bool(result.get("qa_ok")),
                    "kind": "final",
                    "export": result["export"],
                    "bundle": result.get("bundle"),
                    "poster": result.get("poster"),
                    "engine": result["engine"],
                    "width": result["width"],
                    "height": result["height"],
                    "duration": result["duration"],
                    "qa_ok": result["qa_ok"],
                    "qa_checks": result["qa"]["checks"],
                    "external_exports": result.get("external_exports") or [],
                }
            )
        return EXIT_OK if args.preview or result.get("qa_ok") else EXIT_ERROR
    if args.preview:
        print(f"{_green('Preview rendered')} with {result['engine']}: {result['width']}×{result['height']}, {result['duration']:.2f}s")
        print(f"  {_dim(str(Path(project['_dir']) / result['preview']))}")
        return EXIT_OK
    print(f"{_green('Final render complete') if result['qa_ok'] else _red('Render finished — QA failed')} with {result['engine']} ({result['width']}×{result['height']}, {result['duration']:.2f}s in {result['elapsed']:.1f}s)")
    print(f"  Video:   {Path(project['_dir']) / result['export']}")
    if result.get("bundle"):
        print(f"  Bundle:  {Path(project['_dir']) / result['bundle']}")
    for ext_path in result.get("external_exports") or []:
        print(f"  Copy:    {ext_path}")
    print()
    for check in result["qa"]["checks"]:
        icon = {"pass": _green("✓"), "warn": _yellow("!"), "fail": _red("✗")}.get(check["status"], "•")
        print(f"  {icon} {check['label']}: {check['detail']}")
    return EXIT_OK if result["qa_ok"] else EXIT_ERROR


# ---------------------------------------------------------------------------
# transcribe helper
# ---------------------------------------------------------------------------

async def cmd_transcribe(args: argparse.Namespace) -> int:
    manager = ProjectManager()
    try:
        project = resolve_project(args.project, workspace=args.workspace, manager=manager)
    except WorkspaceError as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return EXIT_ERROR
    media_id = args.media_id
    if not media_id:
        video = next((m for m in project.get("media", []) if m.get("kind") == "video" and m.get("has_audio")), None)
        media_id = video["id"] if video else None
    if not media_id:
        print(_red("No media with audio found. Import a video or audio file first, or pass --media-id."), file=sys.stderr)
        return EXIT_ERROR
    ctx = ToolContext(manager=manager, project=project, skills=SkillManager(project_dir=project["_dir"]), renderer=RenderManager(manager.store))
    reg = default_registry()
    res = await reg.execute("transcribe_media", {"media_id": media_id, "language": args.language or None, "force": args.force}, ctx)
    data = res.parsed()
    if args.json:
        _print_json(data)
    elif res.ok:
        print(f"{_green('Transcribed')} {data.get('segment_count')} segments ({data.get('language') or 'auto'}) → {data.get('transcript')}")
        print(f"  SRT: {data.get('srt')}")
        preview = str(data.get("text_preview") or "")
        if preview:
            print(f"  {_dim(preview[:240])}")
    else:
        print(_red(f"Transcription failed: {data.get('error')}"), file=sys.stderr)
    return EXIT_OK if res.ok else EXIT_ERROR


# ---------------------------------------------------------------------------
# skills
# ---------------------------------------------------------------------------

async def cmd_skills(args: argparse.Namespace) -> int:
    manager = SkillManager()
    action = args.skills_command
    if action == "list":
        skills = manager.list_skills()
        if args.json:
            _print_json(skills)
        else:
            print(_bold("Skills"))
            for s in skills:
                trust = "trusted" if s["trusted"] else ("third-party · untrusted" if s["source"] == "installed" else s["source"])
                perms = ", ".join(s.get("permissions") or []) or "none declared"
                print(f"  /{_bold(s['name'])}  {_dim('[' + s['source'] + ' · ' + trust + ']')}")
                print(f"    {s['description'][:180]}")
                print(f"    {_dim('permissions: ' + perms + ' · files: ' + str(s.get('file_count', 1)))}")
                if s.get("missing_dependencies"):
                    print(f"    {_yellow('missing: ' + '; '.join(s['missing_dependencies']))}")
        return EXIT_OK
    if action == "read":
        try:
            data = manager.read_skill(args.name, args.section or None, lines=args.lines or None)
        except Exception as exc:
            print(_red(f"Error: {exc}"), file=sys.stderr)
            return EXIT_ERROR
        if args.json:
            _print_json(data)
        else:
            print(data["content"])
        return EXIT_OK
    if action in {"preview", "install"}:
        try:
            preview = manager.preview_install(args.source)
        except Exception as exc:
            print(_red(f"Error: {exc}"), file=sys.stderr)
            return EXIT_ERROR
        report = preview.get("report") or {}
        if not preview.get("ok"):
            if args.json:
                _print_json(preview)
            else:
                print(_red(f"Validation failed: {preview.get('error') or 'blocked findings'}"))
                for line in preview.get("summary") or []:
                    print(f"  {line}")
            return EXIT_ERROR
        if action == "preview":
            if args.json:
                _print_json(preview)
            else:
                print(f"{_green('Valid')} skill {_bold(report.get('name', ''))} — {report.get('description', '')[:200]}")
                print(f"  sha256: {report.get('sha256', '')[:16]}…  size: {report.get('size_bytes')} bytes")
                for line in preview.get("summary") or []:
                    print(f"  {line}")
                if not preview.get("summary"):
                    print("  No permissions, commands or warnings declared.")
            return EXIT_OK
        # install
        if not args.accept_permissions:
            if args.json:
                _print_json({**preview, "stage": "confirmation_required"})
            else:
                print(_bold(f"Review before installing '{report.get('name')}'"))
                for line in preview.get("summary") or ["No permissions, commands or warnings declared."]:
                    print(f"  {line}")
                print()
                print(_yellow("Third-party skills are untrusted reference text. Re-run with --accept-permissions to confirm you have reviewed and accept the above."))
            return EXIT_ERROR
        result = manager.install(args.source, accept_permissions=True, overwrite=True)
        if args.json:
            _print_json(result)
        elif result.get("ok"):
            print(f"{_green('Installed')} third-party skill '/{result['skill']['name']}' (untrusted reference text).")
        else:
            print(_red(f"Install failed: {result.get('error')}"), file=sys.stderr)
        return EXIT_OK if result.get("ok") else EXIT_ERROR
    if action == "remove":
        result = manager.remove(args.name)
        if args.json:
            _print_json(result)
        elif result.get("ok"):
            print(f"{_green('Removed')} {result['removed']}")
        else:
            print(_red(f"Error: {result.get('error')}"), file=sys.stderr)
        return EXIT_OK if result.get("ok") else EXIT_ERROR
    if action == "sync":
        project = resolve_project(args.project, workspace=args.workspace, manager=ProjectManager())
        result = manager.sync_to_project(project["_dir"])
        if args.json:
            _print_json(result)
        else:
            print(f"Synced {len(result['skills'])} skills into {Path(project['_dir']) / 'skills'}")
        return EXIT_OK
    return EXIT_USAGE


# ---------------------------------------------------------------------------
# worker daemon (Docker / automation)
# ---------------------------------------------------------------------------

def _write_job_result(directory: Path, stem: str, payload: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / f"{stem}.result.json"
    tmp = directory / f".{stem}.result.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, final)
    return final


async def process_job(job: dict[str, Any], *, workspace: Path, default_provider: str, default_model: str | None) -> dict[str, Any]:
    """Run one job file. Never raises; returns a JSON-serialisable result."""
    started = time.time()
    manager = ProjectManager()
    config_store = manager.config_store
    job_id = str(job.get("id") or f"job-{int(started)}")
    result: dict[str, Any] = {"id": job_id, "ok": False, "started_at": started, "workspace": str(workspace)}
    events: list[dict[str, Any]] = []

    def sink(event_type: str, payload: dict[str, Any]) -> None:
        entry = {"event": event_type, "ts": round(time.time() - started, 2)}
        if event_type == "tool_finished":
            entry.update({"name": payload.get("name"), "label": payload.get("label"), "ok": payload.get("ok"), "elapsed_ms": payload.get("elapsed_ms")})
        elif event_type == "assistant_message":
            entry["text"] = str(payload.get("text") or "")[:2000]
        elif event_type in {"plan", "run_finished", "error"}:
            entry.update({k: v for k, v in payload.items() if k != "final_text"})
        events.append(entry)

    try:
        request = str(job.get("request") or "").strip()
        if not request:
            raise ValueError("Job is missing 'request'")
        if job.get("name"):
            aspect = job.get("aspect") or config_store.config.default_aspect
            fps = int(job.get("fps") or config_store.config.default_fps)
            project = manager.create_project(str(job["name"]), str(job.get("description") or ""), aspect, fps, workspace=workspace)
        elif job.get("project"):
            arg = str(job["project"])
            candidate = Path(arg)
            if candidate.exists() and (candidate / "project.json").exists():
                project = manager.store.load(candidate)
            elif (workspace / arg / "project.json").exists():
                project = manager.store.load(workspace / arg)
            else:
                project = resolve_project(arg, str(workspace), manager)
        else:
            raise ValueError("Job needs either 'name' (create a project) or 'project' (existing folder/slug)")
        imported = []
        for media_path in job.get("media") or []:
            imp = await manager.import_media(project, media_path)
            imported.append({"status": imp.get("status"), "name": (imp.get("media") or {}).get("name") or imp.get("transcript")})
        result["imported"] = imported
        result["project"] = project["_dir"]
        result["project_name"] = project["name"]

        provider_choice = str(job.get("provider") or default_provider or "auto").lower()
        model_choice = job.get("model") or default_model
        if provider_choice == "local":
            from .llm.local import LocalProvider

            provider = LocalProvider()
        else:
            secrets = SecretStore(get_paths())
            key = secrets.get_gemini_key()
            if not key:
                if job.get("allow_local_fallback"):
                    from .llm.local import LocalProvider

                    provider = LocalProvider()
                    provider_choice = "local"
                else:
                    raise LLMError("No Gemini API key configured for worker job (set GEMINI_API_KEY or use provider='local').", code="missing_api_key")
            else:
                from .llm.gemini import GeminiProvider

                provider = GeminiProvider(api_key=key, model=str(model_choice or config_store.config.model or "gemini-2.5-flash"))
        result["provider"] = "local" if getattr(provider, "is_local", False) else provider.name
        result["model"] = provider.model

        agent = AuteurAgent(manager, provider, config_store=config_store)
        run = await agent.run(project, request, event_sink=sink)
        result.update(
            {
                "ok": run.ok,
                "final_text": run.final_text,
                "error": run.error,
                "cancelled": run.cancelled,
                "tool_calls": [{"name": c["name"], "ok": c["ok"], "elapsed_ms": c["elapsed_ms"]} for c in run.tool_calls],
            }
        )
        reloaded = manager.store.load(project["_dir"])
        render_info = reloaded.get("render", {})
        result["render"] = {
            "last_export": render_info.get("last_export"),
            "last_export_engine": render_info.get("last_export_engine"),
            "last_bundle": render_info.get("last_bundle"),
            "last_preview": render_info.get("last_preview"),
            "qa_ok": (render_info.get("last_qa") or {}).get("ok"),
        }
        if render_info.get("last_export"):
            result["export_path"] = str(Path(project["_dir"]) / render_info["last_export"])
        if render_info.get("last_bundle"):
            result["bundle_path"] = str(Path(project["_dir"]) / render_info["last_bundle"])
    except Exception as exc:
        module = type(exc).__module__ or ""
        if module.startswith("video_agent") and type(exc).__name__ in {"WorkspaceError", "LLMError", "RenderError", "HyperFramesError", "DownloadError"}:
            result["error"] = str(exc)
        else:
            log.exception("Job %s crashed", job_id)
            result["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
        result["ok"] = False
    result["duration"] = round(time.time() - started, 2)
    result["finished_at"] = time.time()
    result["events"] = events[-80:]
    return result


async def cmd_worker(args: argparse.Namespace) -> int:
    jobs_dir = Path(args.jobs_dir).expanduser().resolve()
    workspace = Path(args.workspace).expanduser().resolve()
    for sub in ("", "running", "done", "failed"):
        (jobs_dir / sub).mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    if args.provider:
        ProjectManager().config_store.update(provider=args.provider)
    print(f"{_bold('Auteur worker')} watching {jobs_dir} → workspace {workspace} (provider default: {args.provider or 'config'}, poll {args.poll}s)")
    sys.stdout.flush()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass
    processed = 0
    while not stop.is_set():
        pending = sorted(p for p in jobs_dir.iterdir() if p.is_file() and p.suffix == ".json" and not p.name.startswith("."))
        if not pending:
            if args.once:
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=max(0.2, float(args.poll)))
            except asyncio.TimeoutError:
                pass
            continue
        for path in pending:
            stem = path.stem
            running = jobs_dir / "running" / f"{stem}.json"
            try:
                os.replace(path, running)
            except FileNotFoundError:
                continue
            try:
                job = json.loads(running.read_text(encoding="utf-8"))
                if not isinstance(job, dict):
                    raise ValueError("Job file must contain a JSON object")
            except Exception as exc:
                payload = {"id": stem, "ok": False, "error": f"Invalid job JSON: {exc}"}
                _write_job_result(jobs_dir / "failed", stem, payload)
                running.unlink(missing_ok=True)
                print(f"  ✗ {stem}: invalid job file ({exc})")
                continue
            job.setdefault("id", stem)
            print(f"→ [{time.strftime('%H:%M:%S')}] job {job['id']}: {str(job.get('request', ''))[:90]}")
            sys.stdout.flush()
            result = await process_job(job, workspace=workspace, default_provider=args.provider or "auto", default_model=args.model)
            target = jobs_dir / ("done" if result.get("ok") else "failed")
            out = _write_job_result(target, stem, result)
            running.unlink(missing_ok=True)
            processed += 1
            status = _green("done") if result.get("ok") else _red("failed")
            print(f"  {status} in {result.get('duration')}s → {out}" + (f" — {result.get('error')}" if result.get("error") else ""))
            sys.stdout.flush()
            if args.once and args.max_jobs and processed >= args.max_jobs:
                break
        if args.once and args.max_jobs and processed >= args.max_jobs:
            break
    print(f"Worker stopped ({processed} job(s) processed).")
    return EXIT_OK


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

async def cmd_ui(args: argparse.Namespace) -> int:
    try:
        from .ui.app import run_app
    except Exception as exc:  # pragma: no cover - depends on Qt availability
        print(_red(f"Could not start the desktop UI: {exc}"), file=sys.stderr)
        print("PySide6 is required for the UI. Use the CLI (auteur run / render / worker) on headless servers.", file=sys.stderr)
        return EXIT_ERROR
    return int(run_app(project=getattr(args, "project", None), check_updates=False) or 0)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="auteur", description=f"{APP_NAME} — autonomous AI video editing agent")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_ui = sub.add_parser("ui", help="Launch the desktop studio (default)")
    p_ui.add_argument("--project", help="Project folder or slug to open on launch")

    p_doc = sub.add_parser("doctor", help="Check FFmpeg, Node, HyperFrames, Whisper and provider configuration")
    p_doc.add_argument("--json", action="store_true")

    p_proj = sub.add_parser("projects", help="List projects in the workspace")
    p_proj.add_argument("--workspace")
    p_proj.add_argument("--json", action="store_true")

    p_new = sub.add_parser("new", help="Create a new project")
    p_new.add_argument("name")
    p_new.add_argument("--description", default="")
    p_new.add_argument("--aspect", default=None, help="16:9, 9:16, 1:1, 4:5, 4:3, 21:9")
    p_new.add_argument("--fps", type=int, default=None)
    p_new.add_argument("--workspace")
    p_new.add_argument("--json", action="store_true")

    p_imp = sub.add_parser("import", help="Import media into a project (files are copied; originals untouched)")
    p_imp.add_argument("project")
    p_imp.add_argument("files", nargs="+")
    p_imp.add_argument("--workspace")
    p_imp.add_argument("--no-analyze", action="store_true")
    p_imp.add_argument("--json", action="store_true")

    p_run = sub.add_parser("run", help="Ask the agent to edit the project (creates project with --new)")
    p_run.add_argument("project", nargs="?", help="Project folder or slug (omit with --new)")
    p_run.add_argument("request", nargs="?", help="Edit request in natural language")
    p_run.add_argument("--new", metavar="NAME", help="Create a new project with this name")
    p_run.add_argument("--description", default="")
    p_run.add_argument("--aspect", default=None)
    p_run.add_argument("--fps", type=int, default=None)
    p_run.add_argument("--workspace")
    p_run.add_argument("--media", action="append", nargs="+", metavar="FILE", help="Media to import before running (repeatable)")
    p_run.add_argument("--provider", choices=["auto", "gemini", "local"], default="auto")
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--quiet", action="store_true", help="Only print the final reply")
    p_run.add_argument("--json-events", action="store_true", help="Emit newline-delimited JSON events")

    p_ren = sub.add_parser("render", help="Render the latest timeline without the agent")
    p_ren.add_argument("project")
    p_ren.add_argument("--preview", action="store_true", help="Render a fast draft preview instead of the final video")
    p_ren.add_argument("--scale", type=float, default=0.5)
    p_ren.add_argument("--quality", choices=["draft", "looks", "delivery"], default=None)
    p_ren.add_argument("--aspect", default=None)
    p_ren.add_argument("--workspace")
    p_ren.add_argument("--json", action="store_true")

    p_tr = sub.add_parser("transcribe", help="Transcribe a project's video/audio with Whisper")
    p_tr.add_argument("project")
    p_tr.add_argument("--media-id")
    p_tr.add_argument("--language")
    p_tr.add_argument("--force", action="store_true")
    p_tr.add_argument("--workspace")
    p_tr.add_argument("--json", action="store_true")

    p_sk = sub.add_parser("skills", help="Manage bundled and third-party skills")
    sk_sub = p_sk.add_subparsers(dest="skills_command", required=True)
    s_list = sk_sub.add_parser("list", help="List skills")
    s_list.add_argument("--json", action="store_true")
    s_read = sk_sub.add_parser("read", help="Read a skill or reference file")
    s_read.add_argument("name")
    s_read.add_argument("--section")
    s_read.add_argument("--lines")
    s_read.add_argument("--json", action="store_true")
    for verb, help_text in (("preview", "Validate a third-party SKILL.md without installing"), ("install", "Validate and install a third-party SKILL.md")):
        sp = sk_sub.add_parser(verb, help=help_text)
        sp.add_argument("source", help="Local SKILL.md path or https:// URL")
        sp.add_argument("--accept-permissions", action="store_true", help="Confirm you reviewed and accept the skill's permissions and warnings")
        sp.add_argument("--json", action="store_true")
    s_rm = sk_sub.add_parser("remove", help="Remove an installed third-party skill")
    s_rm.add_argument("name")
    s_rm.add_argument("--json", action="store_true")
    s_sync = sk_sub.add_parser("sync", help="Copy bundled + installed skills into a project's skills/ folder")
    s_sync.add_argument("project")
    s_sync.add_argument("--workspace")
    s_sync.add_argument("--json", action="store_true")

    p_w = sub.add_parser("worker", help="Process job JSON files from a directory (used by Docker Compose)")
    p_w.add_argument("--jobs-dir", default=os.environ.get("AUTEUR_JOBS_DIR", "/jobs"))
    p_w.add_argument("--workspace", default=os.environ.get("AUTEUR_WORKSPACE_DIR", "~/AuteurProjects"))
    p_w.add_argument("--provider", choices=["gemini", "local"], default=None)
    p_w.add_argument("--model", default=None)
    p_w.add_argument("--poll", type=float, default=2.0)
    p_w.add_argument("--once", action="store_true", help="Process pending jobs then exit")
    p_w.add_argument("--max-jobs", type=int, default=0)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["ui"]
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(get_paths(), os.environ.get("AUTEUR_LOG_LEVEL", "INFO"))
    handlers = {
        "ui": cmd_ui,
        "doctor": cmd_doctor,
        "projects": cmd_projects,
        "new": cmd_new,
        "import": cmd_import,
        "run": cmd_run,
        "render": cmd_render,
        "transcribe": cmd_transcribe,
        "skills": cmd_skills,
        "worker": cmd_worker,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return EXIT_USAGE
    # `ui` manages its own Qt event loop; everything else runs under asyncio.
    if args.command == "ui":
        try:
            return handler(args)
        except OperationCancelled:
            return EXIT_CANCELLED
    try:
        return asyncio.run(handler(args))
    except KeyboardInterrupt:
        print(_yellow("\nInterrupted."), file=sys.stderr)
        return EXIT_CANCELLED
    except LLMError as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return EXIT_ERROR
    except WorkspaceError as exc:
        print(_red(f"Error: {exc}"), file=sys.stderr)
        return EXIT_ERROR
    except BrokenPipeError:  # pragma: no cover
        return EXIT_OK
