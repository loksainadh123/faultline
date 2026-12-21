#!/usr/bin/env python3
"""Turn `mvn dependency:list` output into a minimal CycloneDX SBOM for OSV-Scanner.

OSV-Scanner resolves only part of a Spring Boot pom's dependency tree (17 of
order-service's 113 runtime jars). Maven knows the exact list, so `make audit`
asks Maven and hands OSV this file instead.

Usage: maven-sbom.py <dependency-list.txt>   (writes JSON to stdout)
"""

import json
import re
import sys

# "   group:artifact:type[:classifier]:version:scope -- module ..." per dependency.
LINE = re.compile(r"^\s+([\w.\-]+):([\w.\-]+):[\w\-]+:(?:[\w.\-]+:)?([\w.\-]+):(compile|runtime)\b")


def components(lines: list[str]) -> list[dict[str, str]]:
    found = []
    for line in lines:
        match = LINE.match(line)
        if match:
            group, artifact, version, _ = match.groups()
            found.append(
                {
                    "type": "library",
                    "group": group,
                    "name": artifact,
                    "version": version,
                    "purl": f"pkg:maven/{group}/{artifact}@{version}",
                }
            )
    return found


def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as f:
        found = components(f.readlines())
    if not found:
        sys.exit(f"no dependencies found in {sys.argv[1]}")
    sbom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "components": found}
    json.dump(sbom, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
