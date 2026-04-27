import json
from pathlib import Path
from typing import Dict, List, Optional

import config
from llm import LLMClient, get_default_client, get_response_from_llm


class ClaimsGenerator:
    def __init__(self, client: LLMClient = None, prompts_path: Path = None):
        self.client = client or get_default_client()
        prompts_path = prompts_path or (config.PROMPTS_DIR / "drafting_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))

    @staticmethod
    def _summarize_high_risk(charts: List[Dict]) -> str:
        if not charts:
            return "无"
        lines = []
        for c in charts:
            if c.get("risk_score", 0) < 0.4:
                continue
            for m in c.get("matches", []):
                if m.get("match_type") in ("literal", "narrower", "equivalent"):
                    prior_id = m.get("prior_element_id", "")
                    prior_text = next(
                        (e.get("text", "") for e in c.get("prior_elements", []) if e.get("id") == prior_id),
                        "",
                    )
                    lines.append(
                        f"- 现有专利 {c.get('prior_patent_pub_no', '?')} 元素 {prior_id}: {prior_text}"
                    )
        return "\n".join(lines) if lines else "无"

    def generate_independent_claim(
        self, idea: Dict, charts: Optional[List[Dict]] = None
    ) -> str:
        prompt = self.prompts["independent_claim"].format(
            title=idea.get("Title", ""),
            problem=idea.get("TechnicalProblem", ""),
            solution=idea.get("TechnicalSolution", ""),
            key_features="\n".join(f"- {kf}" for kf in idea.get("KeyFeatures", [])),
            high_risk_elements=self._summarize_high_risk(charts or []),
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["independent_claim_system"],
            client=self.client,
            temperature=0.4,
            max_tokens=1500,
        )
        return text.strip()

    def generate_dependent_claims(
        self,
        independent_claim: str,
        idea: Dict,
        num_dependent: int = 8,
    ) -> str:
        prompt = self.prompts["dependent_claims"].format(
            independent_claim=independent_claim,
            key_features="\n".join(f"- {kf}" for kf in idea.get("KeyFeatures", [])),
            embodiments="\n".join(f"- {e}" for e in idea.get("Embodiments", [])),
            num_dependent=num_dependent,
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["dependent_claims_system"],
            client=self.client,
            temperature=0.5,
            max_tokens=2500,
        )
        return text.strip()
