import json
from pathlib import Path
from typing import Dict, List, Optional

import config
from app.events import AgentContext
from llm import LLMClient, get_default_client, get_response_from_llm, extract_json_between_markers
from retrieval.patent_node import PatentNode


class LandscapeAnalyzer:
    def __init__(
        self,
        client: LLMClient = None,
        prompts_path: Path = None,
        ctx: Optional[AgentContext] = None,
    ):
        self.client = client or get_default_client()
        prompts_path = prompts_path or (config.PROMPTS_DIR / "ideation_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))
        self.ctx = ctx or AgentContext.null()

    @staticmethod
    def _summarize_patents(patents: List[PatentNode], max_items: int = 30) -> str:
        lines = []
        for p in patents[:max_items]:
            claim = (p.independent_claims[0][:200] + "...") if p.independent_claims else ""
            lines.append(
                f"- 公开号 {p.pub_no} | 标题：{p.title} | 摘要：{p.abstract[:150]} | 独立 claim 节选：{claim}"
            )
        return "\n".join(lines)

    def analyze(self, user_query: str, patents: List[PatentNode]) -> Dict:
        self.ctx.check_cancel()
        self.ctx.emit(stage=2, type_="landscape_started", patent_count=len(patents))
        if not patents:
            report = {
                "tech_routes": [],
                "unexplored_gaps": [],
                "common_features": [],
                "opportunity_summary": "未检索到相关专利",
            }
            self.ctx.emit(stage=2, type_="landscape_done", report=report)
            return report
        prompt = self.prompts["landscape_analyze"].format(
            user_query=user_query,
            patents_summary=self._summarize_patents(patents),
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["landscape_system"],
            client=self.client,
            temperature=0.4,
            max_tokens=6000,
        )
        report = extract_json_between_markers(text)
        if not isinstance(report, dict):
            report = {
                "tech_routes": [],
                "unexplored_gaps": [],
                "common_features": [],
                "opportunity_summary": "解析失败",
                "_raw": text,
            }
        self.ctx.emit(stage=2, type_="landscape_done", report=report)
        return report
