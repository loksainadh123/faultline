import json
from pathlib import Path

import pytest

from chaos.flags import FlagFiles


def test_set_creates_the_file_readable_by_the_services(tmp_path: Path) -> None:
    flags = FlagFiles(tmp_path / "flags")
    flags.set("inventory-service", {"slow": True})
    path = tmp_path / "flags" / "inventory-service.json"
    assert json.loads(path.read_text()) == {"slow": True}
    assert path.stat().st_mode & 0o777 == 0o644


def test_set_and_unset_keep_flags_set_by_someone_else(tmp_path: Path) -> None:
    (tmp_path / "payment-service.json").write_text('{"from_deploy": 5}')
    flags = FlagFiles(tmp_path)
    flags.set("payment-service", {"leak": True})
    assert flags.read("payment-service") == {"from_deploy": 5, "leak": True}
    flags.unset("payment-service", frozenset({"leak", "never_set"}))
    assert flags.read("payment-service") == {"from_deploy": 5}


def test_a_file_that_is_not_an_object_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "order-service.json"
    path.write_text("[1, 2]")
    with pytest.raises(ValueError, match="JSON object"):
        FlagFiles(tmp_path).set("order-service", {"x": True})
    assert path.read_text() == "[1, 2]"


def test_no_temporary_files_are_left_behind(tmp_path: Path) -> None:
    flags = FlagFiles(tmp_path)
    flags.set("order-service", {"a": 1})
    flags.unset("order-service", frozenset({"a"}))
    assert [p.name for p in tmp_path.iterdir()] == ["order-service.json"]
