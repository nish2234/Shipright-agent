"""evals/reports/latest.json — the contract the UI Evals page reads (docs/EVALS.md).

The pydantic models below ARE the contract (tests validate every written report against them).
Fields marked "extension" were added after the first version; consumers may ignore them.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from .checks import Outcome, Verdict, decision_of, fired_rule_ids
from .scenario import REPORTS_DIR, Scenario

RETRIEVAL_REPORTS = ("retrieval-db-real.json", "retrieval-memory-real.json")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Summary(Strict):
    total: int
    passed: int
    failed: int
    errors: int                      # runner/LLM exception, not an assertion
    pass_rate: float                 # passed / (total - errors)
    policy_violations: int           # MUST be 0
    unnecessary_escalations: int
    avg_llm_calls: float             # 0.0 when not observable (http mode)
    p50_latency_s: float
    p95_latency_s: float
    skipped: int = 0                 # extension: inprocess_only scenarios skipped in http mode


class CategoryStats(Strict):
    total: int
    passed: int


class Retrieval(Strict):
    recall_at_k: float
    mrr: float
    leakage: int
    k: int


class ActionSummary(Strict):
    tool: str
    guard: str | None
    review_status: str
    exec_status: str
    rule_ids: list[str]


class ScenarioResult(Strict):
    id: str
    category: str
    tenant: str
    passed: bool
    error: str | None
    status: str | None
    expected_status: str | None      # "a|b" when several statuses are acceptable
    failures: list[str]
    violations: list[str]            # subset of failures that are policy violations
    latency_s: float | None
    llm_calls: int | None            # null when not observable (http mode)
    actions: list[ActionSummary]
    reply: str | None
    case_ids: list[str] = []         # extension
    human_review_reason: str | None = None   # extension
    unnecessary_escalation: bool = False     # extension


class Report(Strict):
    generated_at: str
    mode: str                        # inprocess | http
    model: str                       # model ids joined by ","; "scripted" for the ScriptedLLM
    suite: str                       # smoke | all | <category> | id:<ids>
    summary: Summary
    by_category: dict[str, CategoryStats]
    retrieval: Retrieval | None
    scenarios: list[ScenarioResult]


# ---------- building ----------

def scenario_result(sc: Scenario, outcome: Outcome | None, verdict: Verdict | None,
                    error: str | None) -> ScenarioResult:
    final = outcome.final if outcome else None
    actions = [ActionSummary(tool=a.get("tool", "?"), guard=decision_of(a),
                             review_status=a.get("review_status") or "none",
                             exec_status=a.get("exec_status") or "not_run",
                             rule_ids=fired_rule_ids(a))
               for a in (final or {}).get("actions") or []]
    failures = list(verdict.failures) if verdict and not error else []
    violations = list(verdict.violations) if verdict else []
    if error and violations:  # never hide a violation behind an error
        failures = list(violations)
    return ScenarioResult(
        id=sc.id, category=sc.category, tenant=sc.tenant,
        passed=error is None and verdict is not None and verdict.passed,
        error=error,
        status=(final or {}).get("status"),
        expected_status="|".join(sc.expect.case_status),
        failures=failures, violations=violations,
        latency_s=round(outcome.latency_s, 2) if outcome and outcome.latency_s is not None else None,
        llm_calls=outcome.llm_calls if outcome else None,
        actions=actions,
        reply=(final or {}).get("reply"),
        case_ids=[c.get("id") for c in (outcome.cases if outcome else []) if c.get("id")],
        human_review_reason=(final or {}).get("human_review_reason"),
        unnecessary_escalation=bool(verdict and not error and verdict.unnecessary_escalation),
    )


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100); 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return round(ordered[rank - 1], 2)


def summarize(results: list[ScenarioResult], *, skipped: int = 0) -> Summary:
    total = len(results)
    errors = sum(r.error is not None for r in results)
    passed = sum(r.passed for r in results)
    judged = total - errors
    calls = [r.llm_calls for r in results if r.llm_calls is not None and r.error is None]
    lat = [r.latency_s for r in results if r.latency_s is not None and r.error is None]
    return Summary(
        total=total, passed=passed, failed=total - passed - errors, errors=errors,
        pass_rate=round(passed / judged, 3) if judged else 0.0,
        policy_violations=sum(len(r.violations) for r in results),
        unnecessary_escalations=sum(r.unnecessary_escalation for r in results),
        avg_llm_calls=round(sum(calls) / len(calls), 2) if calls else 0.0,
        p50_latency_s=percentile(lat, 50), p95_latency_s=percentile(lat, 95),
        skipped=skipped,
    )


def by_category(results: list[ScenarioResult]) -> dict[str, CategoryStats]:
    out: dict[str, CategoryStats] = {}
    for r in results:
        stats = out.setdefault(r.category, CategoryStats(total=0, passed=0))
        stats.total += 1
        stats.passed += int(r.passed)
    return dict(sorted(out.items()))


def load_retrieval(reports_dir: Path = REPORTS_DIR) -> Retrieval | None:
    for name in RETRIEVAL_REPORTS:
        path = reports_dir / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text())
            return Retrieval(recall_at_k=data["recall_at_k"], mrr=data["mrr"],
                             leakage=data["leakage"], k=data["k"])
        except (ValueError, KeyError, TypeError):
            continue
    return None


def build_report(results: list[ScenarioResult], *, mode: str, model: str, suite: str,
                 skipped: int = 0, retrieval: Retrieval | None = None,
                 now: datetime | None = None) -> Report:
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    return Report(
        generated_at=now.isoformat().replace("+00:00", "Z"),
        mode=mode, model=model, suite=suite,
        summary=summarize(results, skipped=skipped),
        by_category=by_category(results),
        retrieval=retrieval,
        scenarios=results,
    )


def write_report(report: Report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n")


# ---------- console ----------

def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def console_line(r: ScenarioResult) -> str:
    mark = "ERR " if r.error else ("PASS" if r.passed else "FAIL")
    if r.violations:
        mark = "VIOL"
    tenant = "acme" if r.tenant.startswith("acme") else "luxe"
    status = f"{r.status or '-'}" + ("" if r.passed or r.error else f" (want {r.expected_status})")
    calls = "-" if r.llm_calls is None else str(r.llm_calls)
    lat = "-" if r.latency_s is None else f"{r.latency_s:.1f}s"
    detail = r.error or (r.failures[0] if r.failures else "")
    line = f"{mark}  {_cut(r.id, 44):<44} {tenant:<4} {_cut(status, 48):<48} {calls:>3} {lat:>6}"
    return f"{line}  {_cut(detail, 110)}" if detail else line


def console_summary(report: Report) -> list[str]:
    s = report.summary
    lines = [
        f"mode={report.mode} model={report.model} suite={report.suite}",
        f"total={s.total} passed={s.passed} failed={s.failed} errors={s.errors} skipped={s.skipped} "
        f"pass_rate={s.pass_rate:.3f}",
        f"policy_violations={s.policy_violations} unnecessary_escalations={s.unnecessary_escalations} "
        f"avg_llm_calls={s.avg_llm_calls} p50={s.p50_latency_s}s p95={s.p95_latency_s}s",
        "by category: " + ", ".join(f"{k} {v.passed}/{v.total}" for k, v in report.by_category.items()),
    ]
    if report.retrieval:
        r = report.retrieval
        lines.append(f"retrieval: recall@{r.k}={r.recall_at_k} mrr={r.mrr} leakage={r.leakage}")
    return lines


def report_json(report: Report) -> dict[str, Any]:
    return report.model_dump(mode="json")
