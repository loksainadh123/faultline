from pathlib import Path

import yaml

from chaos.signals import QUERIES, Sample, Signal, observe

# The queries are evaluated by promtool there (`make test-rules`); see the last test.
PROMTOOL_TESTS = Path(__file__).parents[2] / "infra/prometheus/tests/chaos-signals.test.yml"


class FakePrometheus:
    def __init__(self, answers: dict[str, list[Sample]]) -> None:
        self.answers = answers

    def query(self, promql: str) -> list[Sample]:
        return self.answers.get(promql, [])


def test_every_signal_has_a_query() -> None:
    assert set(QUERIES) == set(Signal)


def test_observe_returns_only_present_signals_with_values_per_service() -> None:
    prometheus = FakePrometheus(
        {
            QUERIES[Signal.P99_LATENCY]: [
                Sample({"job": "order-service"}, 1.2),
                Sample({"job": "payment-service"}, 0.4),
            ]
        }
    )
    assert observe(prometheus, [Signal.P99_LATENCY, Signal.ERROR_RATE]) == {
        Signal.P99_LATENCY: {"order-service": 1.2, "payment-service": 0.4}
    }


def test_the_promtool_tests_evaluate_the_queries_the_cli_runs() -> None:
    """Keeps the promtool tests' expressions identical to the CLI's, so they can't silently
    test an old query."""
    tests = yaml.safe_load(PROMTOOL_TESTS.read_text())["tests"]
    checked = 0
    for test in tests:
        # Each test is named after its signal: "memory_pressure sees ...".
        signal = Signal(test["name"].split()[0])
        for case in test["promql_expr_test"]:
            assert case["expr"] == QUERIES[signal], test["name"]
            checked += 1
    assert checked > 0
