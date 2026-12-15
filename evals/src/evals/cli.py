"""`evals replay` scores agent variants on recorded incidents; `evals report` writes EVALS.md.

Model settings (LLM_PROVIDER, LLM_MODEL, the API keys, the budgets) come from the same
environment variables as the agent's, so a replay runs the agent as configured.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from incident_agent.config import Settings
from incident_agent.llm import make_provider
from incident_agent.llm.base import LLMError, LLMProvider
from incident_agent.llm.fake import FakeProvider
from incident_agent.smoke import smoke_script
from incident_agent.topology import load_topology
from pydantic import ValidationError

from evals.fixture import find_fixtures, load_fixture
from evals.replay import ProviderFailedError, Session, fixture_names, replay_all
from evals.report import (
    Report,
    git_commit,
    load_report,
    render,
    report_path,
    save_report,
)
from evals.scoring import load_prices
from evals.variants import VARIANTS, parse_variants

ROOT = Path(__file__).resolve().parents[3]
EVALS = ROOT / "evals"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "replay":
            return asyncio.run(_replay(args))
        return _report(args)
    # LLMError here is a provider that cannot be built (a missing key, say); one that
    # fails mid-session is handled in _replay.
    except (ValueError, ValidationError, OSError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evals", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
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


async def _replay(args: argparse.Namespace) -> int:
    if args.repeats < 1:
        raise ValueError("--repeats must be at least 1")
    variants = parse_variants(args.variants)
    settings = Settings.from_env()
    if args.provider:
        settings = settings.model_copy(update={"llm_provider": args.provider})
    paths = find_fixtures(args.fixtures)
    if not paths:
        raise ValueError(f"no fixtures under {args.fixtures} (record some with make eval-live)")
    fixtures = [load_fixture(path) for path in paths]
    new_provider = _providers(settings)
    probe = new_provider()
    if args.resume:
        report, path = load_report(args.resume), args.resume
        if (report.provider, report.model) != (probe.name, probe.model):
            raise ValueError(
                f"{path} was made with {report.provider}/{report.model}, "
                f"not {probe.name}/{probe.model}"
            )
    else:
        now = datetime.now(UTC).replace(microsecond=0)
        path = report_path(args.reports, now, "replay")
        report = Report(
            created_at=now,
            git_commit=git_commit(ROOT),
            mode="replay",
            provider=probe.name,
            model=probe.model,
            variants=[v.name for v in variants],
            fixtures=fixture_names(paths, ROOT),
            results=[],
        )
        # Saved before the first run, so even a session that fails at once can be resumed.
        save_report(report, path)
    session = Session(
        services=load_topology(ROOT / "topology.yaml").nodes,
        budget=settings.budget(),
        prices=load_prices(EVALS / "prices.yaml"),
        new_provider=new_provider,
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
            session,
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
