"""Deep hunts: a per-target check plan up front, and a coverage report at the end.

A normal session tells the agent the prove-it loop and leaves the choice of engines to
it, so a quiet result can mean "checked and clean" or "never looked". Here
:func:`plan_targets` picks, for each risky file, the engines that fit what the code
does (HTTP handlers -> request races, SQL -> isolation, fsync/rename -> crash points,
threads -> stress and linearizability, ...), and :func:`coverage` compares that plan
with the tool calls the session actually made.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Engines a deep hunt can plan, with what each one establishes.
ENGINES: dict[str, str] = {
    "find_variants": "code shaped like a known bug from the spec library",
    "mine_invariants": "invariants the code relies on but never states (Python)",
    "run_check": "the check-then-act window, model-checked over all interleavings",
    "check_model_sanity": "the model reaches the window (not vacuous)",
    "run_linearizability": "the shared object acts like one atomic object (Python)",
    "run_stress": "data races under real threads (Go -race, TSan, GIL-off Python)",
    "run_http_race": "limit overrun / double effect from simultaneous requests",
    "run_isolation": "transaction anomalies (lost update, write skew) in the DB code",
    "run_crash_points": "state after a crash at every write (recovery, torn files)",
    "run_with_faults": "behaviour when fsync/write/connect fail (EIO, ENOSPC, resets)",
    "run_simulation": "message loss, reordering and timeouts between nodes",
}

# Engines that only fit some languages.
_LANG_ONLY = {
    "mine_invariants": {"python"},
    "run_linearizability": {"python"},
    "run_stress": {"python", "go", "c", "cpp", "rust"},
}

_HTTP = re.compile(
    r"\b(?:app|router|server|api|bp|blueprint|r|e)\.(?:get|post|put|patch|delete|route)\s*\("
    r"|@(?:Get|Post|Put|Patch|Delete|Request)Mapping|\bHandleFunc\(|\bFastAPI\(|\bAPIRouter\("
    r"|\bexpress\(\)|axum::|actix_web|\bhttp\.createServer\("
)
_SQL = re.compile(
    r"\b(?:SELECT\s[^;]{0,200}?\sFROM|UPDATE\s+\w+\s+SET|INSERT\s+INTO|DELETE\s+FROM"
    r"|BEGIN(?:\s+TRANSACTION)?\b|FOR\s+UPDATE)"
    r"|\.(?:transaction|begin|commit|rollback)\s*\("
    r"|\b(?:sqlite3|psycopg2?|sqlalchemy|asyncpg|prisma|knex|gorm|sqlx|diesel)\b",
    re.I,
)
_DURABLE = re.compile(
    r"\b(?:fsync|fdatasync|os\.replace|renameSync|rename|writeFileSync|O_DIRECT|sync_all)\s*\("
)
# Words that make a race a security problem: money, limits, identity, one-time things.
_SENSITIVE = re.compile(
    r"\b(balance|payment|charge|refund|credit|withdraw|transfer|coupon|voucher|quota"
    r"|token|session|password|login|auth(?:n|z|enticat\w*|oriz\w*)?|permission|role|invite"
    r"|nonce|otp|idempot\w*)s?\b",
    re.I,
)
# One stray word (a "charge" in a comment) is not enough; two different ones are.
_SENSITIVE_MIN = 2
# Ranked files that are not code (LICENSE, package.json, docs) get no check plan.
_CODE_LANGS = {"python", "go", "rust", "c", "cpp", "java", "kotlin", "javascript",
               "typescript", "ruby", "csharp", "swift", "scala", "elixir", "php"}  # fmt: skip


def _lang(target: Any) -> str:
    """find_targets' language name, normalised ("C++" -> "cpp", "C#" -> "csharp")."""
    name = (getattr(target, "language", "") or "").lower()
    return {"c++": "cpp", "c#": "csharp"}.get(name, name)


_THREADS = {
    "lock", "atomic", "thread/task", "channel", "guarded-by", "lock-discipline",
    "cross-thread-loop",
}  # fmt: skip
_CHECK_ACT = {"check-then-act", "async-check-act", "evict-and-dispose", "disposed-elsewhere"}


@dataclass
class TargetPlan:
    path: str
    language: str
    engines: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)  # engine -> why it was planned
    security: bool = False  # touches money, limits, identity or one-time values

    def add(self, engine: str, why: str) -> None:
        allowed = _LANG_ONLY.get(engine)
        if allowed is not None and self.language not in allowed:
            return
        if engine not in self.engines:
            self.engines.append(engine)
            self.reasons[engine] = why

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "language": self.language,
            "security": self.security,
            "engines": [{"engine": e, "why": self.reasons[e]} for e in self.engines],
        }


