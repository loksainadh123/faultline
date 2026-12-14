"""Carries out a scenario's inject and revert steps against Toxiproxy, the provider and the
flag files."""

from collections.abc import Callable

from chaos.clients import Provider, Toxiproxy
from chaos.flags import FlagFiles
from chaos.scenario import (
    AddToxic,
    Deploy,
    DisableProxy,
    EnableProxy,
    InjectAction,
    NeedsRestart,
    RemoveToxic,
    Restart,
    RestoreProvider,
    RevertAction,
    Rollback,
    SetFlags,
    SetProvider,
    UnsetFlags,
)
from chaos.stack import Services
from chaos.state import ActiveScenario

PROVIDER_CONFIG = "provider_config"


class Injector:
    def __init__(
        self, toxiproxy: Toxiproxy, provider: Provider, flags: FlagFiles, services: Services
    ) -> None:
        self._toxiproxy = toxiproxy
        self._provider = provider
        self._flags = flags
        self._services = services

    def inject(
        self, action: InjectAction, active: ActiveScenario, persist: Callable[[], None]
    ) -> None:
        """``persist`` is called once ``active.saved`` holds what the revert will need, before
        anything changes, so a crash right after the change can still be reverted."""
        match action:
            case AddToxic():
                attributes: dict[str, int] = {k: v for k, v in action.attributes.items()}
                self._toxiproxy.add_toxic(
                    action.proxy, action.name, action.type, action.stream, attributes
                )
            case DisableProxy():
                self._toxiproxy.set_enabled(action.proxy, False)
            case SetProvider():
                current = self._provider.config()
                active.saved[PROVIDER_CONFIG] = current
                persist()
                changes = action.settings.model_dump(exclude_none=True)
                self._provider.put_config(current | changes)
            case SetFlags():
                self._flags.set(action.service, dict(action.flags))
            case Deploy():
                self._services.deploy(action.service, action.version, dict(action.flags))
            case NeedsRestart():
                pass  # a declaration; its revert step does the work

    def revert(self, action: RevertAction, active: ActiveScenario) -> None:
        match action:
            case RemoveToxic():
                self._toxiproxy.remove_toxic(action.proxy, action.name)
            case EnableProxy():
                self._toxiproxy.set_enabled(action.proxy, True)
            case RestoreProvider():
                # Nothing saved means the injection stopped before it changed anything.
                if PROVIDER_CONFIG in active.saved:
                    self._provider.put_config(active.saved[PROVIDER_CONFIG])
            case UnsetFlags():
                self._flags.unset(action.service, action.flags)
            case Rollback():
                self._services.rollback(action.service, action.flags)
            case Restart():
                self._services.restart(action.service)
