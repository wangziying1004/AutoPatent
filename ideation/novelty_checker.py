from typing import Any, Dict, List, Optional, Tuple

import config
from app.events import AgentContext
from ideation.claim_chart import ClaimChart, ClaimChartBuilder
from ideation.idea_generator import IdeaGenerator
from retrieval.patent_node import PatentNode


_RISK_ORDER = ["low", "medium", "high"]


def _risk_exceeds(overall_risk: str, acceptable: str) -> bool:
    """Return True if overall_risk is stricter than acceptable level."""
    try:
        return _RISK_ORDER.index(overall_risk) > _RISK_ORDER.index(acceptable)
    except ValueError:
        return True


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

    @staticmethod
    def _summarize_overlap(overlap: Dict) -> str:
        lines = []
        for src in overlap.get("overlapping_sources", []):
            if src.get("overlap_level") in ("partial", "significant"):
                lines.append(
                    f"- [{src.get('source_type', '?')}] {src.get('source_title', '')} "
                    f"| level={src.get('overlap_level')}"
                )
                for a in src.get("overlap_aspects", [])[:3]:
                    lines.append(f"    重合点：{a}")
        rec = overlap.get("recommendation", "")
        if rec:
            lines.append(f"综合建议：{rec}")
        return "\n".join(lines) if lines else "(无显著重合)"

    def check_one(
        self, idea: Dict, patents: List[PatentNode], idea_idx: int = 0, round_idx: int = 0
    ) -> Tuple[Dict, List[ClaimChart]]:
        self.ctx.check_cancel()
        k = self.hp["claim_chart_top_k"] or len(patents)
        top_k = self._select_top_k_relevant(idea, patents, k=k)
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
                print(f"[Stage5] build chart for {prior.pub_no} failed: {e}")
        return idea, charts

    def filter_and_refine(
        self,
        ideas: List[Dict],
        patents: List[PatentNode],
        max_refine_rounds: int = 2,
        papers: Optional[List[Any]] = None,
        web_refs: Optional[List[Any]] = None,
    ) -> List[Dict]:
        papers = papers or []
        web_refs = web_refs or []
        papers_dicts = [p.to_dict() if hasattr(p, "to_dict") else p for p in papers]
        web_refs_dicts = [r.to_dict() if hasattr(r, "to_dict") else r for r in web_refs]
        acceptable_risk = self.hp.get("overlap_check_acceptable_risk", "low")

        results = []
        for i, idea in enumerate(ideas):
            print(f"[Stage5] checking idea {i+1}/{len(ideas)}: {idea.get('Title', '?')}")
            self.ctx.emit(
                stage=5, type_="claim_chart_check_started",
                idea_idx=i + 1, idea_title=idea.get("Title", "")
            )
            current = idea

            # ── 阶段 A：claim chart 规避循环 ──────────────────────────────
            charts: List[ClaimChart] = []
            patent_acceptable = True
            for r in range(max_refine_rounds + 1):
                _, charts = self.check_one(current, patents, idea_idx=i + 1, round_idx=r)
                if not charts:
                    print(f"  无可比对的现有专利，标记为 novel")
                    patent_acceptable = True
                    break
                max_risk = max(c.risk_score for c in charts)
                print(f"  [patent] round {r}: max_risk = {max_risk:.2f}")
                self.ctx.emit(
                    stage=5, type_="risk_evaluated",
                    idea_idx=i + 1, round=r, max_risk=max_risk
                )
                if max_risk <= self.hp["partial_risk_score"]:
                    print(f"  [patent] 风险可接受，通过")
                    patent_acceptable = True
                    break
                if r >= max_refine_rounds:
                    patent_acceptable = max_risk <= self.hp["max_risk_score"]
                    print(f"  [patent] 已达最大轮次，patent_acceptable={patent_acceptable}")
                    break
                summary = self._summarize_high_risk_charts(charts)
                refined = self.idea_generator.refine_with_charts(current, summary)
                if refined is None:
                    print("  [patent] refine 失败，停止")
                    patent_acceptable = False
                    break
                current = refined
                self.ctx.emit(
                    stage=5, type_="idea_refined",
                    idea_idx=i + 1, round=r + 1, idea=current, source="patent"
                )

            patent_risk = max((c.risk_score for c in charts), default=0.0)

            # ── 阶段 B：外部文献查重循环 ──────────────────────────────────
            ext_acceptable = True
            external_overlap: Optional[Dict] = None
            ext_overall_risk: Optional[str] = None

            if papers_dicts or web_refs_dicts:
                ext_acceptable = False  # 有数据才需要真正通过
                for r in range(max_refine_rounds + 1):
                    self.ctx.check_cancel()
                    print(f"  [overlap] round {r}: running external overlap check...")
                    try:
                        external_overlap = self.idea_generator.check_external_overlap(
                            current, papers_dicts, web_refs_dicts,
                            papers_top_k=self.hp.get("overlap_check_papers_top_k"),
                            web_top_k=self.hp.get("overlap_check_web_top_k"),
                        )
                    except Exception as e:
                        print(f"  [overlap] check failed: {e}")
                        ext_acceptable = True  # 失败时不阻断
                        break

                    if not external_overlap:
                        ext_acceptable = True
                        break

                    ext_overall_risk = external_overlap.get("overall_risk", "high")
                    self.ctx.emit(
                        stage=5,
                        type_="external_overlap_per_idea",
                        idea_idx=i + 1,
                        round=r,
                        overall_risk=ext_overall_risk,
                        overlapping_sources=external_overlap.get("overlapping_sources", []),
                        non_overlapping_features=external_overlap.get("non_overlapping_features", []),
                        recommendation=external_overlap.get("recommendation", ""),
                    )

                    if not _risk_exceeds(ext_overall_risk, acceptable_risk):
                        print(f"  [overlap] round {r}: risk={ext_overall_risk}, 通过")
                        ext_acceptable = True
                        break

                    if r >= max_refine_rounds:
                        ext_acceptable = False
                        print(f"  [overlap] 已达最大轮次，ext_acceptable=False (risk={ext_overall_risk})")
                        break

                    overlap_summary = self._summarize_overlap(external_overlap)
                    refined = self.idea_generator.refine_with_overlap(current, overlap_summary)
                    if refined is None:
                        print("  [overlap] refine 失败，停止")
                        ext_acceptable = False
                        break
                    current = refined
                    self.ctx.emit(
                        stage=5, type_="idea_refined",
                        idea_idx=i + 1, round=r + 1, idea=current, source="overlap"
                    )

            is_acceptable = patent_acceptable and ext_acceptable
            entry = {
                "idea": current,
                "charts": [c.to_dict() for c in charts],
                "patent_max_risk": patent_risk,
                "patent_acceptable": patent_acceptable,
                "ext_overall_risk": ext_overall_risk,
                "ext_acceptable": ext_acceptable,
                "external_overlap": external_overlap,
                "is_acceptable": is_acceptable,
            }
            results.append(entry)
            self.ctx.emit(
                stage=5, type_="idea_finalized",
                idea_idx=i + 1,
                patent_max_risk=patent_risk,
                patent_acceptable=patent_acceptable,
                ext_overall_risk=ext_overall_risk,
                ext_acceptable=ext_acceptable,
                is_acceptable=is_acceptable,
            )
        return results
