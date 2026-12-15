import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from incident_agent.config import Settings

from evals import cli
from evals.cli import ROOT, main
from evals.fixture import save_fixture
from evals.report import Report, git_commit, load_report, render, report_path, save_report
from evals.scoring import Result

from conftest import Broken, make_fixture

CREATED = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)


def result(**changes: Any) -> Result:
    data: dict[str, Any] = {
        "run_id": "provider-errors-20261215T100000Z",
        "scenario_id": "provider-errors",
        "variant": "V3",
        "repeat": 1,
        "mode": "replay",
        "provider": "gemini",
        "model": "m",
        "outcome": "diagnosed",
        "error": None,
        "root_cause_service": "payment-provider-sim",
        "category": "external_provider_degraded",
        "alternative": None,
        "confidence_submitted": 0.9,
        "confidence_after_check": 0.9,
        "needs_human": False,
        "truth_service": "payment-provider-sim",
        "truth_category": "external_provider_degraded",
        "red_herring": None,
        "service_correct": True,
        "category_correct": True,
        "root_cause_correct": True,
        "top2_correct": True,
        "fell_for_herring": None,
        "evidence_items": 2,
        "evidence_unverified": 0,
        "steps": 4,
        "tool_calls": 3,
        "repairs": 0,
        "budget_exhausted": None,
        "input_tokens": 9_000,
        "output_tokens": 300,
        "estimated_cost_usd": 0.0035,
        "duration_s": 20.0,
        "replay_exact": 3,
        "replay_closest": 0,
        "replay_missed": 0,
    }
    data.update(changes)
    return Result.model_validate(data)


def report(results: list[Result], mode: str = "replay") -> Report:
    return Report.model_validate(
        {
            "created_at": CREATED,
            "git_commit": "abc1234",
            "mode": mode,
            "provider": "gemini",
            "model": "m",
            "variants": ["V0", "V3"],
            "fixtures": [],
            "results": [r.model_dump() for r in results],
        }
    )


WRONG_V0 = {
    "variant": "V0",
    "root_cause_service": "notification-service",
    "category": "bad_deploy",
    "service_correct": False,
    "category_correct": False,
    "root_cause_correct": False,
    "top2_correct": False,
    "red_herring": "notification-service",
    "fell_for_herring": True,
    "needs_human": True,
    "evidence_items": 0,
    "replay_exact": 0,
}


def test_render_tables_and_failures() -> None:
    replayed = report(
        [
            result(),
            result(**WRONG_V0),
            result(
                **{
                    **WRONG_V0,
                    "repeat": 2,
                    "fell_for_herring": False,
                    "needs_human": False,
                    "top2_correct": True,
                    "alternative": "payment-provider-sim/external_provider_degraded",
                    "evidence_items": 2,
                    "evidence_unverified": 1,
                }
            ),
            result(
                variant="V3",
                repeat=2,
                outcome="failed",
                error="no diagnosis within 300s | budget",
                root_cause_service=None,
                category=None,
                service_correct=False,
                category_correct=False,
                root_cause_correct=False,
                top2_correct=False,
                replay_missed=2,
            ),
        ]
    )
    live = report([result(mode="live", from_alert_s=50.0, from_injection_s=260.0)], mode="live")
    live.undetected.append("memory-leak-inventory-20261215T120000Z")
    text = render([live, replayed], ["evals/reports/a.json", "evals/reports/b.json"])
    assert text.startswith("# Evaluation results\n")
    assert "Do not edit by hand" in text and "`evals/reports/b.json`" in text
    assert "## Live runs" in text and "## Replay runs" in text
    assert "## Faults the alerting missed" in text
    assert "- `memory-leak-inventory-20261215T120000Z`" in text
    assert text.index("## Live runs") < text.index("## Replay runs")
    assert "| V3: V2 + evidence verification" in text
    assert "| 1/2 (50% [" in text  # V3 replay root cause
    assert "| 1/2 (50% [" in text  # V0 red-herring resistance
    assert "| V3 | 50.0 s / 50.0 s | 260.0 s / 260.0 s |" in text
    assert "| provider-errors | 0/2 | 1/2 |" in text
    assert "alternative right (payment-provider-sim/external_provider_degraded)" in text
    assert "1/2 evidence unverified" in text
    assert "named the red herring; flagged for a human" in text
    assert "no diagnosis within 300s \\| budget" in text
    assert "| 2/8 |" in text  # V3 replay misses: 2 of the 3 + 5 calls


