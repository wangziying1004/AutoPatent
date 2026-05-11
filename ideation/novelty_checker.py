from typing import Dict, List, Optional, Tuple

import config
from app.events import AgentContext
from ideation.claim_chart import ClaimChart, ClaimChartBuilder
from ideation.idea_generator import IdeaGenerator
from retrieval.patent_node import PatentNode


class NoveltyChecker:
    def __init__(
        self,
        builder: Optional[ClaimChartBuilder] = None,
        idea_generator: Optional[IdeaGenerator] = None,
        hyperparams: Optional[dict] = None,
        ctx: Optional[AgentContext] = None,
    ):
        self.builder = builder or ClaimChartBuilder()
        self.idea_generator = idea_generator or IdeaGenerator()
        self.hp = {**config.DEFAULT_HYPERPARAMS, **(hyperparams or {})}
        self.ctx = ctx or AgentContext.null()

    @staticmethod
    def _select_top_k_relevant(
        idea: Dict, patents: List[PatentNode], k: int
    ) -> List[PatentNode]:
        return sorted(patents, key=PatentNode.sort_key, reverse=True)[:k]

    @staticmethod
    def _summarize_high_risk_charts(charts: List[ClaimChart]) -> str:
        lines = []
        for c in charts:
            if c.risk_score < 0.4:
                continue
            lines.append(
                f"- 现有专利 {c.prior_patent_pub_no} ({c.prior_patent_title}) | "
                f"verdict={c.overall_verdict} | risk={c.risk_score:.2f}"
            )
            for d in c.key_distinctions[:2]:
                lines.append(f"    区别点：{d}")
            for s in c.suggested_modifications[:2]:
                lines.append(f"    建议：{s}")
        return "\n".join(lines) if lines else "(无高风险冲突)"

    def check_one(
        self, idea: Dict, patents: List[PatentNode], idea_idx: int = 0, round_idx: int = 0
    ) -> Tuple[Dict, List[ClaimChart]]:
        self.ctx.check_cancel()
        top_k = self._select_top_k_relevant(idea, patents, k=self.hp["claim_chart_top_k"])
        invention_elements = self.builder.decompose_invention(idea)
        charts: List[ClaimChart] = []
        for prior in top_k:
            self.ctx.check_cancel()
            if not prior.independent_claims:
                continue
            try:
                chart = self.builder.build(idea, prior, invention_elements=invention_elements)
                charts.append(chart)
                self.ctx.emit(
                    stage=5,
                    type_="claim_chart_built",
                    idea_idx=idea_idx,
                    round=round_idx,
                    prior_pub_no=chart.prior_patent_pub_no,
                    prior_title=chart.prior_patent_title,
                    verdict=chart.overall_verdict,
                    risk_score=chart.risk_score,
                    chart=chart.to_dict(),
                )
            except Exception as e:
                print(f"[NoveltyChecker] build chart for {prior.pub_no} failed: {e}")
        return idea, charts

    def filter_and_refine(
        self,
        ideas: List[Dict],
        patents: List[PatentNode],
        max_refine_rounds: int = 2,
    ) -> List[Dict]:
        results = []
        for i, idea in enumerate(ideas):
            print(f"[NoveltyChecker] checking idea {i+1}/{len(ideas)}: {idea.get('Title', '?')}")
            self.ctx.emit(stage=5, type_="claim_chart_check_started", idea_idx=i + 1, idea_title=idea.get("Title", ""))
            current = idea
            charts: List[ClaimChart] = []
            for r in range(max_refine_rounds + 1):
                _, charts = self.check_one(current, patents, idea_idx=i + 1, round_idx=r)
                if not charts:
                    print(f"  无可比对的现有专利，标记为 novel")
                    break
                max_risk = max(c.risk_score for c in charts)
                print(f"  round {r}: max_risk = {max_risk:.2f}")
                self.ctx.emit(stage=5, type_="risk_evaluated", idea_idx=i + 1, round=r, max_risk=max_risk)
                if max_risk <= self.hp["partial_risk_score"]:
                    print(f"  风险可接受，通过")
                    break
                if r >= max_refine_rounds:
                    print(f"  已达最大改进轮次，仍存在中高风险，保留并标注")
                    break
                summary = self._summarize_high_risk_charts(charts)
                refined = self.idea_generator.refine_with_charts(current, summary)
                if refined is None:
                    print("  refine 失败，停止")
                    break
                current = refined
                self.ctx.emit(stage=5, type_="idea_refined", idea_idx=i + 1, round=r + 1, idea=current)
            max_risk = max((c.risk_score for c in charts), default=0.0)
            entry = {
                "idea": current,
                "charts": [c.to_dict() for c in charts],
                "max_risk_score": max_risk,
                "is_acceptable": max_risk <= self.hp["max_risk_score"],
            }
            results.append(entry)
            self.ctx.emit(stage=5, type_="idea_finalized", idea_idx=i + 1, max_risk=max_risk, is_acceptable=entry["is_acceptable"])
        return results
