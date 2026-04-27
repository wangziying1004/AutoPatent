import json
from pathlib import Path
from typing import Dict, List, Optional

import config
from llm import LLMClient, get_default_client, get_response_from_llm, extract_json_between_markers
from retrieval.patent_node import PatentNode


class SelfReviewer:
    def __init__(self, client: LLMClient = None, prompts_path: Path = None):
        self.client = client or get_default_client()
        prompts_path = prompts_path or (config.PROMPTS_DIR / "drafting_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))

    @staticmethod
    def assemble_full_draft(draft: Dict[str, str]) -> str:
        parts = [
            f"# {draft.get('title', '')}",
            "",
            "## 说明书摘要",
            draft.get("abstract", ""),
            "",
            "## 技术领域",
            draft.get("technical_field", ""),
            "",
            "## 背景技术",
            draft.get("background", ""),
            "",
            "## 发明内容",
            draft.get("invention_content", ""),
            "",
            "## 具体实施方式",
            draft.get("embodiments", ""),
            "",
            "## 权利要求书",
            "",
            "1. " + draft.get("independent_claim", "").lstrip("1.").lstrip(),
            "",
            draft.get("dependent_claims", ""),
        ]
        return "\n".join(parts)

    def review(
        self,
        draft: Dict[str, str],
        prior_patents: Optional[List[PatentNode]] = None,
    ) -> Dict:
        prior_patents = prior_patents or []
        prior_summary = "\n".join(
            f"- {p.pub_no}: {p.title} | {p.abstract[:150]}"
            for p in prior_patents[:5]
        ) or "无"
        prompt = self.prompts["self_review"].format(
            full_draft=self.assemble_full_draft(draft),
            prior_patents_summary=prior_summary,
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["self_review_system"],
            client=self.client,
            temperature=0.3,
            max_tokens=2500,
        )
        result = extract_json_between_markers(text)
        if not isinstance(result, dict):
            result = {
                "novelty_concerns": [],
                "inventiveness_concerns": [],
                "support_issues": [],
                "clarity_issues": [],
                "formal_issues": [],
                "decision": "unknown",
                "key_recommendations": [],
                "_raw": text,
            }
        return result
