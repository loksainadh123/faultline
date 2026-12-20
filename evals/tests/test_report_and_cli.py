import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from incident_agent.config import Settings
from incident_agent.diagnosis import SUBMIT_TOOL
from incident_agent.llm.fake import FakeProvider, calls
from mcp_observability.embeddings import HashingEmbedder

from evals import cli
from evals.cli import ROOT, main
from evals.fixture import save_fixture
from evals.report import Report, git_commit, load_report, render, report_path, save_report
from evals.scoring import Result

from conftest import Broken, make_fixture, recorded

CREATED = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)
GUESS = [
    calls(
        (
            SUBMIT_TOOL,
            {
                "root_cause_service": "payment-service",
                "category": "resource_exhaustion",
                "confidence": 0.3,
                "summary": "A guess.",
                "evidence": [],
                "suggested_action": "Look.",
                "needs_human": True,
            },
        )
    )
]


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
        "replay_computed": 0,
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
                    "quotes_cut": 1,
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
    assert "1 quote(s) cut to 200 characters; 1/2 evidence unverified" in text
    assert "named the red herring; flagged for a human" in text
    assert "no diagnosis within 300s \\| budget" in text
    assert "| 2/8 | 0/8 |" in text  # V3 replay misses: 2 of the 3 + 5 calls; none computed


def test_computed_runbook_searches() -> None:
    text = render([report([result(replay_exact=2, replay_computed=3)])], ["r.json"])
    assert "| 0/5 | 3/5 |" in text
    # A replay made before runbook searches were computed has no such count.
    old = render([report([result(replay_computed=None)])], ["r.json"])
    assert "| 0/3 | – |" in old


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


def test_index_runbooks_builds_keeps_and_checks_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_embedder", lambda key: HashingEmbedder())
    fixtures = tmp_path / "fixtures"
    save_fixture(make_fixture(), fixtures / "f.json")
    args = ["index-runbooks", "--fixtures", str(fixtures), "--runbook-index", str(tmp_path / "ix")]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "embedded 70 runbook sections" in out and "recorded runbook searches: 0" in out
    assert main(args) == 0
    assert "matches every runbook section; kept" in capsys.readouterr().out

    # A recording the snapshot does not reproduce fails the check.
    wrong = recorded(
        "search_runbooks", {"query": "consumer lag"}, '{"tool_call_id":"tc_1","hits":[]}'
    )
    save_fixture(make_fixture(calls=[wrong]), fixtures / "g.json")
    assert main(args) == 1
    assert "differs:" in capsys.readouterr().out
    assert (tmp_path / "ix" / "queries.json").exists()

    # A real model's replay embeds a new question and adds it to the cache.
    def provider() -> FakeProvider:
        return FakeProvider([calls(("search_runbooks", {"query": "pool exhausted"})), *GUESS])

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setattr(cli, "_providers", lambda settings: provider)
    replay = ["replay", "--fixtures", str(fixtures), "--reports", str(tmp_path / "r")]
    assert main([*replay, "--variants", "V3", "--runbook-index", str(tmp_path / "ix")]) == 0
    out = capsys.readouterr().out
    assert "1 computed runbook searches" in out and "1 new runbook questions added" in out
    queries = json.loads((tmp_path / "ix" / "queries.json").read_text())
    assert "pool exhausted" in queries["vectors"]


def test_index_runbooks_and_replay_need_their_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert main(["index-runbooks", "--runbook-index", str(tmp_path)]) == 2
    assert "needs GEMINI_API_KEY" in capsys.readouterr().err
    save_fixture(make_fixture(), tmp_path / "fixtures/f.json")
    replay = ["replay", "--fixtures", str(tmp_path / "fixtures"), "--provider", "fake"]
    assert main([*replay, "--runbook-index", str(tmp_path / "none")]) == 2
    assert "no runbook index" in capsys.readouterr().err


def test_without_a_key_new_runbook_questions_stay_misses() -> None:
    assert cli._embedder("") is None
    embedder = cli._embedder("test-" + "k" * 8)
    assert embedder is not None and embedder.model == "gemini-embedding-2/768"


def test_a_real_provider_is_built_once_and_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    # One provider, so every investigation in a session shares its rate limiter.
    monkeypatch.setenv("GEMINI_API_KEY", "test-" + "k" * 8)
    settings = Settings.from_env().model_copy(update={"llm_provider": "gemini"})
    new = cli._providers(settings)
    assert new() is new()
    assert new().name == "gemini"


def test_reports_from_different_commits_get_their_own_sections() -> None:
    before = report([result(**WRONG_V0)])
    after = report([result(), result(**WRONG_V0)]).model_copy(
        update={"git_commit": "def5678", "created_at": CREATED + timedelta(days=1)}
    )
    text = render([after, before], ["a.json", "b.json"])
    first = text.index("## Replay runs at commit abc1234")
    assert first < text.index("## Replay runs at commit def5678")
    assert "Root cause right, per scenario (replay at def5678):" in text
    assert "| replay at abc1234 | V0 |" in text and "| replay at def5678 | V0 |" in text
    # One commit per mode keeps the plain heading.
    assert "## Replay runs\n" in render([before], ["b.json"])
