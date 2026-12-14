import re
from pathlib import Path

import pytest

from mcp_observability.runbooks import OVERVIEW, Chunk, load, parse

from conftest import REPO_ROOT

RUNBOOKS = REPO_ROOT / "runbooks"
# Every runbook has these, so a search for "how to confirm X" finds X's confirm steps.
SECTIONS = [
    OVERVIEW,
    "Symptoms",
    "How to confirm",
    "Telling it apart from similar failures",
    "Which node to name as the root cause",
    "Mitigation",
    "Escalate when",
]


def categories() -> set[str]:
    """The chaos CLI's Category enum: the answers a diagnosis may give."""
    source = (REPO_ROOT / "chaos" / "src" / "chaos" / "scenario.py").read_text()
    body = source.split("class Category(StrEnum):", 1)[1].split("\n\n\n", 1)[0]
    return set(re.findall(r'^    \w+ = "(\w+)"$', body, re.MULTILINE))


def test_one_runbook_per_failure_category() -> None:
    assert len(categories()) == 10
    assert {path.stem for path in RUNBOOKS.glob("*.md")} == categories()


def test_every_runbook_has_the_same_sections() -> None:
    by_runbook: dict[str, list[str]] = {}
    for chunk in load(RUNBOOKS):
        by_runbook.setdefault(chunk.runbook, []).append(chunk.section)
    assert by_runbook == {category: SECTIONS for category in categories()}


def test_parse_splits_on_second_level_headings() -> None:
    chunks = parse(
        "demo",
        "# Demo failure\n\nWhat it is.\n\n"
        "## Symptoms\n\n- slow\n- errors\n\n"
        "## Mitigation\nRestart.\n",
    )
    assert chunks == [
        Chunk("demo", "Demo failure", OVERVIEW, "What it is."),
        Chunk("demo", "Demo failure", "Symptoms", "- slow\n- errors"),
        Chunk("demo", "Demo failure", "Mitigation", "Restart."),
    ]
    assert chunks[1].text == "Demo failure: Symptoms\n\n- slow\n- errors"


def test_a_runbook_may_start_with_a_section() -> None:
    chunks = parse("demo", "# Demo\n## Symptoms\nslow\n")
    assert [c.section for c in chunks] == ["Symptoms"]


def test_blank_lines_before_the_title_are_fine() -> None:
    assert parse("demo", "\n\n# Demo\n## Symptoms\nslow\n")[0].title == "Demo"


def test_third_level_headings_stay_inside_their_section() -> None:
    chunks = parse("demo", "# Demo\n## Symptoms\n### CPU\nhigh\n")
    assert chunks[0].body == "### CPU\nhigh"


@pytest.mark.parametrize(
    ("markdown", "message"),
    [
        ("## Symptoms\nslow\n", "section comes before"),
        ("intro\n# Demo\n", "text comes before"),
        ("", "no '# ' title"),
        ("# Demo\n# Again\n", "more than one"),
        ("# Demo\n## Symptoms\n\n## Mitigation\nx\n", "'Symptoms' is empty"),
        ("# Demo\n## Symptoms\nx\n## Symptoms\ny\n", "appears twice"),
    ],
)
def test_parse_rejects_runbooks_search_would_serve_badly(markdown: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse("demo", markdown)


def test_sha_changes_with_the_text_only() -> None:
    chunk = Chunk("demo", "Demo", "Symptoms", "slow")
    assert chunk.sha == Chunk("demo", "Demo", "Symptoms", "slow").sha
    assert chunk.sha != Chunk("demo", "Demo", "Symptoms", "slower").sha
    assert chunk.sha != Chunk("demo", "Demo", "Mitigation", "slow").sha


def test_load_needs_at_least_one_runbook(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no runbooks"):
        load(tmp_path)
