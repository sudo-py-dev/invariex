"""MCP tool definitions and their dispatch, pure and unit-testable.

These functions contain no I/O transport: :mod:`invariex.mcp.server` wires them to
stdio. Each tool returns MCP ``tools/call`` content: a list of content blocks
plus an ``isError`` flag.
"""

from __future__ import annotations

from typing import Any

from ..checker import DEFAULT_MAX_STATES
from .session import SESSION_TOOLS
from .session import dispatch as _session_dispatch
from .session import handles as _session_handles

TOOLS: list[dict[str, Any]] = [
    {
        "name": "invariex_list_specs",
        "description": (
            "List the built-in concurrency spec models invariex can check "
            "(a runnable seed corpus of known bug patterns)."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "invariex_check",
        "description": (
            "Check one built-in concurrency model. Use invariex_list_specs to discover names. "
            "Returns a bounded verdict, search statistics, and a schedule for a model violation "
            "or deadlock. An inconclusive verdict means the state budget was reached."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Built-in short name or fully qualified built-in module name.",
                },
                "max_threads": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Cap on model threads. Omit to use the model's thread count.",
                },
                "max_states": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": DEFAULT_MAX_STATES,
                    "default": DEFAULT_MAX_STATES,
                    "description": "State budget for exhaustive search before fallback sampling.",
                },
            },
            "required": ["spec"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "verdict": {
                    "enum": [
                        "ok",
                        "violation",
                        "deadlock",
                        "livelock",
                        "inconclusive",
                        "vacuous",
                    ]
                },
                "bound": {"type": "string"},
                "explored": {"type": "integer"},
                "exhausted": {
                    "type": "boolean",
                    "description": "False if the state budget cut off exhaustive exploration.",
                },
                "schedule": {"type": "string"},
                "violated": {"type": "string"},
                "preemptions": {
                    "type": ["integer", "null"],
                    "description": "Preemptive context switches in the schedule.",
                },
                "minimized": {
                    "type": "boolean",
                    "description": "The schedule has the fewest preemptions, then fewest steps.",
                },
                "preemption_bound": {
                    "type": ["integer", "null"],
                    "description": "After the budget ran out: every schedule with at most "
                    "this many preemptions was checked.",
                },
                "unreached": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "`reachable` properties that never held (vacuous model).",
                },
                "liveness": {"type": "string"},
                "trace": {
                    "type": "string",
                    "description": "One line per step with the state it changed.",
                },
            },
            "required": ["verdict", "bound", "explored", "exhausted", "schedule", "violated"],
        },
    },
    {
        "name": "invariex_scan",
        "description": (
            "Autonomous scan that calls the Anthropic API itself (needs "
            "ANTHROPIC_API_KEY on the server), or, offline, checks a built-in `spec`. "
            "Without a key, prefer invariex_session_start: you drive the hunt with "
            "your own model. Returns proven findings only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Path to the target repository."},
                "hint": {"type": "string", "description": "A sentence or two on suspected bugs."},
                "spec": {"type": "string", "description": "Offline: a built-in spec to check."},
                "budget": {"type": "integer", "description": "Max model revisions per target."},
            },
            "required": ["repo"],
        },
    },
    {
        "name": "invariex_report",
        "description": "Return the Markdown report for a previously stored scan job.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "invariex_languages",
        "description": (
            "List the languages Invariex supports and their repro backends, or "
            "detect the languages used in a repo. The checker is language-agnostic; "
            "every language is supported, with per-language or generic repro."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "detect": {
                    "type": "string",
                    "description": "Optional repo path to detect languages in.",
                }
            },
        },
    },
]


TOOLS += SESSION_TOOLS

# What tools/list advertises. Every tool stays callable by name; the profile only
# decides what is put in front of the client model, where each schema costs context on
# every turn (all 33 schemas are ~33 KB). `core` covers the full prove-it loop.
CORE_TOOLS = (
    "invariex_session_start",
    "invariex_session_finish",
    "invariex_report",
    "invariex_list_specs",
    "invariex_find_targets",
    "invariex_write_file",
    "invariex_run_check",
    "invariex_check_model_sanity",
    "invariex_run_linearizability",
    "invariex_run_stress",
    "invariex_scaffold_repro",
    "invariex_write_test",
    "invariex_run_test",
    "invariex_write_patch",
    "invariex_find_variants",
    "invariex_log_revision",
)


def tool_profile() -> str:
    import os

    return (os.environ.get("INVARIEX_MCP_TOOLS") or "core").strip()


def listed_tools(profile: str | None = None) -> list[dict[str, Any]]:
    """Tools to advertise: ``core`` (default), ``all``, or a comma list of names."""
    profile = tool_profile() if profile is None else profile
    if profile == "all":
        return TOOLS
    wanted = (
        set(CORE_TOOLS)
        if profile == "core"
        else {n if n.startswith("invariex_") else "invariex_" + n for n in profile.split(",")}
        | {"invariex_session_start", "invariex_session_finish"}
    )
    return [t for t in TOOLS if t["name"] in wanted]


