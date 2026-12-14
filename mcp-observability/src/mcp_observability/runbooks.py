"""Runbooks (runbooks/<category>.md) split into sections: the unit runbook search returns.

A section is small enough to embed as one piece and still answers one question
("how to confirm", "which node to name"), so a hit points the agent at the part it
needs instead of the whole page.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

OVERVIEW = "Overview"

_HEADING = re.compile(r"^(#{1,2}) +(.+?) *$")


@dataclass(frozen=True)
class Chunk:
    runbook: str  # file name without .md: the failure category it covers
    title: str  # the runbook's "# " heading
    section: str  # the "## " heading, or OVERVIEW for the text before the first one
    body: str

    @property
    def text(self) -> str:
        """What gets embedded and returned: the body, with the headings that place it."""
        return f"{self.title}: {self.section}\n\n{self.body}"

    @property
    def sha(self) -> str:
        """Changes whenever `text` does, so the indexer re-embeds only edited sections."""
        return hashlib.sha256(self.text.encode()).hexdigest()


def parse(runbook: str, markdown: str) -> list[Chunk]:
    """One chunk per section. Raises ValueError for a file the search would serve badly:
    no title, a second title, a repeated or empty section."""
    title: str | None = None
    sections: list[tuple[str, list[str]]] = []
    for line in markdown.splitlines():
        heading = _HEADING.match(line)
        if heading and heading.group(1) == "#":
            if title is not None:
                raise ValueError(f"{runbook}: more than one '# ' title")
            title = heading.group(2)
            sections.append((OVERVIEW, []))
        elif heading:
            if title is None:
                raise ValueError(f"{runbook}: a section comes before the '# ' title")
            sections.append((heading.group(2), []))
        elif title is None:
            if line.strip():
                raise ValueError(f"{runbook}: text comes before the '# ' title")
        else:
            sections[-1][1].append(line)
    if title is None:
        raise ValueError(f"{runbook}: no '# ' title")

    chunks: list[Chunk] = []
    seen: set[str] = set()
    for name, lines in sections:
        body = "\n".join(lines).strip()
        if name == OVERVIEW and not body:
            continue  # a runbook may start straight with its first section
        if not body:
            raise ValueError(f"{runbook}: section '{name}' is empty")
        if name in seen:
            raise ValueError(f"{runbook}: section '{name}' appears twice")
        seen.add(name)
        chunks.append(Chunk(runbook=runbook, title=title, section=name, body=body))
    return chunks


def load(directory: Path) -> list[Chunk]:
    """Every section of every runbook in `directory`, in file order."""
    files = sorted(directory.glob("*.md"))
    if not files:
        raise ValueError(f"no runbooks (*.md) in {directory}")
    return [chunk for path in files for chunk in parse(path.stem, path.read_text())]
