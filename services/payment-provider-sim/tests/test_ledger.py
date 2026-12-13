from payment_provider_sim.ledger import Ledger, Lookup, StoredResponse, fingerprint


def test_fingerprint_ignores_key_order() -> None:
    assert fingerprint({"a": 1, "b": 2}) == fingerprint({"b": 2, "a": 1})


def test_abandoned_key_can_start_again() -> None:
    ledger = Ledger()
    assert ledger.begin("k", "fp").outcome is Lookup.NEW
    assert ledger.begin("k", "fp").outcome is Lookup.IN_PROGRESS

    ledger.abandon("k")

    assert ledger.begin("k", "fp").outcome is Lookup.NEW


def test_oldest_keys_are_forgotten_beyond_capacity() -> None:
    ledger = Ledger(capacity=2)
    for name in ("k1", "k2", "k3"):
        ledger.begin(name, "fp")
        ledger.complete(name, StoredResponse(200, {"n": name}))

    assert ledger.begin("k1", "fp").outcome is Lookup.NEW
    assert ledger.begin("k3", "fp").outcome is Lookup.REPLAY