def _text(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _tool_list_specs(_: dict[str, Any]) -> dict[str, Any]:
    from ..specs import list_specs

    specs = list_specs()
    return _text("Built-in specs:\n" + "\n".join(f"- {s}" for s in specs))


def _tool_check(args: dict[str, Any]) -> dict[str, Any]:
    from ..checker import check, format_schedule, format_trace, verdict_label
    from ..specs import load_model

    spec = args.get("spec")
    if not isinstance(spec, str) or not spec.strip():
        return _text("spec must be a non-empty built-in spec name", is_error=True)
    max_threads = args.get("max_threads")
    if max_threads is not None and (type(max_threads) is not int or max_threads < 1):
        return _text("max_threads must be a positive integer", is_error=True)
    max_states = args.get("max_states", DEFAULT_MAX_STATES)
    if type(max_states) is not int or not 1 <= max_states <= DEFAULT_MAX_STATES:
        return _text(f"max_states must be an integer from 1 to {DEFAULT_MAX_STATES}", is_error=True)
    try:
        model = load_model(spec)
    except (ImportError, ValueError) as e:
        return _text(f"cannot load spec '{spec}': {e}", is_error=True)
    res = check(model, max_threads=max_threads, max_states=max_states)
    schedule = format_schedule(res.trace)
    trace = format_trace(res.trace, model.initial) if res.trace else ""
    if res.ok:
        if not res.exhausted:
            summary = (
                f"INCONCLUSIVE: no violation in {res.explored} states ({res.bound}); "
                "the search did not finish, so this is not a clean result."
            )
        elif res.verdict == "vacuous":
            summary = (
                f"VACUOUS: no violation in {res.explored} states ({res.bound}), but these "
                f"`reachable` properties never held: {', '.join(res.unreached)}. The model "
                "never reached the situation it was written for; fix it before trusting this."
            )
        else:
            summary = f"OK: no invariant violation in {res.explored} states ({res.bound})."
    else:
        summary = f"{verdict_label(res.verdict)} ({res.violated}) within {res.bound}"
        if schedule:
            summary += f"\n  schedule: {schedule}"
        if res.preemptions is not None:
            how = "minimal" if res.minimized else "as found"
            summary += f"\n  preemptions: {res.preemptions} ({how})"
        if trace:
            summary += "\n" + trace
    return {
        **_text(summary),
        "structuredContent": {
            "verdict": res.verdict,
            "bound": res.bound,
            "explored": res.explored,
            "exhausted": res.exhausted,
            "schedule": schedule,
            "violated": res.violated,
            "preemptions": res.preemptions,
            "minimized": res.minimized,
            "preemption_bound": res.preemption_bound,
            "unreached": res.unreached,
            "liveness": res.liveness,
            "trace": trace,
        },
    }


def _tool_scan(args: dict[str, Any]) -> dict[str, Any]:
    from ..config import Settings
    from ..orchestrator import Orchestrator
    from ..paths import PathNotAllowed, safe_repo

    repo = args.get("repo")
    if not repo:
        return _text("missing required argument: repo", is_error=True)
    try:
        repo = str(safe_repo(repo))
    except PathNotAllowed as e:
        return _text(f"refused: {e}", is_error=True)
    settings = Settings.from_env()
    if not settings.llm_available and not args.get("spec"):
        return _text(
            "invariex_scan has no ANTHROPIC_API_KEY and no `spec`, so nothing would run. "
            "Drive the hunt yourself instead: call invariex_session_start with this repo "
            "(no API key needed), or pass a built-in `spec` (see invariex_list_specs).",
            is_error=True,
        )
    orch = Orchestrator(settings=settings)
    try:
        job = orch.create_job(
            repo_path=repo,
            hint=args.get("hint", ""),
            budget_calls=int(args.get("budget", 50)),
        )
        orch.run(job, spec_module=args.get("spec"))
    finally:
        orch.store.close()
    lines = [
        f"job {job.id} - status {job.status}",
        f"candidates: {len(job.candidates)}  proven findings: {len(job.findings)}",
    ]
    for f in job.findings:
        lines.append(f"  [{f.severity.value}] {f.target}: {f.description[:100]}")
    return _text("\n".join(lines))


def _tool_report(args: dict[str, Any]) -> dict[str, Any]:
    from ..config import Settings
    from ..report import to_markdown
    from ..store import Store

    job_id = args.get("job_id")
    if not job_id:
        return _text("missing required argument: job_id", is_error=True)
    store = Store(Settings.from_env().db)
    try:
        job = store.load(job_id)
    finally:
        store.close()
    if not job:
        return _text(f"no such job: {job_id}", is_error=True)
    return _text(to_markdown(job))


def _tool_languages(args: dict[str, Any]) -> dict[str, Any]:
    from ..languages import all_languages, detect_languages
    from ..paths import PathNotAllowed, safe_repo

    detect = args.get("detect")
    if detect:
        try:
            detect = str(safe_repo(detect))
        except PathNotAllowed as e:
            return _text(f"refused: {e}", is_error=True)
        found = detect_languages(detect)
        if not found:
            return _text(f"no recognized source files found in {detect}")
        lines = [f"languages in {detect}:"]
        lines += [
            f"- {lang.name} ({n} files) [{lang.tier}] repro: {', '.join(lang.repro_backends)}"
            for lang, n in found
        ]
        return _text("\n".join(lines))
    lines = ["Supported languages (engine is language-agnostic):"]
    lines += [
        f"- {lang.name} [{lang.tier}] repro: {', '.join(lang.repro_backends)}"
        for lang in all_languages()
    ]
    return _text("\n".join(lines))


_DISPATCH = {
    "invariex_list_specs": _tool_list_specs,
    "invariex_check": _tool_check,
    "invariex_scan": _tool_scan,
    "invariex_report": _tool_report,
    "invariex_languages": _tool_languages,
}


def dispatch(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Run a tool by name. Returns MCP tools/call content (never raises)."""
    handler = _DISPATCH.get(name)
    if handler is None and _session_handles(name):
        handler = lambda args: _session_dispatch(name, args)  # noqa: E731
    if handler is None:
        return _text(f"unknown tool: {name}", is_error=True)
    try:
        return handler(arguments or {})
    except Exception as e:  # surface as an MCP tool error, not a crash
        return _text(f"{name} failed: {type(e).__name__}: {e}", is_error=True)
