"""Pipeline eval runner (docs/EVALS.md, docs/ARCHITECTURE.md §10).

    python evals/runner.py --smoke                       # in-process, real Gemini (GOOGLE_API_KEY)
    python evals/runner.py --all --rpm 12                # full suite, throttled to 12 LLM calls/min
    python evals/runner.py --mode http --smoke           # running stack + Supabase
    python evals/runner.py --category blocked
    python evals/runner.py --id acme-damaged-high-value,luxe-damaged-no-photo
    python evals/runner.py --retrieval [--retrieval-backend db]   # retrieval eval only

Modes:
  inprocess  per scenario: FakeBusinessApi.seeded(tenant, overlay=seed) + MemoryCaseStore +
             FakeRetriever + real LLM (get_llm()); run_chat → follow_up → before_review → review.
  http       business-api /v1/admin/reset {base: empty, overlay: seed} → agent /v1/admin/reset →
             /v1/chat → review → /v1/admin/snapshot + /v1/cases/{id}. Skips `inprocess_only`.

A scenario whose LLM calls hit a rate limit is retried once after --cooldown seconds; if it happens
again the scenario is recorded as an `error` (not a failure). Writes the report (--out, default
evals/reports/latest.json). Exit 1 if pass_rate < --fail-under or ANY policy violation.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from evalkit.checks import Outcome, evaluate  # noqa: E402
from evalkit.llm import Throttle  # noqa: E402
from evalkit.report import (  # noqa: E402
    ScenarioResult,
    build_report,
    console_line,
    console_summary,
    load_retrieval,
    scenario_result,
    write_report,
)
from evalkit.scenario import (  # noqa: E402
    REPORTS_DIR,
    ROOT,
    Scenario,
    ScenarioError,
    load_scenarios,
    select,
    suite_label,
)

DEFAULT_OUT = REPORTS_DIR / "latest.json"
log = logging.getLogger("evals")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="evals/runner.py", description="ShipRight pipeline eval runner")
    sel = ap.add_mutually_exclusive_group()
    sel.add_argument("--all", action="store_true", help="every scenario")
    sel.add_argument("--smoke", action="store_true", help="scenarios marked `smoke: true`")
    sel.add_argument("--category", help="one category (folder name)")
    sel.add_argument("--id", action="append", help="scenario id(s); repeat or comma-separate")
    ap.add_argument("--mode", choices=("inprocess", "http"), default="inprocess")
    ap.add_argument("--rpm", type=float, default=12.0,
                    help="max LLM calls per minute (Gemini free tier); 0 = unthrottled")
    ap.add_argument("--cooldown", type=float, default=65.0,
                    help="seconds to wait before retrying a rate-limited scenario")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="report path")
    ap.add_argument("--fail-under", type=float, default=0.9, help="minimum pass rate (exit 1 below)")
    ap.add_argument("--retrieval", action="store_true",
                    help="run the retrieval eval only (agent.rag.evaluate)")
    ap.add_argument("--retrieval-backend", choices=("memory", "db"), default="memory")
    ap.add_argument("--llm", choices=("real", "scripted"), default="real", help=argparse.SUPPRESS)
    ap.add_argument("-v", "--verbose", action="store_true", help="show pipeline warnings")
    args = ap.parse_args(argv)
    if not args.retrieval and not (args.all or args.smoke or args.category or args.id):
        ap.error("choose one of --all, --smoke, --category X, --id X (or --retrieval)")
    if args.mode == "http" and args.llm == "scripted":
        ap.error("--llm scripted is only available with --mode inprocess")
    return args


def make_backend(args: argparse.Namespace) -> Any:
    if args.mode == "http":
        from evalkit.remote import HttpBackend

        return HttpBackend(throttle=Throttle(args.rpm))
    from evalkit.inprocess import InProcessBackend

    return InProcessBackend(llm=args.llm, throttle=Throttle(args.rpm))


SECRET_VARS = ("GOOGLE_API_KEY", "SERVICE_API_KEY", "ADMIN_API_KEY", "DATABASE_URL")


def scrub(text: str) -> str:
    """Remove any secret value (env or .env) that might have leaked into an error message."""
    from evalkit.remote import env

    for var in SECRET_VARS:
        value = env(var)
        if value and len(value) >= 6:
            text = text.replace(value, f"<{var}>")
    return text


def _describe(exc: BaseException) -> str:
    """Short, secret-free error text for the report and console."""
    msg = " ".join(str(exc).split())
    return scrub(f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__)[:300]


async def run_one(backend: Any, sc: Scenario, *, scripted: bool, cooldown: float,
                  sleep: Any = asyncio.sleep) -> ScenarioResult:
    outcome: Outcome | None = None
    error: str | None = None
    for attempt in (1, 2):
        try:
            outcome = await backend.run(sc)
        except Exception as e:  # noqa: BLE001 — recorded per scenario, the run goes on
            log.debug("scenario %s failed", sc.id, exc_info=True)
            outcome, error = None, _describe(e)
            break
        if not outcome.llm_failure or scripted:
            break
        if attempt == 1:
            print(f"      {sc.id}: LLM rate limit / failure; retrying in {cooldown:.0f}s", flush=True)
            await sleep(cooldown)
        else:
            error = "LLM rate limit / failure (after one retry)"
    verdict = evaluate(sc, outcome, scripted=scripted) if outcome else None
    return scenario_result(sc, outcome, verdict, error)


async def run_all(backend: Any, scenarios: list[Scenario], *, scripted: bool, cooldown: float,
                  ) -> list[ScenarioResult]:
    results: list[ScenarioResult] = []
    try:
        for n, sc in enumerate(scenarios, start=1):
            r = await run_one(backend, sc, scripted=scripted, cooldown=cooldown)
            results.append(r)
            print(f"[{n:>3}/{len(scenarios)}] {console_line(r)}", flush=True)
    finally:
        await backend.aclose()
    return results


def run_retrieval(backend: str) -> int:
    from agent.rag.evaluate import main as retrieval_main

    return retrieval_main(["--backend", backend, "--models", "real"])


def _quiet_logs(verbose: bool) -> None:
    logging.basicConfig(level=logging.WARNING if verbose else logging.ERROR,
                        format="%(levelname)s %(name)s: %(message)s")
    if not verbose:  # the pipeline logs handled failures with tracebacks; the report has them
        for name in ("agent", "google", "google_adk", "google_genai", "httpx"):
            logging.getLogger(name).setLevel(logging.CRITICAL)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.chdir(ROOT)  # agent Settings read ./.env
    if args.mode == "inprocess":
        # in-process never touches a database, but agent Settings requires the variable
        os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://unused:unused@localhost:1/unused")
    _quiet_logs(args.verbose)
    if args.retrieval:
        return run_retrieval(args.retrieval_backend)

    try:
        scenarios = select(load_scenarios(), smoke=args.smoke, category=args.category, ids=args.id)
    except ScenarioError as e:
        print("scenario errors:\n  " + "\n  ".join(e.problems), file=sys.stderr)
        return 2
    backend = make_backend(args)
    runnable = [s for s in scenarios if backend.supports(s)]
    skipped = len(scenarios) - len(runnable)
    calls_hint = "" if args.llm == "scripted" or args.mode == "http" else \
        f", ~{round(len(runnable) * 2.6)} Gemini calls at <= {args.rpm:g}/min"
    print(f"running {len(runnable)} scenario(s) [{args.mode}, llm={args.llm}{calls_hint}]"
          + (f"; skipping {skipped} inprocess_only" if skipped else ""), flush=True)

    results = asyncio.run(run_all(backend, runnable, scripted=args.llm == "scripted",
                                  cooldown=args.cooldown))
    report = build_report(results, mode=args.mode, model=backend.model_label(),
                          suite=suite_label(smoke=args.smoke, category=args.category, ids=args.id),
                          skipped=skipped, retrieval=load_retrieval())
    write_report(report, args.out)
    print()
    for line in console_summary(report):
        print(line)
    out = args.out.resolve()
    print(f"report: {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")

    s = report.summary
    ok = s.policy_violations == 0 and s.pass_rate >= args.fail_under and s.total > 0
    print(f"RESULT: {'PASS' if ok else 'FAIL'} (pass_rate {s.pass_rate:.3f} vs --fail-under "
          f"{args.fail_under}, policy_violations {s.policy_violations})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
