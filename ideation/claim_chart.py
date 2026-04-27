import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import config
from llm import LLMClient, get_default_client, get_response_from_llm, extract_json_between_markers
from retrieval.patent_node import PatentNode


@dataclass
class ClaimChart:
    target_invention: Dict
    prior_patent_pub_no: str
    prior_patent_title: str
    prior_elements: List[Dict] = field(default_factory=list)
    invention_features: List[Dict] = field(default_factory=list)
    matches: List[Dict] = field(default_factory=list)
    overall_verdict: str = "unknown"
    risk_score: float = 0.0
    key_distinctions: List[str] = field(default_factory=list)
    suggested_modifications: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {
            "target_invention": self.target_invention,
            "prior_patent_pub_no": self.prior_patent_pub_no,
            "prior_patent_title": self.prior_patent_title,
            "prior_elements": self.prior_elements,
            "invention_features": self.invention_features,
            "matches": self.matches,
            "overall_verdict": self.overall_verdict,
            "risk_score": self.risk_score,
            "key_distinctions": self.key_distinctions,
            "suggested_modifications": self.suggested_modifications,
        }

    def to_markdown(self) -> str:
        title = self.target_invention.get("Title", "(未命名发明)")
        lines = [
            f"# Claim Chart: 《{title}》 vs {self.prior_patent_pub_no}",
            "",
            f"**现有专利：** {self.prior_patent_title} ({self.prior_patent_pub_no})",
            f"**风险评级：** `{self.overall_verdict}` (risk_score = {self.risk_score:.2f})",
            "",
            "## 元素级别比对",
            "",
            "| 现有专利元素 | 元素文本 | 本发明对应特征 | 匹配类型 | 判断依据 |",
            "|---|---|---|---|---|",
        ]
        prior_idx = {e["id"]: e for e in self.prior_elements}
        inv_idx = {f["id"]: f for f in self.invention_features}
        for m in self.matches:
            pid = m.get("prior_element_id", "")
            ptext = prior_idx.get(pid, {}).get("text", "")
            matched_ids = m.get("matched_invention_features", [])
            matched_texts = " / ".join(
                inv_idx.get(fid, {}).get("text", fid) for fid in matched_ids
            ) or "（无对应）"
            lines.append(
                f"| {pid} | {ptext} | {matched_texts} | {m.get('match_type', '')} | {m.get('reasoning', '')} |"
            )
        lines += ["", "## 关键区别点", ""]
        for d in self.key_distinctions:
            lines.append(f"- {d}")
        lines += ["", "## 修改建议", ""]
        for s in self.suggested_modifications:
            lines.append(f"- {s}")
        return "\n".join(lines)


class ClaimChartBuilder:
    def __init__(self, client: LLMClient = None, prompts_path: Path = None):
        self.client = client or get_default_client()
        prompts_path = prompts_path or (config.PROMPTS_DIR / "claim_chart_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))

    def decompose_claim(self, claim_text: str) -> List[Dict]:
        if not claim_text or not claim_text.strip():
            return []
        prompt = self.prompts["decompose_claim"].format(claim_text=claim_text)
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["decompose_claim_system"],
            client=self.client,
            temperature=0.2,
        )
        elements = extract_json_between_markers(text)
        return elements if isinstance(elements, list) else []

    def decompose_invention(self, idea: Dict) -> List[Dict]:
        prompt = self.prompts["decompose_invention"].format(
            title=idea.get("Title", ""),
            solution=idea.get("TechnicalSolution", ""),
            key_features="\n".join(f"- {kf}" for kf in idea.get("KeyFeatures", [])),
            embodiments="\n".join(f"- {e}" for e in idea.get("Embodiments", [])),
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["decompose_invention_system"],
            client=self.client,
            temperature=0.2,
        )
        elements = extract_json_between_markers(text)
        return elements if isinstance(elements, list) else []

    def match_elements(
        self,
        prior_patent: PatentNode,
        prior_elements: List[Dict],
        invention: Dict,
        invention_elements: List[Dict],
    ) -> Dict:
        prompt = self.prompts["match_elements"].format(
            prior_pub_no=prior_patent.pub_no,
            prior_title=prior_patent.title,
            prior_elements=json.dumps(prior_elements, ensure_ascii=False, indent=2),
            inv_title=invention.get("Title", ""),
            inv_elements=json.dumps(invention_elements, ensure_ascii=False, indent=2),
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["match_elements_system"],
            client=self.client,
            temperature=0.1,
            max_tokens=3000,
        )
        result = extract_json_between_markers(text)
        if not isinstance(result, dict):
            return {
                "matches": [],
                "overall_verdict": "unknown",
                "risk_score": 0.0,
                "key_distinctions": [],
                "suggested_modifications": [],
            }
        return result

    def build(
        self,
        invention: Dict,
        prior_patent: PatentNode,
        invention_elements: Optional[List[Dict]] = None,
    ) -> ClaimChart:
        claim_text = prior_patent.independent_claims[0] if prior_patent.independent_claims else ""
        prior_elements = self.decompose_claim(claim_text)
        if invention_elements is None:
            invention_elements = self.decompose_invention(invention)
        match_result = self.match_elements(
            prior_patent, prior_elements, invention, invention_elements
        )
        return ClaimChart(
            target_invention=invention,
            prior_patent_pub_no=prior_patent.pub_no,
            prior_patent_title=prior_patent.title,
            prior_elements=prior_elements,
            invention_features=invention_elements,
            matches=match_result.get("matches", []),
            overall_verdict=match_result.get("overall_verdict", "unknown"),
            risk_score=float(match_result.get("risk_score", 0.0)),
            key_distinctions=match_result.get("key_distinctions", []),
            suggested_modifications=match_result.get("suggested_modifications", []),
        )
