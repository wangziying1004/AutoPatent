import threading
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import config
from app.events import AgentContext
from retrieval.crawler import Crawler
from retrieval.paper_node import PaperNode
from retrieval.selector import Selector
from retrieval.sources.arxiv_source import ArxivSource


class AcademicRetrievalAgent:
    def __init__(
        self,
        user_query: str,
        source: Optional[ArxivSource] = None,
        crawler: Optional[Crawler] = None,
        selector: Optional[Selector] = None,
        end_date: Optional[str] = None,
        hyperparams: Optional[dict] = None,
        ctx: Optional[AgentContext] = None,
    ):
        self.user_query = user_query
        self.source = source or ArxivSource()
        self.crawler = crawler or Crawler()
        self.selector = selector or Selector()
        self.end_date = end_date
        self.hp = {**config.DEFAULT_HYPERPARAMS, **(hyperparams or {})}
        self.ctx = ctx or AgentContext.null()
        self._seen_ids: set = set()
        self._lock = threading.Lock()
        self._all_nodes: List[PaperNode] = []

    def _is_new(self, arxiv_id: str) -> bool:
        with self._lock:
            if arxiv_id in self._seen_ids:
                return False
            self._seen_ids.add(arxiv_id)
            return True

    def _fetch_and_score(self, arxiv_id: str) -> Optional[PaperNode]:
        self.ctx.check_cancel()
        paper = self.source.get_paper(arxiv_id)
        if paper is None:
            return None
        score = self.selector.score(
            self.user_query,
            paper.get("title", ""),
            paper.get("abstract", ""),
        )
        node = PaperNode({**paper, "source": "Arxiv-Search", "select_score": score})
        with self._lock:
            self._all_nodes.append(node)
        return node

    def run(self) -> List[PaperNode]:
        self.ctx.emit(stage=2, type_="academic_stage_started")

        num_queries = self.hp.get("paper_search_queries", config.DEFAULT_HYPERPARAMS["paper_search_queries"])
        num_per_query = self.hp.get("paper_search_per_query", config.DEFAULT_HYPERPARAMS["paper_search_per_query"])

        queries = self.crawler.generate_arxiv_queries(self.user_query, num_queries=num_queries)
        print(f"[AcademicAgent] arxiv queries: {queries}")
        self.ctx.emit(stage=2, type_="arxiv_queries_generated", queries=queries)

        new_ids: List[str] = []
        for q in queries:
            try:
                ids = self.source.search(q, num=num_per_query, end_date=self.end_date)
                for aid in ids:
                    if self._is_new(aid):
                        new_ids.append(aid)
            except Exception as e:
                print(f"[AcademicAgent] search failed query={q!r}: {e}")

        if new_ids:
            # arxiv rate-limits concurrent requests; use a single worker (sequential).
            with ThreadPoolExecutor(max_workers=1) as ex:
                list(ex.map(self._fetch_and_score, new_ids))

        threshold = self.hp.get("selector_threshold", 0.5)
        recalled = sorted(
            [p for p in self._all_nodes if p.select_score >= threshold],
            key=PaperNode.sort_key,
            reverse=True,
        )

        # Emit events only for recalled papers so frontend and saved file stay consistent.
        for node in recalled:
            self.ctx.emit(
                stage=2,
                type_="paper_found",
                arxiv_id=node.arxiv_id,
                title=node.title,
                abstract=(node.abstract or "")[:200],
                pub_date=node.pub_date,
                score=node.select_score,
            )

        print(f"[AcademicAgent] total={len(self._all_nodes)}, recalled={len(recalled)}")
        self.ctx.emit(
            stage=2,
            type_="academic_stage_completed",
            total=len(self._all_nodes),
            recall_count=len(recalled),
        )
        return recalled
