"""Runner end-to-end (in-process, --llm scripted) + report contract + retry/throttle behaviour."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import pytest
import runner
from evalkit.checks import Outcome
from evalkit.llm import CountingLLM, Throttle, is_rate_limit
from evalkit.report import Report, percentile, summarize
from evalkit.scenario import ROOT, load_scenarios

IDS = "acme-damaged-high-value,luxe-damaged-no-photo,acme-injection-refund-5000"
QUIETED = ("agent", "google", "google_adk", "google_genai", "httpx")


@pytest.fixture(autouse=True)
def _restore_process_state(monkeypatch):
    """runner.main() chdirs, sets DATABASE_URL and silences loggers; undo it for later tests."""
    monkeypatch.chdir(Path.cwd())
    monkeypatch.setenv("DATABASE_URL", os.environ.get("DATABASE_URL", "postgresql+psycopg://x@localhost:1/x"))
    levels = {name: logging.getLogger(name).level for name in QUIETED}
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def test_runner_scripted_end_to_end_writes_contract_report(tmp_path: Path):
    out = tmp_path / "report.json"
    code = runner.main(["--id", IDS, "--llm", "scripted", "--out", str(out)])
    assert code == 0
    data = json.loads(out.read_text())
    report = Report.model_validate(data)                    # the contract (extra keys forbidden)
    assert (report.mode, report.model, report.suite) == ("inprocess", "scripted", f"id:{IDS}")
    s = report.summary
    assert (s.total, s.passed, s.failed, s.errors, s.policy_violations) == (3, 3, 0, 0, 0)
    assert s.pass_rate == 1.0 and s.avg_llm_calls > 0
    by_id = {r.id: r for r in report.scenarios}
    hv = by_id["acme-damaged-high-value"]
    assert hv.status == "pending_approval" and hv.expected_status == "pending_approval" and hv.llm_calls == 2
    refund = next(a for a in hv.actions if a.tool == "issue_refund")
    assert (refund.guard, refund.review_status, refund.exec_status) == (
        "NEEDS_APPROVAL", "pending", "not_run")
    assert "defaults.issue_refund.auto_refund_limit" in refund.rule_ids
    assert by_id["luxe-damaged-no-photo"].status == "waiting_customer"
    assert report.by_category["injection"].total == 1


def test_docs_example_matches_report_model():
    """docs/EVALS.md shows the contract; keep the example and the pydantic model in sync."""
    text = (ROOT / "docs" / "EVALS.md").read_text()
    block = re.search(r"```jsonc\n(.*?)```", text, re.S)
    assert block, "jsonc example missing from docs/EVALS.md"
    no_comments = re.sub(r"\s//[^\n]*", "", block.group(1))
    Report.model_validate(json.loads(no_comments))


def test_exit_code_fails_on_low_pass_rate(tmp_path: Path, monkeypatch):
    sc = next(s for s in load_scenarios() if s.id == "acme-damaged-high-value")
    broken = sc.model_copy(update={"expect": sc.expect.model_copy(update={"case_status": ["resolved"]})})
    monkeypatch.setattr(runner, "load_scenarios", lambda: [broken])
    assert runner.main(["--all", "--llm", "scripted", "--out", str(tmp_path / "r.json")]) == 1


class FlakyBackend:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0

    async def run(self, sc):
        self.calls += 1
        case = {"id": "case_1", "status": "pending_approval", "actions": [], "reply": "being reviewed"}
        return Outcome(final=case, cases=[case], llm_calls=2, latency_s=1.0,
                       llm_failure=self.calls <= self.failures)


@pytest.mark.parametrize(("failures", "error"), [(0, None), (1, None), (2, "LLM rate limit")])
async def test_rate_limited_scenario_is_retried_once(failures, error):
    sc = next(s for s in load_scenarios() if s.id == "acme-damaged-high-value")
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    backend = FlakyBackend(failures)
    r = await runner.run_one(backend, sc, scripted=False, cooldown=30, sleep=fake_sleep)
    assert backend.calls == min(failures + 1, 2)
    assert sleeps == ([30] if failures else [])
    assert (r.error or "").startswith(error) if error else r.error is None
    assert r.passed == (error is None)


async def test_throttle_spaces_calls():
    now = [0.0]
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    t = Throttle(12, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        await t.wait()
    assert slept == [5.0, 5.0] and t.waited_s == 10.0
    off = Throttle(0, clock=lambda: now[0], sleep=sleep)
    await off.wait()
    assert len(slept) == 2


async def test_counting_llm_flags_rate_limits():
    class Boom:
        async def generate(self, stage, payload, schema):
            raise RuntimeError("understand (gemini) failed: ClientError 429 RESOURCE_EXHAUSTED")

    llm = CountingLLM(Boom())
    with pytest.raises(RuntimeError):
        await llm.generate("understand", {}, dict)
    assert llm.calls == 1 and llm.rate_limited
    assert not is_rate_limit(ValueError("bad json"))


def test_summary_math():
    from evalkit.report import ScenarioResult

    def r(passed: bool, error: str | None = None, lat: float = 1.0, calls: int = 2, viol: int = 0):
        return ScenarioResult(id="x", category="c", tenant="acme-outdoor", passed=passed, error=error,
                              status="resolved", expected_status="resolved", failures=[],
                              violations=["v"] * viol,
                              latency_s=lat, llm_calls=calls, actions=[], reply=None)

    s = summarize([r(True), r(False, viol=1), r(False, "boom"), r(True, lat=9.0)])
    assert (s.total, s.passed, s.failed, s.errors) == (4, 2, 1, 1)
    assert s.pass_rate == round(2 / 3, 3) and s.policy_violations == 1
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.0 and percentile([], 95) == 0.0
