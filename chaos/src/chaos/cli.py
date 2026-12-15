"""``chaos``: list, run, inject and revert failure scenarios against the local stack.

    chaos list                  the scenarios and their ground truth
    chaos run <id> [--rate N]   baseline, inject, wait for the signals, revert, recover
    chaos inject <id>           inject only and leave it on (undo with chaos revert)
    chaos revert [--all]        undo the active scenario; --all also resets every
                                Toxiproxy proxy and stops the load generator
    chaos status                the active scenario, toxics, and signals present now

The stack must be up in chaos mode (make up-chaos). Exit codes: 0 passed or done,
1 the scenario failed its checks or a revert failed, 2 bad usage or setup.
"""

import argparse
import json
import os
import signal
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from types import FrameType

import httpx

from chaos.actions import Injector
from chaos.clients import PrometheusClient, Provider, Toxiproxy
from chaos.flags import FlagFiles
from chaos.runner import ChaosError, Runner, RunRecord, SystemClock
from chaos.scenario import Scenario, ScenarioError, load_scenarios
from chaos.signals import Signal, observe
from chaos.stack import LoadGenerator, Services, has_traffic, not_ready
from chaos.state import StateFile

# chaos/src/chaos/cli.py -> the repository root. uv installs this project in editable mode,
# so this is the checkout, not a copy in site-packages.
ROOT = Path(os.environ.get("FAULTLINE_ROOT", Path(__file__).resolve().parents[3]))
CHAOS_DIR = ROOT / ".chaos"  # git-ignored runtime state, shared with scripts/deploy.sh


class LiveProbe:
    def __init__(self, http: httpx.Client, prometheus: PrometheusClient) -> None:
        self._http = http
        self._prometheus = prometheus

    def not_ready(self) -> list[str]:
        return not_ready(self._http)

    def has_traffic(self) -> bool:
        return has_traffic(self._prometheus)

    def signals(self, signals: list[Signal]) -> dict[Signal, dict[str, float]]:
        return observe(self._prometheus, signals)

    def alerts(self) -> list[str]:
        return self._prometheus.alerts()


TOXIPROXY_URL = "http://127.0.0.1:8474"
PROMETHEUS_URL = "http://127.0.0.1:9090"


def live_runner(http: httpx.Client, log: Callable[[str], None]) -> Runner:
    """A runner against the local stack in chaos mode. The eval harness (evals/) uses this
    too, so its runs get the same baseline, revert and recovery checks as `chaos run`."""
    return Runner(
        probe=LiveProbe(http, PrometheusClient(http, PROMETHEUS_URL)),
        injector=Injector(
            Toxiproxy(http, TOXIPROXY_URL),
            Provider(http, "http://127.0.0.1:8085"),
            FlagFiles(CHAOS_DIR / "flags"),
            Services(ROOT),
        ),
        load=LoadGenerator(ROOT),
        state=StateFile(CHAOS_DIR / "state.json"),
        clock=SystemClock(),
        log=log,
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # SIGTERM (docker stop, CI cancelling a job) reverts like Ctrl-C does.
    signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        scenarios = load_scenarios(ROOT / "chaos" / "scenarios")
    except ScenarioError as e:
        print(f"bad scenario file: {e}", file=sys.stderr)
        return 2
    with httpx.Client(timeout=3.0) as http:
        toxiproxy = Toxiproxy(http, TOXIPROXY_URL)
        prometheus = PrometheusClient(http, PROMETHEUS_URL)
        load = LoadGenerator(ROOT)
        runner = live_runner(http, lambda line: print(line, flush=True))
        try:
            match args.command:
                case "list":
                    return _list(scenarios)
                case "run":
                    record = runner.run(_find(scenarios, args.id), args.rate)
                    return _report(record)
                case "inject":
                    runner.inject(_find(scenarios, args.id))
                    print(f"{args.id} is active; undo it with: chaos revert")
                    return 0
                case "revert":
                    return _revert(runner, toxiproxy, load, args.all)
                case "status":
                    return _status(toxiproxy, prometheus)
        except KeyboardInterrupt:
            # A run reverts on its way out (runner.run); only the message is left to do.
            print("interrupted", file=sys.stderr)
            return 130
        except ChaosError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        except (httpx.HTTPError, RuntimeError) as e:
            print(f"error: {e} (is the stack up in chaos mode? make up-chaos)", file=sys.stderr)
            return 2
    return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chaos", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="the scenarios and their ground truth")
    run = commands.add_parser("run", help="run one scenario with automatic revert")
    run.add_argument("id")
    run.add_argument("--rate", type=int, default=2, help="orders per second (default 2)")
    inject = commands.add_parser("inject", help="inject a scenario and leave it on")
    inject.add_argument("id")
    revert = commands.add_parser("revert", help="undo the active scenario")
    revert.add_argument(
        "--all", action="store_true", help="also reset Toxiproxy and stop the load generator"
    )
    commands.add_parser("status", help="active scenario, toxics, signals present now")
    return parser


def _raise_interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def _find(scenarios: dict[str, Scenario], scenario_id: str) -> Scenario:
    if scenario_id not in scenarios:
        raise ChaosError(f"no scenario {scenario_id!r}; see chaos list")
    return scenarios[scenario_id]


def _list(scenarios: dict[str, Scenario]) -> int:
    for s in scenarios.values():
        truth = s.ground_truth
        signals = ", ".join(truth.expected_signals)
        print(f"{s.id:<28} {truth.category:<28} {truth.root_cause_service:<22} {signals}")
    return 0


def _report(record: RunRecord) -> int:
    runs = CHAOS_DIR / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    stamp = record.started_at.replace(":", "").replace("-", "")[:15]
    path = runs / f"{stamp}-{record.scenario_id}.json"
    path.write_text(json.dumps(asdict(record), indent=2) + "\n")
    verdict = "PASSED" if record.passed else "FAILED: " + "; ".join(record.problems)
    print(f"{record.scenario_id}: {verdict}\nrecord: {path.relative_to(ROOT)}")
    return 0 if record.passed else 1


def _revert(runner: Runner, toxiproxy: Toxiproxy, load: LoadGenerator, everything: bool) -> int:
    errors = runner.revert()
    if everything:
        toxiproxy.reset()
        load.stop()
        print("Toxiproxy reset, load generator stopped")
    if errors:
        print(f"revert failed: {'; '.join(errors)}", file=sys.stderr)
        return 1
    print("reverted")
    return 0


def _status(toxiproxy: Toxiproxy, prometheus: PrometheusClient) -> int:
    active = StateFile(CHAOS_DIR / "state.json").load()
    print(f"active scenario: {active.scenario_id if active else 'none'}")
    for name, proxy in sorted(toxiproxy.proxies().items()):
        toxics = ", ".join(t["name"] for t in proxy["toxics"]) or "no toxics"
        print(f"proxy {name}: {'enabled' if proxy['enabled'] else 'DISABLED'}, {toxics}")
    present = observe(prometheus, list(Signal))
    for sig, by_service in present.items():
        print(f"signal {sig}: {', '.join(sorted(by_service))}")
    if not present:
        print("no signals present")
    return 0
