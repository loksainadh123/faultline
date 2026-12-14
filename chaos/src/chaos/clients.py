"""Thin clients for the HTTP APIs the injector talks to. All of them bind to 127.0.0.1."""

from typing import Any

import httpx

from chaos.signals import Sample


class Toxiproxy:
    def __init__(self, http: httpx.Client, base_url: str) -> None:
        self._http = http
        self._base = base_url.rstrip("/")

    def add_toxic(
        self, proxy: str, name: str, type_: str, stream: str, attributes: dict[str, int]
    ) -> None:
        body = {
            "name": name,
            "type": type_,
            "stream": stream,
            "toxicity": 1.0,
            "attributes": attributes,
        }
        self._http.post(f"{self._base}/proxies/{proxy}/toxics", json=body).raise_for_status()

    def remove_toxic(self, proxy: str, name: str) -> None:
        response = self._http.delete(f"{self._base}/proxies/{proxy}/toxics/{name}")
        # Already gone counts as removed, so a revert can be run twice.
        if response.status_code != 404:
            response.raise_for_status()

    def set_enabled(self, proxy: str, enabled: bool) -> None:
        self._http.post(
            f"{self._base}/proxies/{proxy}", json={"enabled": enabled}
        ).raise_for_status()

    def reset(self) -> None:
        """Enables every proxy and removes every toxic."""
        self._http.post(f"{self._base}/reset").raise_for_status()

    def proxies(self) -> dict[str, Any]:
        response = self._http.get(f"{self._base}/proxies")
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result


class Provider:
    """payment-provider-sim's admin API (GET/PUT /config)."""

    def __init__(self, http: httpx.Client, base_url: str) -> None:
        self._http = http
        self._base = base_url.rstrip("/")

    def config(self) -> dict[str, Any]:
        response = self._http.get(f"{self._base}/config")
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result

    def put_config(self, config: dict[str, Any]) -> None:
        self._http.put(f"{self._base}/config", json=config).raise_for_status()


class PrometheusClient:
    def __init__(self, http: httpx.Client, base_url: str) -> None:
        self._http = http
        self._base = base_url.rstrip("/")

    def query(self, promql: str) -> list[Sample]:
        response = self._http.get(f"{self._base}/api/v1/query", params={"query": promql})
        response.raise_for_status()
        body = response.json()
        if body.get("status") != "success" or body["data"]["resultType"] != "vector":
            raise RuntimeError(f"unexpected Prometheus answer: {body}")
        return [
            Sample(labels=r["metric"], value=float(r["value"][1])) for r in body["data"]["result"]
        ]

    def alerts(self) -> list[str]:
        """Pending and firing alerts as ``Name{job} state``, sorted. Pending ones count: an
        alert still pending when a run ends would fire during the next one."""
        response = self._http.get(f"{self._base}/api/v1/alerts")
        response.raise_for_status()
        return sorted(
            {
                f"{a['labels']['alertname']}{{{a['labels'].get('job', '')}}} {a['state']}"
                for a in response.json()["data"]["alerts"]
            }
        )


def ready(http: httpx.Client, url: str) -> bool:
    """True if the readiness endpoint answers 200 within the client's timeout.

    A service whose dependency is cut may hang instead of answering 503, so no answer in
    time counts as not ready, as it does for Docker's healthcheck.
    """
    try:
        return http.get(url).status_code == 200
    except httpx.HTTPError:
        return False
