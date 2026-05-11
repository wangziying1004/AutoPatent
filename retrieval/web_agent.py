from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import config
from app.events import AgentContext
from retrieval.crawler import Crawler
from retrieval.selector import Selector
from retrieval.sources.web_search import WebSearchSource
from retrieval.web_node import WebNode


class WebDiscussionAgent:
    def __init__(
        self,
        user_query: str,
        source: Optional[WebSearchSource] = None,
        crawler: Optional[Crawler] = None,
        selector: Optional[Selector] = None,
        end_date: Optional[str] = None,
        hyperparams: Optional[dict] = None,
        ctx: Optional[AgentContext] = None,
    ):
        self.user_query = user_query
        self.source = source or WebSearchSource()
        self.crawler = crawler or Crawler()
        self.selector = selector or Selector()
        self.end_date = end_date
        self.hp = {**config.DEFAULT_HYPERPARAMS, **(hyperparams or {})}
        self.ctx = ctx or AgentContext.null()

    def run(self) -> List[WebNode]:
        self.ctx.emit(stage=3, type_="web_stage_started")

        num_queries = self.hp.get("web_search_queries", config.DEFAULT_HYPERPARAMS["web_search_queries"])
        num_per_query = self.hp.get("web_search_per_query", config.DEFAULT_HYPERPARAMS["web_search_per_query"])

        queries = self.crawler.generate_web_queries(self.user_query, num_queries=num_queries)
        print(f"[WebAgent] queries: {queries}")
        self.ctx.emit(stage=3, type_="web_queries_generated", queries=queries)

        seen_urls: set = set()
        all_nodes: List[WebNode] = []

        for q in queries:
            try:
                results = self.source.search(q, num=num_per_query, end_date=self.end_date)
            except Exception as e:
                print(f"[WebAgent] search failed query={q!r}: {e}")
                continue
            for item in results:
                url = item.get("url", "")
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                # Web results come pre-ranked by the search engine; no separate LLM scoring needed.
                node = WebNode({**item, "source": "Web-Search", "select_score": 1.0})
                all_nodes.append(node)

        # Emit events only for recalled nodes so frontend and saved file stay consistent.
        for node in all_nodes:
            self.ctx.emit(
                stage=3,
                type_="web_ref_found",
                url=node.url,
                title=node.title,
                snippet=(node.snippet or "")[:200],
                domain=node.domain,
                score=node.select_score,
            )

        print(f"[WebAgent] total={len(all_nodes)}, recalled={len(all_nodes)}")
        self.ctx.emit(
            stage=3,
            type_="web_stage_completed",
            total=len(all_nodes),
            recall_count=len(all_nodes),
        )
        return all_nodes
