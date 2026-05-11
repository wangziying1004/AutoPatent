import threading
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import config
from app.events import AgentContext
from retrieval.crawler import Crawler
from retrieval.patent_node import PatentNode
from retrieval.selector import Selector
from retrieval.sources.base import PatentSourceBase
from retrieval.sources.google_patents_cn import GooglePatentsCN


class PatentRetrievalAgent:
    def __init__(
        self,
        user_query: str,
        source: Optional[PatentSourceBase] = None,
        crawler: Optional[Crawler] = None,
        selector: Optional[Selector] = None,
        end_date: Optional[str] = None,
        hyperparams: Optional[dict] = None,
        ctx: Optional[AgentContext] = None,
    ):
        self.user_query = user_query
        self.source = source or GooglePatentsCN()
        self.crawler = crawler or Crawler()
        self.selector = selector or Selector()
        self.end_date = end_date
        self.hp = {**config.DEFAULT_HYPERPARAMS, **(hyperparams or {})}
        self.ctx = ctx or AgentContext.null()

        self.root = PatentNode({
            "title_cn": user_query,
            "source": "Root",
            "extra": {
                "touch_pub_nos": [],
                "touch_family_ids": [],
                "all_patents": [],
                "recall_patents": [],
            },
        })
        self.papers_queue: List[PatentNode] = []
        self.expand_start = 0
        self.lock = threading.Lock()

    def _is_new(self, pub_no: str, family_id: str = "") -> bool:
        with self.lock:
            if pub_no in self.root.extra["touch_pub_nos"]:
                return False
            if family_id and family_id in self.root.extra["touch_family_ids"]:
                return False
            self.root.extra["touch_pub_nos"].append(pub_no)
            if family_id:
                self.root.extra["touch_family_ids"].append(family_id)
            return True

    def _record_patent(self, node: PatentNode):
        with self.lock:
            self.root.extra["all_patents"].append(node.pub_no)
            if node.select_score >= self.hp["selector_threshold"]:
                self.root.extra["recall_patents"].append(node.pub_no)
            self.papers_queue.append(node)

    def _fetch_and_score(
        self, pub_no: str, source_tag: str, depth: int,
        rank_idx: Optional[int] = None, rank_total: int = 1,
    ) -> Optional[PatentNode]:
        self.ctx.check_cancel()
        detail = self.source.get_patent(pub_no)
        if not detail:
            return None
        family_id = detail.get("family_id", "")
        if not self._is_new(pub_no, family_id):
            return None
        self.ctx.check_cancel()
        if rank_idx is not None:
            # Google Patents already returns results in relevance order;
            # map position to [threshold, 1.0] so all search results clear selector_threshold
            # while preserving ranking as expansion priority signal.
            threshold = self.hp["selector_threshold"]
            score = threshold + (1.0 - threshold) * (rank_total - rank_idx) / rank_total
        else:
            score = self.selector.score(
                self.user_query,
                detail.get("title_cn", "") or detail.get("title_en", ""),
                detail.get("abstract", ""),
            )
        node_attrs = {
            **detail,
            "depth": depth,
            "source": source_tag,
            "select_score": score,
        }
        node_attrs.pop("_raw_citations", None)
        node = PatentNode(node_attrs)
        self._record_patent(node)
        self.ctx.emit(
            stage=1,
            type_="patent_found",
            pub_no=node.pub_no,
            title=node.title,
            abstract=(node.abstract or "")[:200],
            applicants=node.applicants,
            pub_date=node.pub_date,
            score=node.select_score,
            source=node.source,
            depth=node.depth,
        )
        return node

    def search(self):
        self.ctx.check_cancel()
        queries = self.crawler.generate_search_queries(
            self.user_query, num_queries=self.hp["search_queries"]
        )
        print(f"[Stage1.search] queries: {queries}")
        self.ctx.emit(stage=1, type_="queries_generated", queries=queries)

        def _do_query(q: str):
            self.root.child[q] = []
            try:
                pub_nos = self.source.search(
                    q,
                    num=self.hp["search_patents_per_query"],
                    end_date=self.end_date,
                )
            except Exception as e:
                print(f"[Stage1.search] query={q} failed: {e}")
                return
            total = len(pub_nos)
            for idx, pub_no in enumerate(pub_nos):
                node = self._fetch_and_score(
                    pub_no, source_tag="Search", depth=0,
                    rank_idx=idx, rank_total=total,
                )
                if node is not None:
                    self.root.child[q].append(node)

        with ThreadPoolExecutor(max_workers=self.hp["threads_num"]) as ex:
            list(ex.map(_do_query, queries))

    def expand(self, depth: int):
        candidates = sorted(
            self.papers_queue[self.expand_start:],
            key=PatentNode.sort_key,
            reverse=True,
        )
        if depth > 0:
            candidates = candidates[: self.hp["expand_patents_per_layer"]]
        self.expand_start = len(self.papers_queue)

        def _expand_one(parent: PatentNode):
            try:
                citations = self.source.get_citations(parent.pub_no)
            except Exception as e:
                print(f"[Stage1.expand] get_citations({parent.pub_no}) failed: {e}")
                return
            for relation_type in ("cites", "cited_by"):
                pub_nos = citations.get(relation_type, []) or []
                if relation_type not in parent.child:
                    parent.child[relation_type] = []
                for pub_no in pub_nos[: self.hp["expand_patents_per_layer"]]:
                    if not pub_no:
                        continue
                    child_node = self._fetch_and_score(
                        pub_no,
                        source_tag=f"Expand-{relation_type}",
                        depth=parent.depth + 1,
                    )
                    if child_node is not None:
                        parent.child[relation_type].append(child_node)

        with ThreadPoolExecutor(max_workers=self.hp["threads_num"]) as ex:
            list(ex.map(_expand_one, candidates))

    def run(self) -> PatentNode:
        self.ctx.emit(stage=1, type_="stage_started")
        self.search()
        for d in range(self.hp["expand_layers"]):
            self.ctx.check_cancel()
            print(f"[Stage1] expand layer {d+1}/{self.hp['expand_layers']}")
            self.ctx.emit(stage=1, type_="expand_layer_started", layer=d + 1, total=self.hp["expand_layers"])
            self.expand(d)
        total = len(self.root.extra["all_patents"])
        recall_count = len(self.root.extra["recall_patents"])
        print(f"[Stage1] done. total={total}, recall={recall_count}")
        self.ctx.emit(stage=1, type_="stage_completed", total=total, recall_count=recall_count)
        return self.root

    def get_recalled_patents(self) -> List[PatentNode]:
        all_nodes = self.root.flatten()
        unique_by_pub = {}
        for n in all_nodes:
            if n.pub_no and n.select_score >= self.hp["selector_threshold"]:
                if n.pub_no not in unique_by_pub:
                    unique_by_pub[n.pub_no] = n
        return sorted(unique_by_pub.values(), key=PatentNode.sort_key, reverse=True)
