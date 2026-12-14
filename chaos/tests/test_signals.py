from chaos.signals import QUERIES, Sample, Signal, observe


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
