import subprocess
from pathlib import Path

import pytest

from chaos.stack import LoadGenerator, Services

ROOT = Path("/repo")


class Recorder:
    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.calls: list[list[str]] = []
        self.returncode = returncode
        self.stderr = stderr

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        return subprocess.CompletedProcess(args, self.returncode, "", self.stderr)


def test_a_deploy_passes_flags_the_way_deploy_sh_expects() -> None:
    run = Recorder()
    Services(ROOT, run).deploy("payment-service", "2.4.0", {"x": True, "ms": 5, "off": False})
    assert run.calls == [
        [
            "/repo/scripts/deploy.sh", "payment-service", "2.4.0",
            "--flag", "x=true", "--flag", "ms=5", "--flag", "off=false",
        ]
    ]  # fmt: skip


def test_a_rollback_unsets_the_flags_and_uses_the_default_version() -> None:
    run = Recorder()
    Services(ROOT, run).rollback("payment-service", frozenset({"b", "a"}))
    assert run.calls == [
        ["/repo/scripts/deploy.sh", "payment-service", "--unset-flag", "a", "--unset-flag", "b"]
    ]


def test_a_restart_goes_through_compose_with_the_chaos_files() -> None:
    run = Recorder()
    Services(ROOT, run).restart("inventory-service")
    [args] = run.calls
    assert args[:2] == ["docker", "compose"]
    assert "/repo/docker-compose.chaos.yml" in args
    assert args[-2:] == ["restart", "inventory-service"]


def test_a_failed_deploy_raises_with_its_output() -> None:
    run = Recorder(returncode=1, stderr="build failed")
    with pytest.raises(RuntimeError, match="deploy of payment-service failed: build failed"):
        Services(ROOT, run).deploy("payment-service", "2.4.0", {})


def test_the_load_generator_replaces_a_leftover_and_stopping_twice_is_fine() -> None:
    run = Recorder()
    LoadGenerator(ROOT, run).start(3)
    assert run.calls[0] == ["docker", "rm", "-f", "faultline-chaos-load"]
    assert "RATE=3" in run.calls[1]
    gone = Recorder(returncode=1, stderr="Error: No such container: faultline-chaos-load")
    LoadGenerator(ROOT, gone).stop()