def test_render_when_nothing_failed() -> None:
    text = render([report([result()])], ["r.json"])
    assert "Every run found the root cause." in text
    assert "From alert" not in text and "| – |" not in text


def test_report_files(tmp_path: Path) -> None:
    path = report_path(tmp_path / "reports", CREATED, "replay")
    assert path.name == "20261215T093000Z-replay.json"
    original = report([result()])
    save_report(original, path)
    assert load_report(path) == original
    assert not path.with_suffix(".tmp").exists()
    assert git_commit(ROOT)


def test_cli_replays_with_the_fake_model_and_writes_evals_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    save_fixture(make_fixture(), tmp_path / "fixtures/provider-errors/one.json.gz")
    reports = tmp_path / "reports"
    args = ["replay", "--fixtures", str(tmp_path / "fixtures"), "--reports", str(reports)]
    assert main([*args, "--provider", "fake", "--variants", "V0,V3"]) == 0
    (path,) = reports.glob("*-replay.json")
    data = json.loads(path.read_text())
    assert (data["provider"], data["model"]) == ("fake", "scripted")
    assert [r["variant"] for r in data["results"]] == ["V0", "V3"]
    # The smoke script answers payment-service whatever the incident: wrong here.
    assert not any(r["root_cause_correct"] for r in data["results"])
    assert "replaying 1 incidents x 2 variants" in capsys.readouterr().out

    # Resuming adds only what is missing.
    assert main([*args, "--provider", "fake", "--variants", "V0,V1,V3", "--resume", str(path)]) == 0
    assert [r.variant for r in load_report(path).results] == ["V0", "V3", "V1"]

    out = tmp_path / "EVALS.md"
    assert main(["report", str(path), "--out", str(out)]) == 0
    assert "## Replay runs" in out.read_text()


def test_cli_refuses_bad_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    empty = ["replay", "--fixtures", str(fixtures), "--reports", str(tmp_path / "r")]
    assert main(empty) == 2
    assert "no fixtures" in capsys.readouterr().err
    assert main([*empty, "--variants", "V7"]) == 2
    assert main([*empty, "--repeats", "0"]) == 2
    save_fixture(make_fixture(), fixtures / "f.json")
    other = tmp_path / "r" / "other.json"
    save_report(report([result()]), other)
    capsys.readouterr()
    assert main([*empty, "--resume", str(other)]) == 2
    assert "made with gemini/m" in capsys.readouterr().err
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert main(empty) == 2
    assert "needs GEMINI_API_KEY" in capsys.readouterr().err


def test_cli_stops_on_a_provider_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_providers", lambda settings: Broken)
    save_fixture(make_fixture(), tmp_path / "fixtures/f.json")
    args = ["replay", "--fixtures", str(tmp_path / "fixtures"), "--reports", str(tmp_path / "r")]
    assert main([*args, "--variants", "V0"]) == 1
    assert "Continue later with --resume" in capsys.readouterr().err
    (path,) = (tmp_path / "r").glob("*.json")
    assert load_report(path).results == []


def test_a_real_provider_is_built_once_and_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    # One provider, so every investigation in a session shares its rate limiter.
    monkeypatch.setenv("GEMINI_API_KEY", "test-" + "k" * 8)
    settings = Settings.from_env().model_copy(update={"llm_provider": "gemini"})
    new = cli._providers(settings)
    assert new() is new()
    assert new().name == "gemini"
