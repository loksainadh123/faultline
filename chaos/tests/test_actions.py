from pathlib import Path
from typing import Any

import pytest

from chaos.actions import PROVIDER_CONFIG, Injector
from chaos.flags import FlagFiles
from chaos.scenario import (
    AddToxic,
    Deploy,
    DisableProxy,
    EnableProxy,
    NeedsRestart,
    ProviderSettings,
    RemoveToxic,
    Restart,
    RestoreProvider,
    Rollback,
    SetFlags,
    SetProvider,
    UnsetFlags,
)
from chaos.state import ActiveScenario


class FakeToxiproxy:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def add_toxic(
        self, proxy: str, name: str, type_: str, stream: str, attributes: dict[str, int]
    ) -> None:
        self.calls.append(("add", proxy, name, type_, stream, attributes))

    def remove_toxic(self, proxy: str, name: str) -> None:
        self.calls.append(("remove", proxy, name))

    def set_enabled(self, proxy: str, enabled: bool) -> None:
        self.calls.append(("enabled", proxy, enabled))


class FakeProvider:
    def __init__(self) -> None:
        self.current: dict[str, Any] = {"latency_ms": 50, "error_rate": 0.0}
        self.puts: list[dict[str, Any]] = []

    def config(self) -> dict[str, Any]:
        return dict(self.current)

    def put_config(self, config: dict[str, Any]) -> None:
        self.puts.append(config)
        self.current = config


class FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def deploy(self, service: str, version: str, flags: dict[str, bool | int]) -> None:
        self.calls.append(("deploy", service, version, flags))

    def rollback(self, service: str, flags: frozenset[str]) -> None:
        self.calls.append(("rollback", service, flags))

    def restart(self, service: str) -> None:
        self.calls.append(("restart", service))


def make(tmp_path: Path) -> tuple[Injector, FakeToxiproxy, FakeProvider, ActiveScenario]:
    toxiproxy, provider = FakeToxiproxy(), FakeProvider()
    injector = Injector(toxiproxy, provider, FlagFiles(tmp_path), FakeServices())  # type: ignore[arg-type]
    return injector, toxiproxy, provider, ActiveScenario("s", "t", [])


def test_deploys_rollbacks_and_restarts(tmp_path: Path) -> None:
    services = FakeServices()
    injector = Injector(FakeToxiproxy(), FakeProvider(), FlagFiles(tmp_path), services)  # type: ignore[arg-type]
    active = ActiveScenario("s", "t", [])
    injector.inject(
        Deploy(action="deploy", service="payment-service", version="2.4.0", flags={"x": True}),
        active,
        lambda: None,
    )
    injector.inject(
        NeedsRestart(action="needs_restart", service="inventory-service"), active, lambda: None
    )
    injector.revert(
        Rollback(action="rollback", service="payment-service", flags=frozenset({"x"})), active
    )
    injector.revert(Restart(action="restart", service="inventory-service"), active)
    assert services.calls == [
        ("deploy", "payment-service", "2.4.0", {"x": True}),
        ("rollback", "payment-service", frozenset({"x"})),
        ("restart", "inventory-service"),
    ]


def test_toxics_and_proxies(tmp_path: Path) -> None:
    injector, toxiproxy, _, active = make(tmp_path)
    injector.inject(
        AddToxic(
            action="add_toxic",
            proxy="orders-db",
            name="slow",
            type="latency",
            attributes={"latency": 250, "jitter": 50},
        ),
        active,
        lambda: None,
    )
    injector.inject(DisableProxy(action="disable_proxy", proxy="redis"), active, lambda: None)
    injector.revert(RemoveToxic(action="remove_toxic", proxy="orders-db", name="slow"), active)
    injector.revert(EnableProxy(action="enable_proxy", proxy="redis"), active)
    assert toxiproxy.calls == [
        ("add", "orders-db", "slow", "latency", "downstream", {"latency": 250, "jitter": 50}),
        ("enabled", "redis", False),
        ("remove", "orders-db", "slow"),
        ("enabled", "redis", True),
    ]


def test_provider_changes_only_the_given_settings_and_restores_the_old_config(
    tmp_path: Path,
) -> None:
    injector, _, provider, active = make(tmp_path)
    persisted: list[dict[str, Any]] = []
    action = SetProvider(action="set_provider", settings=ProviderSettings(error_rate=0.5))

    injector.inject(action, active, lambda: persisted.append(dict(active.saved)))
    assert provider.current == {"latency_ms": 50, "error_rate": 0.5}
    # Saved to disk before the change, so a crash right after it can still be undone.
    assert persisted == [{PROVIDER_CONFIG: {"latency_ms": 50, "error_rate": 0.0}}]

    injector.revert(RestoreProvider(action="restore_provider"), active)
    assert provider.current == {"latency_ms": 50, "error_rate": 0.0}


def test_restoring_the_provider_does_nothing_if_nothing_was_changed(tmp_path: Path) -> None:
    injector, _, provider, active = make(tmp_path)
    injector.revert(RestoreProvider(action="restore_provider"), active)
    assert provider.puts == []


def test_a_failed_provider_read_changes_nothing(tmp_path: Path) -> None:
    injector, _, provider, active = make(tmp_path)

    def broken() -> dict[str, Any]:
        raise RuntimeError("down")

    provider.config = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        injector.inject(
            SetProvider(action="set_provider", settings=ProviderSettings(latency_ms=1)),
            active,
            lambda: None,
        )
    assert provider.puts == []
    assert active.saved == {}


def test_flags(tmp_path: Path) -> None:
    injector, _, _, active = make(tmp_path)
    injector.inject(
        SetFlags(action="set_flags", service="inventory-service", flags={"slow": True, "ms": 5}),
        active,
        lambda: None,
    )
    assert FlagFiles(tmp_path).read("inventory-service") == {"slow": True, "ms": 5}
    injector.revert(
        UnsetFlags(
            action="unset_flags", service="inventory-service", flags=frozenset({"slow", "ms"})
        ),
        active,
    )
    assert FlagFiles(tmp_path).read("inventory-service") == {}
