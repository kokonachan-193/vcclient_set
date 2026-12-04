from __future__ import annotations

import html
import re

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


def describe_probe(status: int | None, body: str) -> tuple[str, str, str]:
    """Turn a probe result into (level, title, message) for the UI.

    level is "ok", "warning" or "error". The raw HTML page is summarised
    instead of shown, because a 200 response from VCClient's web UI is a
    success, not an error.
    """
    if status is None:
        return ("error", "接続失敗",
                "VCClientに接続できませんでした。\n\n"
                "・VCClientが起動しているか\n・URLとポート番号（例: http://127.0.0.1:18888）が正しいか\n"
                f"を確認してください。\n\n詳細: {body}")
    if 200 <= status < 300:
        match = re.search(r"<title[^>]*>(.*?)</title>", body or "", re.IGNORECASE | re.DOTALL)
        if match:
            page = html.unescape(match.group(1)).strip()
            detail = f"ページ名: {page}"
        else:
            snippet = (body or "").strip()
            detail = "応答内容: " + (snippet[:300] + ("…" if len(snippet) > 300 else "") if snippet else "(空)")
        return ("ok", "接続成功",
                f"VCClientが応答しました（HTTP {status}）。\n{detail}\n\n"
                "これは疎通確認です。設定の読み書きは、API仕様の確認後に追加します。")
    return ("warning", f"HTTP {status}",
            f"サーバーには接続できましたが、HTTP {status} が返りました。\n"
            "接続確認パスが正しいか確認してください（通常は / のままで構いません）。")
