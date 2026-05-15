import hashlib
import json
import re
import time
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional

import requests
from bs4 import BeautifulSoup

import config


_METHOD_KEYWORDS = {
    "method", "methods", "methodology", "approach", "proposed",
    "framework", "architecture", "model", "algorithm", "technique",
    "our method", "our approach", "our framework", "our model",
}

ARXIV_API = "https://export.arxiv.org/api/query"
AR5IV_BASE = "https://ar5iv.labs.arxiv.org/html"

# arxiv API courtesy rate: 5s between requests, up to 5 retries on 429/timeout
_REQUEST_INTERVAL = 5.0
_MAX_RETRIES = 5


class ArxivSource:
    def __init__(self, cache_dir: Optional[Path] = None):
        self.cache_dir = Path(cache_dir or config.CACHE_DIR) / "arxiv"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    # ---- cache helpers ----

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

    def _get(self, url: str, params: dict, timeout: int = 60) -> Optional[requests.Response]:
        """GET with retry on timeout / 429 / 5xx, honouring the arxiv rate limit."""
        for attempt in range(_MAX_RETRIES):
            try:
                resp = requests.get(url, params=params, timeout=timeout)
                if resp.status_code in (429, 503) or resp.status_code >= 500:
                    wait = _REQUEST_INTERVAL * (2 ** attempt)
                    print(f"[ArxivSource] {resp.status_code}, retrying in {wait:.0f}s (attempt {attempt+1})")
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                time.sleep(_REQUEST_INTERVAL)
                return resp
            except requests.Timeout:
                wait = _REQUEST_INTERVAL * (attempt + 1)
                print(f"[ArxivSource] timeout on attempt {attempt+1}, retrying in {wait:.0f}s")
                time.sleep(wait)
            except requests.RequestException as e:
                print(f"[ArxivSource] request error: {e}")
                return None
        print(f"[ArxivSource] all {_MAX_RETRIES} retries exhausted for {url}")
        return None

    # ---- search ----

    def search(self, query: str, num: int = 10, end_date: Optional[str] = None) -> List[str]:
        """Return a list of arxiv IDs matching the query via the free arxiv API."""
        cache_key = f"search__{query}__{num}__{end_date or ''}"
        cached = self._load_cache(cache_key)
        if cached is not None:
            return cached.get("arxiv_ids", [])

        params = {
            "search_query": f"all:{query}",
            "max_results": num,
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
        resp = self._get(ARXIV_API, params)
        if resp is None:
            return []

        arxiv_ids = self._parse_search_xml(resp.text)
        self._save_cache(cache_key, {"arxiv_ids": arxiv_ids})
        return arxiv_ids

    def _parse_search_xml(self, xml_text: str) -> List[str]:
        try:
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            root = ET.fromstring(xml_text)
            ids = []
            for entry in root.findall("atom:entry", ns):
                id_elem = entry.find("atom:id", ns)
                if id_elem is not None and id_elem.text:
                    m = re.search(r"abs/(\d{4}\.\d{4,5})", id_elem.text)
                    if m:
                        ids.append(m.group(1))
            return ids
        except Exception as e:
            print(f"[ArxivSource] XML parse error: {e}")
            return []

    # ---- paper detail ----

    def get_paper(self, arxiv_id: str) -> Optional[Dict]:
        """Fetch title, abstract, authors, pub_date, and method_text for one paper."""
        cache_key = f"paper__{arxiv_id}"
        cached = self._load_cache(cache_key)
        if cached is not None and cached.get("arxiv_id"):
            return cached

        meta = self._fetch_metadata(arxiv_id)
        if meta is None:
            return None

        method_text = self._fetch_method_text(arxiv_id)
        result = {**meta, "method_text": method_text}
        self._save_cache(cache_key, result)
        return result

    def _fetch_metadata(self, arxiv_id: str) -> Optional[Dict]:
        resp = self._get(ARXIV_API, {"id_list": arxiv_id, "max_results": 1})
        if resp is None:
            return None

        try:
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            root = ET.fromstring(resp.text)
            entry = root.find("atom:entry", ns)
            if entry is None:
                return None

            title_elem = entry.find("atom:title", ns)
            title = (title_elem.text or "").replace("\n", " ").strip() if title_elem is not None else ""

            abstract_elem = entry.find("atom:summary", ns)
            abstract = (abstract_elem.text or "").replace("\n", " ").strip() if abstract_elem is not None else ""

            pub_elem = entry.find("atom:published", ns)
            pub_date = (pub_elem.text or "")[:10] if pub_elem is not None else ""

            authors = []
            for author in entry.findall("atom:author", ns):
                name_elem = author.find("atom:name", ns)
                if name_elem is not None and name_elem.text:
                    authors.append(name_elem.text)

            return {
                "arxiv_id": arxiv_id,
                "title": title,
                "abstract": abstract,
                "pub_date": pub_date,
                "authors": authors,
            }
        except Exception as e:
            print(f"[ArxivSource] metadata parse error for {arxiv_id}: {e}")
            return None

    def _fetch_method_text(self, arxiv_id: str) -> str:
        """Extract Method/Approach section text from ar5iv HTML. Returns '' on failure."""
        try:
            soup = self._fetch_ar5iv_soup(arxiv_id)
            if soup is None:
                return ""
            return self._extract_method_sections(soup)
        except Exception as e:
            warnings.warn(f"[ArxivSource] ar5iv parse error for {arxiv_id}: {e}")
            return ""

    def _fetch_ar5iv_soup(self, arxiv_id: str) -> Optional[BeautifulSoup]:
        url = f"{AR5IV_BASE}/{arxiv_id}"
        try:
            resp = requests.get(url, timeout=30)
            if resp.status_code != 200:
                return None
            if "ar5iv.labs.arxiv.org/html" not in resp.text:
                return None
            return BeautifulSoup(resp.text, "lxml")
        except requests.RequestException:
            return None

    def _extract_method_sections(self, soup: BeautifulSoup) -> str:
        texts = []
        for heading in soup.find_all(["h2", "h3"]):
            heading_lower = heading.get_text().lower().strip()
            if not any(kw in heading_lower for kw in _METHOD_KEYWORDS):
                continue
            section_parts = []
            for sibling in heading.find_next_siblings():
                if sibling.name in ("h2", "h3"):
                    break
                if sibling.name in ("p", "li"):
                    t = sibling.get_text(" ", strip=True)
                    if t:
                        section_parts.append(t)
            if section_parts:
                body = " ".join(section_parts)[:800]
                texts.append(f"[{heading.get_text().strip()}] {body}")
            if len(texts) >= 3:
                break
        return "\n\n".join(texts)

    # ---- citation expansion ----

    def get_sections(self, arxiv_id: str) -> List[str]:
        """Return top-level/second-level section headings from ar5iv HTML."""
        cache_key = f"sections__{arxiv_id}"
        cached = self._load_cache(cache_key)
        if cached is not None:
            return cached.get("sections", [])

        soup = self._fetch_ar5iv_soup(arxiv_id)
        if soup is None:
            return []

        sections: List[str] = []
        seen = set()
        for heading in soup.find_all(["h2", "h3"]):
            text = heading.get_text(" ", strip=True)
            text = re.sub(r"\s+", " ", text)
            text = re.sub(r"^\d+(\.\d+)*\s*", "", text).strip()
            if not text or text.lower() in seen:
                continue
            seen.add(text.lower())
            sections.append(text)
        self._save_cache(cache_key, {"sections": sections})
        return sections

    def get_citations(
        self,
        arxiv_id: str,
        sections: Optional[List[str]] = None,
        max_ids: int = 10,
    ) -> List[str]:
        """Extract referenced arxiv IDs, preferably from selected sections.

        arxiv does not expose a cited-by API. This method expands along the
        paper's reference links by resolving ar5iv citation anchors to
        bibliography entries that contain arxiv links or IDs.
        """
        sections = sections or []
        sections_key = hashlib.sha1("|".join(sections).encode("utf-8")).hexdigest()[:12]
        cache_key = f"citations__{arxiv_id}__{sections_key}__{max_ids}"
        cached = self._load_cache(cache_key)
        if cached is not None:
            return cached.get("arxiv_ids", [])

        soup = self._fetch_ar5iv_soup(arxiv_id)
        if soup is None:
            return []

        ids: List[str] = []
        if sections:
            for section_node in self._find_section_nodes(soup, sections):
                ids.extend(self._extract_arxiv_ids_from_section(soup, section_node))
                if len(self._dedup_ids(ids, arxiv_id)) >= max_ids:
                    break

        # Fallback: if selected sections do not expose resolvable references,
        # scan the bibliography / whole page for arxiv IDs.
        if not ids:
            ids = self._extract_arxiv_ids_from_element(soup)

        result = self._dedup_ids(ids, arxiv_id)[:max_ids]
        self._save_cache(cache_key, {"arxiv_ids": result, "sections": sections})
        return result

    def _find_section_nodes(self, soup: BeautifulSoup, sections: List[str]) -> List:
        wanted = {self._normalize_heading(s) for s in sections}
        nodes = []
        for heading in soup.find_all(["h2", "h3"]):
            normalized = self._normalize_heading(heading.get_text(" ", strip=True))
            if normalized in wanted:
                nodes.append(heading)
        return nodes

    @staticmethod
    def _normalize_heading(text: str) -> str:
        text = re.sub(r"\s+", " ", text).strip().lower()
        text = re.sub(r"^\d+(\.\d+)*\s*", "", text)
        return text

    def _extract_arxiv_ids_from_section(self, soup: BeautifulSoup, heading) -> List[str]:
        ids: List[str] = []
        citation_refs = []
        for sibling in heading.find_next_siblings():
            if sibling.name in ("h2", "h3"):
                break
            ids.extend(self._extract_arxiv_ids_from_element(sibling))
            for a in sibling.find_all("a", href=True):
                href = a.get("href", "")
                if href.startswith("#"):
                    citation_refs.append(href[1:])

        for ref_id in citation_refs:
            target = soup.find(id=ref_id)
            if target is not None:
                ids.extend(self._extract_arxiv_ids_from_element(target))
        return ids

    @staticmethod
    def _extract_arxiv_ids_from_element(element) -> List[str]:
        text = element.get_text(" ", strip=True) if hasattr(element, "get_text") else str(element)
        ids = re.findall(r"\b\d{4}\.\d{4,5}\b", text)
        if hasattr(element, "find_all"):
            for a in element.find_all("a", href=True):
                href = a.get("href", "")
                ids.extend(re.findall(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", href))
        return ids

    @staticmethod
    def _dedup_ids(ids: List[str], current_id: str = "") -> List[str]:
        seen = set()
        result = []
        current_base = current_id.split("v")[0]
        for arxiv_id in ids:
            base = arxiv_id.split("v")[0]
            if not base or base == current_base or base in seen:
                continue
            seen.add(base)
            result.append(base)
        return result