def plan_target(repo: str, target: Any) -> TargetPlan:
    """The checks that fit one ranked target (an :class:`invariex.targets.Target`)."""
    lang = _lang(target)
    plan = TargetPlan(target.path, lang)
    try:
        text = (Path(repo) / target.path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    signals = set(target.signals)
    words = {m.lower() for m in _SENSITIVE.findall(text)}
    plan.security = len(words) >= _SENSITIVE_MIN

    plan.add("find_variants", "every target: does it repeat a known bug shape?")
    if signals & _CHECK_ACT:
        plan.add("run_check", "a check and the act on it are separated (check-then-act)")
        plan.add("check_model_sanity", "the model must reach that window to mean anything")
    if _HTTP.search(text):
        plan.add("run_http_race", "it serves HTTP: send the same request at the same moment")
    if _SQL.search(text):
        plan.add("run_isolation", "it reads and writes a database inside transactions")
    if "durability" in signals or _DURABLE.search(text):
        plan.add("run_crash_points", "it writes files that must survive a crash")
        plan.add("run_with_faults", "fsync/write can fail; check the error path")
    if "distributed" in signals:
        plan.add("run_simulation", "it talks to other nodes: drop, reorder, delay messages")
        plan.add("run_with_faults", "connections reset mid-call")
    if signals & _THREADS:
        plan.add("run_stress", "shared state across threads or tasks")
        plan.add("run_linearizability", "a shared object called from several threads")
    plan.add("mine_invariants", "find the invariants nobody wrote down, then attack them")
    return plan


def plan_targets(repo: str, targets: list[Any], limit: int = 5) -> list[TargetPlan]:
    """Plans for the top targets; security-sensitive ones first, then by rank."""
    code = [t for t in targets if not getattr(t, "is_test", False) and _lang(t) in _CODE_LANGS]
    plans = [plan_target(repo, t) for t in code[:limit]]
    return sorted(plans, key=lambda p: not p.security)  # stable: keeps rank order


DEEP_PLAYBOOK = """\
DEEP HUNT. Work through the check plan above target by target, security-sensitive
targets first (money, limits, identity, one-time values: a race there is a
vulnerability, not just a bug). For each target:

a. INVARIANTS  Write down what must always hold: from the intents find_targets
   shows, the docs, the tests, and mine_invariants (Python) or mine_history. Each
   invariant is something to break, e.g. "a coupon is redeemed at most once",
   "a saved project never loses an edit", "a file is never half-written".
b. KNOWN BUGS  invariex_list_specs, then find_variants on the code that matches a
   spec's shape (lost update, TOCTOU, lease/double-charge, crash recovery). A match
   is a lead; prove it like any other.
c. UNKNOWN BUGS  Attack each invariant with every engine planned for the target,
   not only the first that comes to mind. Each engine looks at a different failure
   (interleavings, real threads, simultaneous requests, crashes, failing syscalls,
   isolation anomalies). A model must pass check_model_sanity before its clean
   result counts.
d. ADVERSARIAL INPUTS  Mixed operations (one request redeems while another
   refunds), two different actors (editor vs API vs background job), retries and
   duplicate deliveries, the same id twice, an expiry landing between check and use.
e. PROVE every lead with a forced-schedule test (step 4) and a patch that flips it.

Run every planned engine or say why not (not applicable, needs a server command,
no fixture). invariex_session_finish reports which planned checks ran and which
did not; a target with checks not run is NOT clean.
"""


def render_plan(plans: list[TargetPlan], listed: set[str] | None = None) -> str:
    """The plan as text for session_start, with engines the client cannot see flagged."""
    if not plans:
        return "Check plan: no targets to plan."
    lines = ["Check plan (deep hunt):"]
    hidden: set[str] = set()
    for p in plans:
        tag = "  [SECURITY]" if p.security else ""
        lines.append(f"- {p.path} ({p.language or 'unknown'}){tag}")
        for e in p.engines:
            note = ""
            if listed is not None and f"invariex_{e}" not in listed:
                hidden.add(e)
                note = " (not listed in this tool profile)"
            lines.append(f"    {e}: {p.reasons[e]}{note}")
    if hidden:
        lines.append(
            "Engines marked 'not listed' are hidden by the tool profile. Ask the user to "
            "restart the invariex MCP server with INVARIEX_MCP_TOOLS=all, or report those "
            "checks as not run: " + ", ".join(sorted(hidden))
        )
    return "\n".join(lines)


# ---- coverage ------------------------------------------------------------------


def _strings(value: Any) -> list[str]:
    """Every string in a tool call's input, however deeply nested."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [x for v in value.values() for x in _strings(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _strings(v)]
    return []


def _mentions(entry: dict[str, Any], path: str) -> bool:
    """Did this tool call name the target file, as a path, a file name or a module?

    The path or file name must stand alone (not sit inside a longer name), and a module
    name counts only when an argument is a dotted module path ending in the target's
    path, so `acct` does not match `accounting.py` and a word in prose does not match.
    """
    p = Path(path.replace("\\", "/"))
    name = re.escape(p.name)
    full = re.escape(p.as_posix())
    token = re.compile(rf"(?<![\w.-])(?:{full}|{name})(?![\w-])")
    dotted = ".".join(p.with_suffix("").parts)
    for text in _strings(entry.get("input", {})):
        text = text.replace("\\", "/")
        if token.search(text):
            return True
        if (
            p.suffix == ".py"
            and re.fullmatch(r"[\w.]+", text)
            and (text == dotted or dotted.endswith("." + text))
        ):
            return True
    return False


def _completed(entry: dict[str, Any]) -> bool:
    """A call counts only if the tool ran: not an error and not an ENV_ERROR."""
    out = entry.get("out")
    if isinstance(out, dict):
        return bool(out.get("ok", True)) and not out.get("env_error")
    return True


def coverage(transcript: list[dict[str, Any]], plans: list[TargetPlan]) -> dict[str, Any]:
    """What ran, per planned target and engine, from the session's tool-call log.

    The log is what the agent called, so this is a record of effort, not proof of
    analysis. A planned engine is ``ran`` when a call that completed named the target,
    ``ran_elsewhere`` when it completed in the session without naming the target (for
    example a request race against the whole server), and ``not_run`` otherwise. Only
    ``ran`` counts as done: ``ran_elsewhere`` is listed as unconfirmed. Calls that
    errored, or ended in ENV_ERROR, count as nothing.
    """
    calls = [e for e in transcript if e.get("tool") in ENGINES or e.get("tool") == "run_test"]
    done_calls = [e for e in calls if _completed(e)]
    ran: dict[str, int] = {}
    for e in done_calls:
        ran[e["tool"]] = ran.get(e["tool"], 0) + 1
    failed = len(calls) - len(done_calls)
    env_errors = sum(
        1 for e in transcript if isinstance(e.get("out"), dict) and e["out"].get("env_error")
    )
    targets = []
    for p in plans:
        rows = []
        for eng in p.engines:
            named = [e for e in done_calls if e["tool"] == eng and _mentions(e, p.path)]
            status = "ran" if named else ("ran_elsewhere" if ran.get(eng) else "not_run")
            rows.append({"engine": eng, "status": status, "calls": len(named)})
        targets.append(
            {
                "path": p.path,
                "security": p.security,
                "checks": rows,
                "not_run": [r["engine"] for r in rows if r["status"] == "not_run"],
                "unconfirmed": [r["engine"] for r in rows if r["status"] == "ran_elsewhere"],
            }
        )
    return {
        "engine_calls": ran,
        "failed_calls": failed,
        "env_errors": env_errors,
        "targets": targets,
        "complete": all(not t["not_run"] and not t["unconfirmed"] for t in targets),
    }


def render_coverage(cov: dict[str, Any]) -> list[str]:
    calls = ", ".join(f"{k}x{v}" for k, v in sorted(cov["engine_calls"].items())) or "none"
    lines = [f"coverage: engine calls: {calls}"]
    if cov["failed_calls"]:
        lines.append(f"  {cov['failed_calls']} engine call(s) errored and are not counted")
    if cov["env_errors"]:
        lines.append(f"  {cov['env_errors']} run(s) ended in ENV_ERROR: those checks did not run")
    for t in cov["targets"]:
        done = sum(1 for r in t["checks"] if r["status"] == "ran")
        tag = " [SECURITY]" if t["security"] else ""
        line = f"  {t['path']}{tag}: {done}/{len(t['checks'])} planned checks ran"
        if t["not_run"]:
            line += " - NOT run: " + ", ".join(t["not_run"]) + " (not clean, unchecked)"
        if t["unconfirmed"]:
            line += " - ran elsewhere only, not shown on this file: " + ", ".join(t["unconfirmed"])
        lines.append(line)
    if cov["targets"] and not cov["complete"]:
        lines.append("  The hunt is incomplete: report unchecked targets as unchecked.")
    return lines


def coverage_markdown(cov: dict[str, Any]) -> str:
    out = ["", "## Coverage", ""]
    if not cov["targets"]:
        out.append(
            "No check plan (standard session). Engine calls: "
            + (", ".join(f"`{k}` x{v}" for k, v in sorted(cov["engine_calls"].items())) or "none")
        )
        return "\n".join(out) + "\n"
    out += ["| Target | Engine | Status | Calls naming it |", "|---|---|---|---|"]
    for t in cov["targets"]:
        name = t["path"] + (" (security)" if t["security"] else "")
        for r in t["checks"]:
            out.append(f"| `{name}` | `{r['engine']}` | {r['status']} | {r['calls']} |")
    if cov["env_errors"]:
        out += ["", f"{cov['env_errors']} run(s) ended in ENV_ERROR and checked nothing."]
    if not cov["complete"]:
        out += [
            "",
            (
                "**Incomplete:** checks marked `not_run` were not performed, and "
                "`ran_elsewhere` means the engine ran but no call named this file. "
                "Those targets are unchecked, not clean."
            ),
        ]
    return "\n".join(out) + "\n"
