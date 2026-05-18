import json
import time
from pathlib import Path
from typing import Dict, List, Optional

import backoff
import requests

import config
from retrieval.sources.base import PatentSourceBase


class GooglePatentsCN(PatentSourceBase):
    name = "google_patents_cn"
    SEARCH_ENDPOINT = "https://serpapi.com/search"
    DETAIL_ENDPOINT = "https://serpapi.com/search"

    def __init__(self, api_key: Optional[str] = None, cache_dir: Optional[Path] = None):
        self.api_key = api_key or config.SERPAPI_KEY
        if not self.api_key:
            raise ValueError("SERPAPI_KEY 未配置")
        self.cache_dir = Path(cache_dir or config.CACHE_DIR) / "google_patents"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, key: str) -> Path:
        safe = key.replace("/", "_").replace(":", "_")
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

    def search(
        self,
        query: str,
        num: int = 10,
        end_date: Optional[str] = None,
        country: str = "CN",
    ) -> List[str]:
        cache_key = f"search__{country}__{query}__{num}__{end_date or ''}"
        cached = self._load_cache(cache_key)
        if cached is not None:
            return cached.get("pub_nos", [])

        params = {
            "engine": "google_patents",
            "q": query,
            "num": min(max(num, 10), 100),
            "country": country,
            "language": "CHINESE",
        }
        if end_date:
            params["before"] = f"publication:{end_date}"

        try:
            data = self._request(params)
        except requests.RequestException as e:
            print(f"[GooglePatentsCN.search] failed: {e}")
            return []

        pub_nos: List[str] = []
        for item in data.get("organic_results", []) or []:
            pub_no = item.get("publication_number") or item.get("patent_id", "")
            if pub_no.startswith("patent/"):
                pub_no = pub_no.split("/", 1)[1]
            pub_no = pub_no.split("/")[0]
            if pub_no:
                pub_nos.append(pub_no)

        seen, uniq = set(), []
        for p in pub_nos:
            if p not in seen:
                seen.add(p)
                uniq.append(p)

        uniq = uniq[:max(num, 10)]
        self._save_cache(cache_key, {"pub_nos": uniq, "raw": data})
        time.sleep(0.5)
        return uniq

    def get_patent(self, pub_no: str) -> Optional[Dict]:
        cache_key = f"detail__{pub_no}"
        cached = self._load_cache(cache_key)
        if cached is not None and cached.get("pub_no"):
            return cached

        patent_id = pub_no if pub_no.startswith("patent/") else f"patent/{pub_no}/zh"
        params = {
            "engine": "google_patents_details",
            "patent_id": patent_id,
        }
        try:
            data = self._request(params)
        except requests.RequestException as e:
            print(f"[GooglePatentsCN.get_patent] {pub_no} failed: {e}")
            return None

        if "error" in data:
            print(f"[GooglePatentsCN.get_patent] {pub_no} API error: {data['error']}")
            return None

        result = self._parse_patent_detail(pub_no, data)
        if result:
            self._save_cache(cache_key, result)
        time.sleep(0.5)
        return result

    def _parse_patent_detail(self, pub_no: str, data: dict) -> Optional[Dict]:
        if not data:
            return None

        claims_list = data.get("claims", []) or []
        if isinstance(claims_list, str):
            claims_list = [c.strip() for c in claims_list.split("\n\n") if c.strip()]
        independent_claims = self._extract_independent_claims(claims_list)

        assignees_raw = data.get("assignees", []) or []
        applicants: List[str] = []
        for a in assignees_raw:
            if isinstance(a, str):
                applicants.append(a)
            elif isinstance(a, dict):
                applicants.append(a.get("name", "") or a.get("display_name", ""))

        inventors_raw = data.get("inventors", []) or []
        inventors: List[str] = []
        for i in inventors_raw:
            if isinstance(i, str):
                inventors.append(i)
            elif isinstance(i, dict):
                inventors.append(i.get("name", ""))

        legal_status = ""
        wa = data.get("worldwide_applications", {}) or {}
        for year_entries in wa.values():
            for entry in year_entries or []:
                if entry.get("this_app") and entry.get("legal_status"):
                    legal_status = entry["legal_status"]
                    break
            if legal_status:
                break

        family_pub_nos: List[str] = []
        for year_entries in wa.values():
            for entry in year_entries or []:
                if not entry.get("this_app"):
                    pn = entry.get("publication_number", "")
                    if pn:
                        family_pub_nos.append(pn)

        cites: List[str] = []
        pc = data.get("patent_citations", {}) or {}
        if isinstance(pc, dict):
            for key in ("original", "family_to_family"):
                for c in pc.get(key, []) or []:
                    pn = c.get("publication_number", "")
                    if pn:
                        cites.append(pn)
        elif isinstance(pc, list):
            for c in pc:
                pn = c.get("publication_number", "")
                if pn:
                    cites.append(pn)

        cited_by_list: List[str] = []
        cb = data.get("cited_by", {}) or {}
        if isinstance(cb, dict):
            for key in ("original", "family_to_family"):
                for c in cb.get(key, []) or []:
                    pn = c.get("publication_number", "")
                    if pn:
                        cited_by_list.append(pn)
        elif isinstance(cb, list):
            for c in cb:
                pn = c.get("publication_number", "")
                if pn:
                    cited_by_list.append(pn)

        return {
            "pub_no": pub_no,
            "app_no": data.get("application_number", "") or "",
            "title_cn": data.get("title", "") or "",
            "title_en": "",
            "abstract": data.get("abstract", "") or "",
            "independent_claims": independent_claims,
            "ipc_codes": [],
            "cpc_codes": [],
            "applicants": applicants,
            "inventors": inventors,
            "app_date": data.get("filing_date", "") or "",
            "pub_date": data.get("publication_date", "") or "",
            "legal_status": legal_status,
            "family_id": data.get("family_id", "") or "",
            "_raw_citations": {
                "cites": cites,
                "cited_by": cited_by_list,
                "family": family_pub_nos,
            },
        }

    @staticmethod
    def _extract_independent_claims(claims: List[str]) -> List[str]:
        independents = []
        for c in claims or []:
            text = c.strip()
            if not text:
                continue
            head = text.lstrip("0123456789.、 ").strip()[:20]
            if "根据权利要求" in head or "如权利要求" in head:
                continue
            independents.append(text)
            if len(independents) >= 3:
                break
        return independents

    def get_citations(self, pub_no: str) -> Dict[str, List[str]]:
        detail = self.get_patent(pub_no)
        if not detail:
            return {"cites": [], "cited_by": [], "family": []}
        return detail.get("_raw_citations", {"cites": [], "cited_by": [], "family": []})
