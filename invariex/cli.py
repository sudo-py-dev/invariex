"""Command-line entry point.

Subcommands:
  scan     run a scan over a repo (or a built-in spec via --spec)
  check    run the bounded checker on one spec (name or module path)
  linearize check a harness module (or --real command) for linearizability
  specs    list the built-in concurrency specs
  languages list supported languages, or detect a repo's
  jobs     list stored jobs
  report   re-emit SARIF + Markdown for a stored job
  mcp      run the MCP server over stdio (for Claude Code, Cursor, ...)
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace

from . import __version__
from .config import DbConfig, Settings
from .paths import safe_state_subdir


def _settings(args: argparse.Namespace) -> Settings:
    base = Settings.from_env()
    db = base.db
    if getattr(args, "db", None):
        # An explicit --db directory overrides INVARIEX_DB_PATH.
        db = DbConfig(path=args.db)
    sandbox = base.sandbox
    if getattr(args, "allow_unsandboxed", False):
        sandbox = replace(sandbox, allow_unsandboxed=True)
    return replace(base, db=db, sandbox=sandbox)


def _cmd_scan(args: argparse.Namespace) -> int:
    from .orchestrator import Orchestrator
    from .sandbox import SandboxUnavailable, ensure_available

    settings = _settings(args)
    if settings.llm_available:
        try:
            backend = ensure_available(settings.sandbox)
        except SandboxUnavailable as e:
            print(f"refusing to scan: {e}", file=sys.stderr)
            return 2
        print(f"sandbox: {backend}")
    if not settings.llm_available and not args.spec:
        print(
            "scan found no ANTHROPIC_API_KEY and no --spec, so no model would be checked "
            "and the report would be an empty clean bill. Refusing to run. Options: set "
            "ANTHROPIC_API_KEY, run the MCP server (`invariex mcp`, no key needed, your "
            "agent drives the hunt), or pass a built-in --spec (see `invariex specs`).",
            file=sys.stderr,
        )
        return 2
    orch = Orchestrator(settings=settings)
    print(f"state: {settings.db.describe}")
    job = orch.create_job(
        repo_path=args.repo,
        hint=args.hint or "",
        target_modules=args.target or [],
        budget_calls=args.budget,
        model_version=args.model,
    )
    print(f"job {job.id} created (sha={job.repo_sha or 'working-tree'})")
    orch.run(job, spec_module=args.spec)
    paths = orch.report(job, args.out or str(safe_state_subdir(job.repo_path, "out", job.id)))
    print(f"status: {job.status}")
    leads = sum(1 for c in job.candidates if c.counterexample and not c.proven)
    print(
        f"candidates: {len(job.candidates)}  proven findings: {len(job.findings)}"
        f"  unproven leads: {leads}"
    )
    for f in job.findings:
        print(f"  [{f.severity.value}] {f.target}: {f.description[:80]}")
    print(f"reports: {paths['markdown']} , {paths['sarif']}")
    print(f"codehawk: {paths['codehawk']} (merge into .codehawk/findings.json)")
    return 1 if job.findings else 0


def _cmd_check(args: argparse.Namespace) -> int:
    from .checker import DEFAULT_MAX_STATES, check, format_schedule, format_trace, verdict_label
    from .specs import load_model

    try:
        model = load_model(args.spec)
    except (ImportError, ValueError) as e:
        print(f"cannot load spec: {e}", file=sys.stderr)
        return 2
    res = check(
        model,
        max_threads=args.max_threads,
        max_states=args.max_states or DEFAULT_MAX_STATES,
        minimize=not args.no_minimize,
        preemption_bound=args.preemption_bound,
        liveness=not args.no_liveness,
    )
    label = verdict_label(res.verdict)
    if res.ok:
        print(f"{label}: no violation in {res.explored} states ({res.bound})")
        # A never-reached `reachable` property means the clean run says little: fail CI.
        return 1 if res.verdict == "vacuous" else 0
    print(f"{label} ({res.violated}) within {res.bound}")
    print(f"  schedule: {format_schedule(res.trace)}")
    if res.preemptions is not None:
        how = "minimal: fewest preemptions, then fewest steps" if res.minimized else "as found"
        print(f"  preemptions: {res.preemptions}, steps: {len(res.trace)} ({how})")
    if args.trace:
        print(format_trace(res.trace, model.initial))
    return 1


def _cmd_targets(args: argparse.Namespace) -> int:
    import json

    from .targets import find_targets, format_targets

    found = find_targets(args.repo, limit=args.limit, include_tests=args.include_tests)
    if args.json:
        print(json.dumps([t.to_dict() for t in found], indent=2))
    else:
        print(format_targets(found))
    return 0


def _cmd_sanity(args: argparse.Namespace) -> int:
    from .sanity import format_report, sanity_check
    from .specs import load_model

    try:
        model = load_model(args.spec)
    except (ImportError, ValueError) as e:
        print(f"cannot load spec: {e}", file=sys.stderr)
        return 2
    rep = sanity_check(model)
    print(format_report(rep))
    return 1 if rep.issues else 0


def _cmd_linearize(args: argparse.Namespace) -> int:
    """Exit codes: 0 linearizable (evidence), 1 not linearizable, 2 cannot run, 3 inconclusive."""
    import json
    import os

    from .tools import registry

    module, workdir = args.module, args.workdir
    if module.endswith(".py"):
        path = os.path.abspath(module)
        if not os.path.isfile(path):
            print(f"no such harness file: {module}", file=sys.stderr)
            return 2
        workdir = os.path.dirname(path)
        module = os.path.splitext(os.path.basename(path))[0]
    tool = registry["run_linearizability"](os.path.abspath(workdir), _settings(args).sandbox)
    res = tool.run(
        module=module, real_command=args.real, rounds=args.rounds, seed=args.seed, workdir=workdir
    )
    if args.json:
        print(json.dumps({"ok": res.ok, "message": res.content, "data": res.data}, default=repr))
    else:
        print(res.content)
    if not res.ok:
        return 2
    status = (res.data or {}).get("status")
    if status == "violation":
        return 1
    if status == "linearizable":
        return 0
    return 3 if status == "inconclusive" else 2


def _cmd_specs(_: argparse.Namespace) -> int:
    from .specs import BUILTIN_SPECS, list_specs

    reverse = {v: k for k, v in BUILTIN_SPECS.items()}
    for mod in list_specs():
        name = reverse.get(mod, "")
        print(f"{name or '-':<22} {mod}")
    return 0


def _cmd_languages(args: argparse.Namespace) -> int:
    from .languages import all_languages, detect_languages

    if args.detect:
        found = detect_languages(args.detect)
        if not found:
            print("no recognized source files found")
            return 0
        print(f"languages detected in {args.detect}:")
        for lang, n in found:
            repro = ", ".join(lang.repro_backends)
            print(f"  {lang.name:<14} {n:>5} files  [{lang.tier}]  repro: {repro}")
        return 0
    print("Invariex checks concurrency in any language (the engine is")
    print("language-agnostic). Dedicated repro backends per language:\n")
    for lang in all_languages():
        exts = " ".join(lang.extensions) or "-"
        print(f"  {lang.name:<14} [{lang.tier:<11}] {exts:<28} {', '.join(lang.repro_backends)}")
    return 0


def _cmd_jobs(args: argparse.Namespace) -> int:
    from .store import Store

    store = Store(_settings(args).db)
    try:
        for jid, status, _ in store.list_jobs():
            print(f"{jid}\t{status}")
    finally:
        store.close()
    return 0


def _cmd_import_legacy(args: argparse.Namespace) -> int:
    from .legacy import LegacyError, import_legacy
    from .store import Store

    src = args.path or ".invariex/state.db"
    store = Store(_settings(args).db)
    try:
        imported, skipped = import_legacy(src, store, overwrite=args.overwrite)
    except LegacyError as e:
        print(f"import-legacy: {e}", file=sys.stderr)
        return 2
    finally:
        store.close()
    print(f"imported {imported} job(s), skipped {skipped} (existing or unreadable) from {src}")
    print("the old file was not modified; delete it yourself once you have checked the jobs")
    return 0


def _cmd_forget(args: argparse.Namespace) -> int:
    from . import home
    from .store import Store

    chosen = [bool(args.job), bool(args.repo), args.all]
    if sum(chosen) != 1:
        print("forget: give exactly one of --job ID, --repo PATH, --all", file=sys.stderr)
        return 2
    if args.job:
        store = Store(_settings(args).db)
        try:
            if store.load(args.job) is None:
                print(f"no such job: {args.job}", file=sys.stderr)
                return 2
            store.delete(args.job)
        finally:
            store.close()
        print(f"deleted job {args.job}")
        return 0
    if args.repo:
        removed = home.forget_repo(args.repo)
        print(f"deleted leads and reports for {args.repo}" if removed else "nothing stored")
        return 0
    if not args.yes:
        print(
            "forget --all deletes every job, lead and report; add --yes to confirm", file=sys.stderr
        )
        return 2
    store = Store(_settings(args).db)
    try:
        ids = [row[0] for row in store.list_jobs()]
        for jid in ids:
            store.delete(jid)
    finally:
        store.close()
    repos = home.forget_all_repos()
    print(f"deleted {len(ids)} job(s)" + (" and all leads and reports" if repos else ""))
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    from .orchestrator import Orchestrator
    from .store import Store

    settings = _settings(args)
    store = Store(settings.db)
    try:
        job = store.load(args.job_id)
        if not job:
            print(f"no such job: {args.job_id}", file=sys.stderr)
            return 2
        out = args.out or str(safe_state_subdir(job.repo_path, "out", job.id))
        paths = Orchestrator(store=store, settings=settings).report(job, out)
    finally:
        store.close()
    print(f"reports: {paths['markdown']} , {paths['sarif']}")
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    import sys

    from .mcp.server import main as mcp_main

    argv = ["invariex-mcp"]
    if getattr(args, "watch", False):
        argv.append("--watch")
    sys.argv = argv
    return mcp_main()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="invariex", description="invariex: neurosymbolic bug hunter")
    p.add_argument("--version", action="version", version=f"invariex {__version__}")
    p.add_argument("--db", help="directory for job files (overrides INVARIEX_DB_PATH)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="scan a repo for concurrency/distributed bugs")
    s.add_argument("repo", help="path to the target repository")
    s.add_argument("--hint", help="a sentence or two on suspected bugs")
    s.add_argument("--target", action="append", help="target module (repeatable)")
    s.add_argument("--spec", help="offline: a built-in spec to check (dry-run agent)")
    s.add_argument("--budget", type=int, default=50, help="max model revisions per target")
    s.add_argument("--model", help="LLM model id (default from env)")
    s.add_argument("--out", help="report output dir (default: the per-user data folder)")
    s.add_argument(
        "--allow-unsandboxed",
        action="store_true",
        help="run untrusted code with no isolation if no sandbox backend exists (unsafe)",
    )
    s.set_defaults(func=_cmd_scan)

    c = sub.add_parser("check", help="run the bounded checker on one spec")
    c.add_argument("spec", help="spec name (e.g. toctou) or module path invariex.specs.toctou")
    c.add_argument("--max-threads", type=int, default=None, dest="max_threads")
    c.add_argument("--max-states", type=int, default=None, dest="max_states")
    c.add_argument("--trace", action="store_true", help="print each step with the state it changed")
    c.add_argument(
        "--no-minimize",
        action="store_true",
        dest="no_minimize",
        help="report the first trace found, not the fewest-preemption one",
    )
    c.add_argument(
        "--preemption-bound",
        type=int,
        default=2,
        dest="preemption_bound",
        help="if the state budget runs out, check every schedule with this many "
        "preemptions or fewer (default 2)",
    )
    c.add_argument(
        "--no-liveness",
        action="store_true",
        dest="no_liveness",
        help="skip the livelock search for models with retry loops",
    )
    c.set_defaults(func=_cmd_check)

    t = sub.add_parser("targets", help="rank a repo's files by concurrency risk and stated intent")
    t.add_argument("repo")
    t.add_argument("--limit", type=int, default=10)
    t.add_argument("--include-tests", action="store_true")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=_cmd_targets)

    sn = sub.add_parser("sanity", help="vacuity and mutation checks on a model")
    sn.add_argument("spec", help="built-in spec name or module path")
    sn.set_defaults(func=_cmd_sanity)

    ln = sub.add_parser("linearize", help="check a harness for linearizability (no invariant)")
    ln.add_argument("module", help="harness module name, or path to its .py file")
    ln.add_argument(
        "--real", metavar="CMD", help="command for non-Python code (plans in, histories out)"
    )
    ln.add_argument("--rounds", type=int, default=200, help="histories to record (default 200)")
    ln.add_argument("--seed", type=int, default=0, help="RNG seed, for replay (default 0)")
    ln.add_argument("--workdir", default=".", help="directory holding the harness (default .)")
    ln.add_argument("--json", action="store_true")
    ln.add_argument(
        "--allow-unsandboxed",
        action="store_true",
        help="run the harness with no isolation if no sandbox backend exists (unsafe)",
    )
    ln.set_defaults(func=_cmd_linearize)

    sp = sub.add_parser("specs", help="list built-in concurrency specs")
    sp.set_defaults(func=_cmd_specs)

    lg = sub.add_parser("languages", help="list supported languages, or detect a repo's")
    lg.add_argument("--detect", metavar="REPO", help="detect languages used in a repo path")
    lg.set_defaults(func=_cmd_languages)

    j = sub.add_parser("jobs", help="list stored jobs")
    j.set_defaults(func=_cmd_jobs)

    il = sub.add_parser("import-legacy", help="import jobs from an old .invariex/state.db")
    il.add_argument("path", nargs="?", help="old database file (default .invariex/state.db)")
    il.add_argument("--overwrite", action="store_true", help="replace jobs that already exist")
    il.set_defaults(func=_cmd_import_legacy)

    fg = sub.add_parser("forget", help="delete stored jobs, leads and reports")
    fg.add_argument("--job", metavar="ID", help="delete one job")
    fg.add_argument("--repo", metavar="PATH", help="delete leads and reports kept for a repo")
    fg.add_argument("--all", action="store_true", help="delete everything invariex stored")
    fg.add_argument("--yes", action="store_true", help="confirm --all")
    fg.set_defaults(func=_cmd_forget)

    r = sub.add_parser("report", help="re-emit reports for a stored job")
    r.add_argument("job_id")
    r.add_argument("--out", help="report output dir (default: the per-user data folder)")
    r.set_defaults(func=_cmd_report)

    m = sub.add_parser("mcp", help="run the MCP server over stdio")
    m.add_argument(
        "--watch",
        action="store_true",
        help="restart the server at idle when the installed code changes",
    )
    m.set_defaults(func=_cmd_mcp)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
