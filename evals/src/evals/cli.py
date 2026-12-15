"""`evals live` records incidents from the running stack, `evals replay` scores agent
variants on recorded incidents, and `evals report` writes EVALS.md.

Model settings (LLM_PROVIDER, LLM_MODEL, the API keys, the budgets) come from the same
environment variables as the agent's, so a replay runs the agent as configured.
"""

import argparse
import asyncio
import signal
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
from chaos.cli import live_runner
from chaos.runner import ChaosError
from chaos.scenario import Scenario, ScenarioError, load_scenarios
from incident_agent.config import Settings
from incident_agent.llm import make_provider
from incident_agent.llm.base import LLMError, LLMProvider
from incident_agent.llm.fake import FakeProvider
from incident_agent.smoke import smoke_script
from incident_agent.tools import McpTools
from incident_agent.topology import load_topology
from pydantic import ValidationError

from evals.fixture import find_fixtures, load_fixture
from evals.live import Alertmanager, LiveRecorder
from evals.replay import ProviderFailedError, Session, fixture_names, replay_all
from evals.report import (
    Mode,
    Report,
    git_commit,
    load_report,
    render,
    report_path,
    save_report,
)
from evals.scoring import Result, load_prices
from evals.variants import VARIANTS, Variant, parse_variants

ROOT = Path(__file__).resolve().parents[3]
EVALS = ROOT / "evals"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "live":
            return _live(args)
        if args.command == "replay":
            return asyncio.run(_replay(args))
        return _report(args)
    # LLMError here is a provider that cannot be built (a missing key, say); one that
    # fails mid-session is handled where the session runs.
    except (ValueError, ValidationError, OSError, LLMError, ScenarioError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evals", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("live", help="inject scenarios into the running stack and record")
    live.add_argument("scenarios", nargs="*", help="scenario ids (default: every scenario)")
    live.add_argument("--runs", type=int, default=1, help="runs per scenario")
    live.add_argument("--variants", default="V3", help="variants to investigate live")
    live.add_argument("--rate", type=int, default=2, help="orders per second during a run")
    live.add_argument("--provider", help="override LLM_PROVIDER (fake needs no key)")
    live.add_argument("--append", type=Path, help="add to this live report")
    live.add_argument("--fixtures", type=Path, default=EVALS / "fixtures")
    live.add_argument("--reports", type=Path, default=EVALS / "reports")
    live.add_argument("--mcp-url", default="http://127.0.0.1:8087/mcp")
    live.add_argument("--alertmanager-url", default="http://127.0.0.1:9093")
    replay = commands.add_parser("replay", help="run variants against recorded incidents")
    replay.add_argument("--fixtures", type=Path, default=EVALS / "fixtures")
    replay.add_argument("--variants", default=",".join(VARIANTS), help="e.g. V0,V3")
    replay.add_argument("--repeats", type=int, default=1, help="runs per incident and variant")
    replay.add_argument("--provider", help="override LLM_PROVIDER (fake needs no key)")
    replay.add_argument("--resume", type=Path, help="a report to continue")
    replay.add_argument("--reports", type=Path, default=EVALS / "reports")
    report = commands.add_parser("report", help="write EVALS.md from reports")
    report.add_argument("reports", type=Path, nargs="+")
    report.add_argument("--out", type=Path, default=ROOT / "EVALS.md")
    return parser


def _live(args: argparse.Namespace) -> int:
    if args.runs < 1:
        raise ValueError("--runs must be at least 1")
    variants = parse_variants(args.variants)
    catalog = load_scenarios(ROOT / "chaos" / "scenarios")
    ids = [i for name in args.scenarios for i in name.replace(",", " ").split()] or list(catalog)
    if unknown := [i for i in ids if i not in catalog]:
        raise ValueError(f"no scenario {', '.join(unknown)}; see `make chaos`")
    scenarios: list[Scenario] = [catalog[i] for i in ids]
    settings = _settings(args.provider)
    new_provider = _providers(settings)
    probe = new_provider()
    report, path = _start_report(args.append, args.reports, "live", probe, variants, [])
    # SIGTERM reverts like Ctrl-C (as `chaos run` does): both raise KeyboardInterrupt.
    signal.signal(signal.SIGTERM, _raise_interrupt)
    print(
        f"{len(scenarios)} scenarios x {args.runs} runs, investigated live by "
        f"{', '.join(v.name for v in variants)} with {probe.name}/{probe.model}; "
        f"report: {path}",
        flush=True,
    )
    with httpx.Client(timeout=3.0) as http:
        recorder = LiveRecorder(
            live_runner(http, lambda line: print(line, flush=True)),
            Alertmanager(http, args.alertmanager_url),
            McpTools(args.mcp_url, timeout_s=settings.tool_timeout_s),
            _session(settings, new_provider),
            variants,
            args.fixtures,
            log=lambda line: print(line, flush=True),
        )
        try:
            for scenario in scenarios:
                for run in range(1, args.runs + 1):
                    print(f"== {scenario.id} (run {run} of {args.runs})", flush=True)
                    live = recorder.run(scenario, args.rate)
                    if live.fixture_path is not None:
                        report.fixtures.append(fixture_names([live.fixture_path], ROOT)[0])
                    if live.undetected:
                        report.undetected.append(live.run_id)
                    report.results.extend(live.results)
                    save_report(report, path)
                    for result in live.results:
                        print(f"   {result.variant}: " + _verdict(result), flush=True)
        except ProviderFailedError as exc:
            save_report(report, path)
            print(
                f"stopped after reverting: the model provider failed ({exc}). The fixture was "
                f"saved; continue later with --append {path}",
                file=sys.stderr,
            )
            return 1
        except ChaosError as exc:
            print(f"stopped: {exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("interrupted (the fault was reverted)", file=sys.stderr)
            return 130
        except httpx.HTTPError as exc:
            print(f"error: {exc} (is the stack up? make up-eval)", file=sys.stderr)
            return 2
        finally:
            recorder.close()
    print(f"done: {len(report.results)} results, {len(report.fixtures)} fixtures in {path}")
    return 0


def _verdict(result: Result) -> str:
    right = "right" if result.root_cause_correct else "wrong"
    answer = (
        f"{result.root_cause_service}/{result.category}"
        if result.root_cause_service
        else result.error
    )
    return f"{right} ({answer}), {result.from_alert_s} s after the first alert"


def _raise_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


async def _replay(args: argparse.Namespace) -> int:
    if args.repeats < 1:
        raise ValueError("--repeats must be at least 1")
    variants = parse_variants(args.variants)
    settings = _settings(args.provider)
    paths = find_fixtures(args.fixtures)
    if not paths:
        raise ValueError(f"no fixtures under {args.fixtures} (record some with make eval-live)")
    fixtures = [load_fixture(path) for path in paths]
    new_provider = _providers(settings)
    probe = new_provider()
    report, path = _start_report(
        args.resume, args.reports, "replay", probe, variants, fixture_names(paths, ROOT)
    )
    print(
        f"replaying {len(fixtures)} incidents x {len(variants)} variants with "
        f"{probe.name}/{probe.model}; results go to {path}",
        flush=True,
    )
    try:
        ran = await replay_all(
            fixtures,
            variants,
            args.repeats,
            _session(settings, new_provider),
            report,
            lambda r: save_report(r, path),
            lambda line: print(line, flush=True),
        )
    except ProviderFailedError as exc:
        print(
            f"stopped: the model provider failed ({exc}); nothing was scored for that run. "
            f"Continue later with --resume {path}",
            file=sys.stderr,
        )
        return 1
    print(f"done: {ran} new runs, {len(report.results)} in {path}")
    return 0


def _settings(provider: str | None) -> Settings:
    settings = Settings.from_env()
    return settings.model_copy(update={"llm_provider": provider}) if provider else settings


def _session(settings: Settings, new_provider: Callable[[], LLMProvider]) -> Session:
    return Session(
        services=load_topology(ROOT / "topology.yaml").nodes,
        budget=settings.budget(),
        prices=load_prices(EVALS / "prices.yaml"),
        new_provider=new_provider,
    )


def _start_report(
    existing: Path | None,
    directory: Path,
    mode: Mode,
    probe: LLMProvider,
    variants: Sequence[Variant],
    fixtures: list[str],
) -> tuple[Report, Path]:
    """Continue `existing`, or start a report and save it at once, so even a session that
    fails before its first result can be continued."""
    if existing is not None:
        report = load_report(existing)
        if report.mode != mode:
            raise ValueError(f"{existing} is a {report.mode} report, not a {mode} one")
        if (report.provider, report.model) != (probe.name, probe.model):
            raise ValueError(
                f"{existing} was made with {report.provider}/{report.model}, "
                f"not {probe.name}/{probe.model}"
            )
        return report, existing
    now = datetime.now(UTC).replace(microsecond=0)
    path = report_path(directory, now, mode)
    report = Report(
        created_at=now,
        git_commit=git_commit(ROOT),
        mode=mode,
        provider=probe.name,
        model=probe.model,
        variants=[v.name for v in variants],
        fixtures=fixtures,
        results=[],
    )
    save_report(report, path)
    return report, path


def _providers(settings: Settings) -> Callable[[], LLMProvider]:
    if settings.llm_provider == "fake":
        return lambda: FakeProvider(smoke_script())
    provider = make_provider(
        settings.llm_provider,
        model=settings.llm_model,
        gemini_api_key=settings.gemini_api_key,
        anthropic_api_key=settings.anthropic_api_key,
        ollama_url=settings.ollama_url,
        requests_per_minute=settings.llm_requests_per_minute,
        timeout_s=settings.llm_timeout_s,
        max_output_tokens=settings.llm_max_output_tokens,
    )
    return lambda: provider


def _report(args: argparse.Namespace) -> int:
    reports = [load_report(path) for path in args.reports]
    sources = [
        str(p.resolve().relative_to(ROOT)) if p.resolve().is_relative_to(ROOT) else str(p)
        for p in args.reports
    ]
    args.out.write_text(render(reports, sources))
    print(f"wrote {args.out} from {len(reports)} report(s)")
    return 0
