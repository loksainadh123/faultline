import gzip
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.fixture import Fixture, find_fixtures, load_fixture, save_fixture
from evals.variants import VARIANTS, parse_variants

from conftest import make_fixture

TOOLS = ["get_service_topology", "query_metrics", "search_runbooks"]


def test_each_variant_adds_one_thing() -> None:
    v0, v1, v2, v3 = (VARIANTS[name] for name in ("V0", "V1", "V2", "V3"))
    assert v0.allowed_tools(TOOLS) == []
    assert v1.allowed_tools(TOOLS) == ["get_service_topology", "query_metrics"]
    assert v2.allowed_tools(TOOLS) == v3.allowed_tools(TOOLS) == TOOLS
    assert "no tools" in v0.prompt
    assert "runbook" not in v1.prompt.lower() and "Search the runbooks" in v2.prompt
    assert "get_service_topology" not in v2.prompt and "get_service_topology" in v3.prompt
    assert [v.apply_verification for v in (v0, v1, v2, v3)] == [False, False, False, True]


def test_v3_is_the_deployed_agent() -> None:
    from incident_agent.prompts import SYSTEM_PROMPT

    assert VARIANTS["V3"].prompt == SYSTEM_PROMPT


def test_parse_variants() -> None:
    assert [v.name for v in parse_variants("v3, V0")] == ["V3", "V0"]
    with pytest.raises(ValueError, match="V9"):
        parse_variants("V0,V9")
    with pytest.raises(ValueError, match="unknown"):
        parse_variants(" , ")


def test_a_fixture_round_trips_as_json_and_gzip(tmp_path: Path, fixture: Fixture) -> None:
    for name in ("a/one.json", "b/two.json.gz"):
        save_fixture(fixture, tmp_path / name)
        assert load_fixture(tmp_path / name) == fixture
    # gzip with a fixed mtime: saving the same fixture twice gives the same bytes.
    first = (tmp_path / "b/two.json.gz").read_bytes()
    save_fixture(fixture, tmp_path / "b/two.json.gz")
    assert (tmp_path / "b/two.json.gz").read_bytes() == first
    assert gzip.decompress(first).startswith(b"{")
    (tmp_path / "notes.txt").write_text("not a fixture")
    assert find_fixtures(tmp_path) == [tmp_path / "a/one.json", tmp_path / "b/two.json.gz"]


def test_a_fixture_knows_its_first_alert(fixture: Fixture) -> None:
    assert fixture.first_alert_at.isoformat() == "2026-12-15T10:03:00+00:00"
    assert [a.name for a in fixture.alert_models()] == ["HighErrorRate", "ConsumerLagGrowing"]


@pytest.mark.parametrize(
    "change",
    [
        {"run_id": "provider-errors"},
        {"alerts": []},
        {"version": 2},
        {"surprise": True},
    ],
)
def test_a_malformed_fixture_is_rejected(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_fixture(**change)
