"""Minimal public web-search helper for HR-email discovery.

Uses an HTML search endpoint with no API key; respects robots/rate limits by
keeping volume low in callers. Returns a list of {title, link, snippet}.
"""
from __future__ import annotations

import html as _html
import re

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
}


def websearch(query: str, num: int = 5) -> list[dict]:
    results: list[dict] = []
    try:
        resp = requests.get(
            "https://www.google.com/search",
            params={"q": query, "num": min(num, 10)},
            headers=HEADERS,
            timeout=15,
        )
        if resp.status_code != 200:
            return results
        blocks = re.findall(
            r'<div[^>]*class="[^"]*g[^"]*"[^"]*>(.*?)</div>\s*</div>',
            resp.text,
            re.DOTALL,
        )
        for block in blocks[:num]:
            title_m = re.search(r"<h3[^>]*>(.*?)</h3>", block, re.DOTALL)
            link_m = re.search(r'href="(https?://[^"]+)"', block)
            snippet_m = re.search(
                r'<div[^>]*class="[^"]*VwiC3b[^"]*"[^"]*>(.*?)</div>',
                block,
                re.DOTALL,
            )
            title = _html.unescape(re.sub(r"<[^>]+>", "", title_m.group(1))).strip() if title_m else ""
            link = _html.unescape(link_m.group(1)) if link_m else ""
            snippet = _html.unescape(re.sub(r"<[^>]+>", "", snippet_m.group(1))).strip() if snippet_m else ""
            if title:
                results.append({"title": title, "link": link, "snippet": snippet})
    except requests.RequestException:
        return results
    return results
