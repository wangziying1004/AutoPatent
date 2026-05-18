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
        queries: Optional[List[str]] = None,
    ):
        self.user_query = user_query
        self.source = source or ArxivSource()
        self.crawler = crawler or Crawler()
        self.selector = selector or Selector()
        self.end_date = end_date
        self.hp = {**config.DEFAULT_HYPERPARAMS, **(hyperparams or {})}
        self.ctx = ctx or AgentContext.null()
        self._preset_queries = queries
        self._seen_ids: set = set()
        self._lock = threading.Lock()
        self._all_nodes: List[PaperNode] = []

    def _is_new(self, arxiv_id: str) -> bool:
        with self._lock:
            if arxiv_id in self._seen_ids:
                return False
            self._seen_ids.add(arxiv_id)
            return True

    def _fetch_and_score(
        self,
        arxiv_id: str,
        source_tag: str = "Arxiv-Search",
        depth: int = 0,
        parent_id: str = "",
        expanded_sections: Optional[List[str]] = None,
        rank_idx: Optional[int] = None,
        rank_total: int = 1,
    ) -> Optional[PaperNode]:
        self.ctx.check_cancel()
        paper = self.source.get_paper(arxiv_id)
        if paper is None:
            return None
        if rank_idx is not None:
            threshold = self.hp.get("selector_threshold", 0.5)
            score = threshold + (1.0 - threshold) * (rank_total - rank_idx) / rank_total
        else:
            score = self.selector.score(
                self.user_query,
                paper.get("title", ""),
                paper.get("abstract", ""),
            )
        node = PaperNode({
            **paper,
            "source": source_tag,
            "select_score": score,
            "depth": depth,
            "parent_id": parent_id,
            "expanded_sections": expanded_sections or [],
        })
        with self._lock:
            self._all_nodes.append(node)
        return node

    def run(self) -> List[PaperNode]:
        self.ctx.emit(stage=2, type_="academic_stage_started")

        num_queries = self.hp.get("external_search_queries", config.DEFAULT_HYPERPARAMS["external_search_queries"])
        num_per_query = self.hp.get("external_search_per_query", config.DEFAULT_HYPERPARAMS["external_search_per_query"])
        expand_layers = self.hp.get("paper_expand_layers", config.DEFAULT_HYPERPARAMS["paper_expand_layers"])
        expand_per_layer = self.hp.get(
            "paper_expand_papers_per_layer",
            config.DEFAULT_HYPERPARAMS["paper_expand_papers_per_layer"],
        )

        if self._preset_queries is not None:
            queries = self._preset_queries
        else:
            queries = self.crawler.generate_arxiv_queries(self.user_query, num_queries=num_queries)
        print(f"[Stage2] arxiv queries: {queries}")
        self.ctx.emit(stage=2, type_="arxiv_queries_generated", queries=queries)

        # (arxiv_id, rank_idx, rank_total) for position-based scoring like patent depth=0
        new_id_ranks: List[tuple] = []
        for q in queries:
            try:
                ids = self.source.search(q, num=num_per_query, end_date=self.end_date)
                total = len(ids)
                for idx, aid in enumerate(ids):
                    if self._is_new(aid):
                        new_id_ranks.append((aid, idx, total))
            except Exception as e:
                print(f"[Stage2] search failed query={q!r}: {e}")

        if new_id_ranks:
            # arxiv rate-limits concurrent requests; use a single worker (sequential).
            with ThreadPoolExecutor(max_workers=1) as ex:
                list(ex.map(
                    lambda t: self._fetch_and_score(t[0], rank_idx=t[1], rank_total=t[2]),
                    new_id_ranks,
                ))

        threshold = self.hp.get("selector_threshold", 0.5)
        for layer in range(expand_layers):
            candidates = sorted(
                [
                    p for p in self._all_nodes
                    if p.depth == layer and p.select_score >= threshold
                ],
                key=PaperNode.sort_key,
                reverse=True,
            )[:expand_per_layer]
            if not candidates:
                break
            self.ctx.emit(
                stage=2,
                type_="academic_expansion_started",
                layer=layer + 1,
                parent_count=len(candidates),
            )
            for parent in candidates:
                self.ctx.check_cancel()
                sections = self.source.get_sections(parent.arxiv_id)
                selected_sections = self.crawler.select_sections_to_expand(
                    self.user_query,
                    parent.title,
                    parent.abstract,
                    sections,
                    max_sections=3,
                )
                self.ctx.emit(
                    stage=2,
                    type_="paper_sections_selected",
                    arxiv_id=parent.arxiv_id,
                    title=parent.title,
                    layer=layer + 1,
                    sections=selected_sections,
                )
                cited_ids = self.source.get_citations(
                    parent.arxiv_id,
                    sections=selected_sections,
                    max_ids=expand_per_layer,
                )
                for cited_id in cited_ids:
                    if not self._is_new(cited_id):
                        continue
                    self._fetch_and_score(
                        cited_id,
                        source_tag="Arxiv-Expand",
                        depth=layer + 1,
                        parent_id=parent.arxiv_id,
                        expanded_sections=selected_sections,
                    )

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
                source=node.source,
                depth=node.depth,
                parent_id=node.parent_id,
            )

        print(f"[Stage2] total={len(self._all_nodes)}, recalled={len(recalled)}")
        self.ctx.emit(
            stage=2,
            type_="academic_stage_completed",
            total=len(self._all_nodes),
            recall_count=len(recalled),
        )
        return recalled
