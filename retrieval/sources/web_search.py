import json
import re
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

import backoff
import requests

import config


class WebSearchSource:
    SEARCH_ENDPOINT = "https://serpapi.com/search"

    def __init__(self, api_key: Optional[str] = None, cache_dir: Optional[Path] = None):
        self.api_key = api_key or config.SERPAPI_KEY
        if not self.api_key:
            raise ValueError("SERPAPI_KEY 未配置，无法执行网络讨论检索")
        self.cache_dir = Path(cache_dir or config.CACHE_DIR) / "web_search"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, key: str) -> Path:
        safe = re.sub(r"[^\w\-]", "_", key)[:120]
        return self.cache_dir / f"{safe}.json"

    def _load_cache(self, key: str) -> Optional[dict]:
        p = self._cache_path(key)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def _save_cache(self, key: str, data: dict) -> None:
        self._cache_path(key).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @backoff.on_exception(backoff.expo, requests.RequestException, max_tries=3)
    def _request(self, params: dict) -> dict:
        params = {**params, "api_key": self.api_key}
        resp = requests.get(self.SEARCH_ENDPOINT, params=params, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def search(self, query: str, num: int = 10,
               end_date: Optional[str] = None) -> List[Dict]:
        cache_key = f"web__{query}__{num}__{end_date or ''}"
        cached = self._load_cache(cache_key)
        if cached is not None:
            return cached.get("results", [])

        params = {
            "engine": "google",
            "q": query,
            "num": min(num, 10),
            "gl": "us",
            "hl": "zh-cn",
        }
        if end_date and len(end_date) == 8:
            params["tbs"] = f"cdr:1,cd_max:{end_date[:4]}/{end_date[4:6]}/{end_date[6:]}"

        try:
            data = self._request(params)
        except requests.RequestException as e:
            print(f"[WebSearchSource.search] failed for query={query!r}: {e}")
            return []

        results = []
        for item in data.get("organic_results", []) or []:
            link = item.get("link", "")
            domain = urlparse(link).netloc
            results.append({
                "url": link,
                "title": item.get("title", ""),
                "snippet": item.get("snippet", ""),
                "domain": domain,
                "pub_date": item.get("date", ""),
            })

        results = results[:num]
        self._save_cache(cache_key, {"results": results})
        time.sleep(0.5)
        return results
