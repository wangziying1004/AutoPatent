import json
from pathlib import Path
from typing import List

import config
from llm import LLMClient, get_default_client, get_response_from_llm, parse_tagged_list


class Crawler:
    def __init__(self, client: LLMClient = None, prompts_path: Path = None):
        self.client = client or get_default_client()
        prompts_path = prompts_path or (config.PROMPTS_DIR / "retrieval_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))

    def generate_search_queries(self, user_query: str, num_queries: int = 5) -> List[str]:
        prompt = self.prompts["generate_query"].format(
            user_query=user_query, num_queries=num_queries
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["generate_query_system"],
            client=self.client,
            temperature=0.6,
        )
        queries = parse_tagged_list(text, "Search")
        return queries[:num_queries]

    def generate_web_queries(self, user_query: str, num_queries: int = 2) -> List[str]:
        prompt = self.prompts["generate_web_query"].format(
            user_query=user_query, num_queries=num_queries
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["generate_web_query_system"],
            client=self.client,
            temperature=0.6,
        )
        queries = parse_tagged_list(text, "Search")
        return queries[:num_queries]

    def generate_arxiv_queries(self, user_query: str, num_queries: int = 3) -> List[str]:
        prompt = self.prompts["generate_arxiv_query"].format(
            user_query=user_query, num_queries=num_queries
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["generate_arxiv_query_system"],
            client=self.client,
            temperature=0.6,
        )
        queries = parse_tagged_list(text, "Search")
        if not queries:
            # fallback: strip Chinese and use the raw query as one English search term
            import re
            english_only = re.sub(r"[一-鿿，。、；：""''【】《》]+", " ", user_query).strip()
            fallback = english_only if english_only else user_query
            queries = [fallback[:120]]
            print(f"[Crawler] generate_arxiv_queries: parse returned empty, using fallback: {queries}")
        return queries[:num_queries]

    def select_sections_to_expand(
        self,
        user_query: str,
        title: str,
        abstract: str,
        sections: List[str],
        max_sections: int = 3,
    ) -> List[str]:
        if not sections:
            return []
        prompt = self.prompts["select_section"].format(
            user_query=user_query,
            title=title,
            abstract=abstract,
            sections=", ".join(sections),
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["select_section_system"],
            client=self.client,
            temperature=0.3,
        )
        picked = parse_tagged_list(text, "Expand")
        valid = [s for s in picked if s in sections]
        return valid[:max_sections]
