import json
from pathlib import Path
from typing import List

import config
from llm import LLMClient, get_default_client, get_response_from_llm


class Selector:
    def __init__(self, client: LLMClient = None, prompts_path: Path = None):
        self.client = client or get_default_client()
        prompts_path = prompts_path or (config.PROMPTS_DIR / "retrieval_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))

    def score(self, user_query: str, title: str, abstract: str) -> float:
        prompt = self.prompts["score_relevance"].format(
            user_query=user_query, title=title, abstract=abstract
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["score_relevance_system"],
            client=self.client,
            temperature=0.0,
            max_tokens=8,
        )
        text_lower = text.strip().lower()
        if text_lower.startswith("true"):
            return 1.0
        if text_lower.startswith("false"):
            return 0.0
        if "true" in text_lower:
            return 0.7
        return 0.0

    def batch_score(self, user_query: str, patents: List[dict]) -> List[float]:
        scores = []
        for p in patents:
            try:
                scores.append(self.score(user_query, p.get("title", ""), p.get("abstract", "")))
            except Exception as e:
                print(f"[Selector] score failed for {p.get('pub_no', '?')}: {e}")
                scores.append(0.0)
        return scores
