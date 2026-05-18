import json
from pathlib import Path
from typing import Dict, List, Optional

import config
from app.events import AgentContext
from llm import LLMClient, get_default_client, get_response_from_llm, extract_json_between_markers
from retrieval.patent_node import PatentNode
from retrieval.paper_node import PaperNode
from retrieval.web_node import WebNode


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
        return "\n".join(lines) if lines else "(暂无相关专利)"

    @staticmethod
    def _summarize_papers(papers: List[PaperNode], max_items: int = 15) -> str:
        lines = []
        for p in papers[:max_items]:
            method_snippet = (p.method_text[:200] + "...") if p.method_text else "（暂无方法章节）"
            lines.append(
                f"- arXiv:{p.arxiv_id} | 标题：{p.title} | "
                f"摘要：{p.abstract[:150]} | 核心方法：{method_snippet}"
            )
        return "\n".join(lines) if lines else "(暂无相关学术论文)"

    @staticmethod
    def _summarize_web_refs(web_refs: List[WebNode], max_items: int = 15) -> str:
        lines = []
        for r in web_refs[:max_items]:
            lines.append(
                f"- [{r.domain}] {r.title} | {r.snippet[:200]}"
            )
        return "\n".join(lines) if lines else "(暂无相关网络讨论)"

    def analyze(
        self,
        user_query: str,
        patents: List[PatentNode],
        papers: Optional[List[PaperNode]] = None,
        web_refs: Optional[List[WebNode]] = None,
    ) -> Dict:
        papers = papers or []
        web_refs = web_refs or []
        self.ctx.check_cancel()
        self.ctx.emit(
            stage=4, type_="landscape_started",
            patent_count=len(patents),
            paper_count=len(papers),
            web_ref_count=len(web_refs),
        )
        print(f"[Stage4] 开始全景分析：专利 {len(patents)} 篇 / 论文 {len(papers)} 篇 / 网页 {len(web_refs)} 条")
        if not patents and not papers and not web_refs:
            report = {
                "tech_routes": [],
                "unexplored_gaps": [],
                "common_features": [],
                "academic_insights": [],
                "web_insights": [],
                "opportunity_summary": "未检索到相关专利、论文或网络讨论",
            }
            self.ctx.emit(stage=4, type_="landscape_done", report=report)
            return report

        prompt = self.prompts["landscape_analyze"].format(
            user_query=user_query,
            patents_summary=self._summarize_patents(patents),
            papers_summary=self._summarize_papers(papers),
            web_refs_summary=self._summarize_web_refs(web_refs),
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
                "academic_insights": [],
                "web_insights": [],
                "opportunity_summary": "解析失败",
                "_raw": text,
            }
        gaps = len(report.get("unexplored_gaps", []))
        common = len(report.get("common_features", []))
        print(f"[Stage4] 全景分析完成：技术空白 {gaps} 条 / 共性特征 {common} 条")
        self.ctx.emit(stage=4, type_="landscape_done", report=report)
        return report
