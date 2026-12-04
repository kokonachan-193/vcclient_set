from __future__ import annotations

import requests


class VCClientConnector:
    """Read-only connection probe. Write routes are added only after API verification."""

    def __init__(self, base_url: str = "http://127.0.0.1:18888", timeout: float = 3.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def probe(self, path: str = "/") -> tuple[int | None, str]:
        url = self.base_url + "/" + path.lstrip("/")
        try:
            response = requests.get(url, timeout=self.timeout)
            return response.status_code, response.text[:2000]
        except requests.RequestException as exc:
            return None, str(exc)
