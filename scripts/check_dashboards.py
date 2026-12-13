"""Runs every query of every dashboard in infra/grafana/dashboards through Grafana.

A renamed metric or a typo in PromQL/LogQL doesn't break provisioning; the panel just
shows an error or "No data" later. This catches the error case: each query must come
back without an error. (An empty result is allowed: a quiet stack has no 5xx.)

Usage: python3 scripts/check_dashboards.py http://127.0.0.1:3000
Standard library only. Exit status 1 if any query failed.
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

DASHBOARDS = Path(__file__).resolve().parent.parent / "infra" / "grafana" / "dashboards"


def run_query(grafana: str, target: dict[str, object]) -> str | None:
    """Returns the error message, or None if the query ran."""
    body = json.dumps(
        {
            "from": "now-15m",
            "to": "now",
            # Grafana fills these in for panels; a raw /api/ds/query needs them set.
            "queries": [{**target, "intervalMs": 15000, "maxDataPoints": 100}],
        }
    ).encode()
    request = urllib.request.Request(
        f"{grafana}/api/ds/query",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}"
    except urllib.error.URLError as e:
        return f"unreachable: {e.reason}"
    for ref, frame in result.get("results", {}).items():
        if frame.get("error"):
            return f"{ref}: {frame['error']}"
    return None


def main(grafana: str) -> int:
    failures = 0
    for path in sorted(DASHBOARDS.glob("*.json")):
        dashboard = json.loads(path.read_text())
        for panel in dashboard["panels"]:
            for target in panel.get("targets", []):
                error = run_query(grafana, target)
                status = "FAIL" if error else "PASS"
                print(f"  {status}  {dashboard['title']} / {panel['title']} [{target['refId']}]")
                if error:
                    print(f"        {error}")
                    failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:3000"))
