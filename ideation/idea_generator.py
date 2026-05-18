import json
from pathlib import Path
from typing import Dict, List, Optional

import config
from app.events import AgentContext
from llm import LLMClient, get_default_client, get_response_from_llm, extract_json_between_markers


class IdeaGenerator:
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
    def _format_common_features(landscape_report: Dict) -> str:
        features = landscape_report.get("common_features", [])
        if not features:
            return "（暂无）"
        return "\n".join(f"- {f}" for f in features)

    @staticmethod
    def _format_external_refs(papers: List[Dict], web_refs: List[Dict]) -> str:
        lines = []
        for p in papers[:10]:
            abstract = (p.get("abstract") or "")[:150]
            lines.append(f"[论文] {p.get('title', '')} — {abstract}")
        for r in web_refs[:5]:
            snippet = (r.get("snippet") or "")[:100]
            lines.append(f"[网页/{r.get('domain', '')}] {r.get('title', '')} — {snippet}")
        return "\n".join(lines) if lines else "（无外部文献）"

    def _triz_analyze(
        self,
        user_query: str,
        landscape_report: Dict,
        prev_ideas: List[Dict],
        idx: int,
        papers: Optional[List[Dict]] = None,
        web_refs: Optional[List[Dict]] = None,
        avoid_refs: Optional[str] = None,
    ) -> Optional[Dict]:
        self.ctx.emit(stage=5, type_="triz_analysis_started", idx=idx)
        landscape_str = json.dumps(landscape_report, ensure_ascii=False, indent=2)
        prev_str = json.dumps(prev_ideas, ensure_ascii=False, indent=2) if prev_ideas else "无"
        common_features_str = self._format_common_features(landscape_report)
        external_refs_str = self._format_external_refs(papers or [], web_refs or [])
        prompt = self.prompts["triz_analyze"].format(
            user_query=user_query,
            landscape_report=landscape_str,
            prev_ideas=prev_str,
            idx=idx,
            common_features=common_features_str,
            external_refs_summary=external_refs_str,
        )
        if avoid_refs:
            prompt += (
                "\n\n【⚠ 强制回避约束（Stage 7 主动提问）】\n"
                "用户提供了以下参考资料，系统已检测到与现有方案存在技术重叠。\n"
                "重新生成 TRIZ 分析时，innovation_directions 中所有方向的核心技术手段"
                "必须与以下资料在技术实现层面无实质性重叠：\n"
                f"{avoid_refs}"
            )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["triz_system"],
            client=self.client,
            temperature=0.7,
        )
        result = extract_json_between_markers(text)
        if not isinstance(result, dict):
            print(f"[Stage5] idea {idx} TRIZ 分析 JSON 解析失败，跳过")
            print(f"[DEBUG TRIZ] 原始返回长度: {len(text)} chars")
            print(f"[DEBUG TRIZ] 原始返回内容:\n{text}")
            print(f"[DEBUG TRIZ] extract_json_between_markers 结果类型: {type(result)}, 值: {result}")
            return None
        self.ctx.emit(stage=5, type_="triz_analysis_done", idx=idx, triz=result)
        return result

    def generate_with_reflection(
        self,
        user_query: str,
        landscape_report: Dict,
        prev_ideas: List[Dict],
        idx: int,
        num_reflections: int = 3,
        papers: Optional[List[Dict]] = None,
        web_refs: Optional[List[Dict]] = None,
        avoid_refs: Optional[str] = None,
    ) -> Optional[Dict]:
        self.ctx.check_cancel()
        self.ctx.emit(stage=5, type_="idea_generation_started", idx=idx, total_reflections=num_reflections)

        triz = self._triz_analyze(
            user_query, landscape_report, prev_ideas, idx,
            papers=papers, web_refs=web_refs, avoid_refs=avoid_refs,
        )
        self.ctx.check_cancel()

        landscape_str = json.dumps(landscape_report, ensure_ascii=False, indent=2)
        prev_str = json.dumps(prev_ideas, ensure_ascii=False, indent=2) if prev_ideas else "无"
        triz_str = json.dumps(triz, ensure_ascii=False, indent=2) if triz else "TRIZ 分析暂不可用"
        common_features_str = self._format_common_features(landscape_report)
        external_refs_str = self._format_external_refs(papers or [], web_refs or [])

        first_prompt = self.prompts["idea_from_triz"].format(
            user_query=user_query,
            landscape_report=landscape_str,
            triz_analysis=triz_str,
            prev_ideas=prev_str,
            idx=idx,
            num_reflections=num_reflections,
            common_features=common_features_str,
            external_refs_summary=external_refs_str,
        )
        if avoid_refs:
            first_prompt += (
                "\n\n【⚠ 强制回避约束（Stage 7 主动提问）】\n"
                "本 idea 的所有 KeyFeatures（尤其是【核心区别特征】）必须与以下参考资料"
                "在技术实现层面无实质性重叠。这是硬性约束，不得违反：\n"
                f"{avoid_refs}"
            )
        msg_history: List[dict] = []
        text, msg_history = get_response_from_llm(
            first_prompt,
            system_message=self.prompts["idea_system"],
            msg_history=msg_history,
            client=self.client,
            temperature=0.8,
        )
        idea = extract_json_between_markers(text)
        if not isinstance(idea, dict):
            print(f"[Stage5] idea {idx} 首轮解析失败")
            self.ctx.emit(stage=5, type_="idea_failed", idx=idx, reason="首轮 JSON 解析失败")
            return None
        self.ctx.emit(stage=5, type_="idea_generated", idx=idx, round=1, idea=idea)

        for r in range(num_reflections - 1):
            self.ctx.check_cancel()
            reflection_prompt = self.prompts["idea_reflection"].format(
                current_round=r + 2, num_reflections=num_reflections
            )
            text, msg_history = get_response_from_llm(
                reflection_prompt,
                system_message=self.prompts["idea_system"],
                msg_history=msg_history,
                client=self.client,
                temperature=0.5,
            )
            new_idea = extract_json_between_markers(text)
            if isinstance(new_idea, dict):
                idea = new_idea
                self.ctx.emit(stage=5, type_="idea_generated", idx=idx, round=r + 2, idea=idea)
            if "I am done" in text:
                break
        return idea

    def check_external_overlap(
        self,
        idea: Dict,
        papers: List[Dict],
        web_refs: List[Dict],
        papers_top_k: Optional[int] = None,
        web_top_k: Optional[int] = None,
    ) -> Optional[Dict]:
        if not papers and not web_refs:
            return None
        papers_slice = papers if papers_top_k is None else papers[:papers_top_k]
        web_slice = web_refs if web_top_k is None else web_refs[:web_top_k]
        papers_summary = "\n".join(
            f"- [{p.get('arxiv_id', '')}] {p.get('title', '')} — {(p.get('abstract') or '')[:200]}"
            for p in papers_slice
        ) or "（无）"
        web_refs_summary = "\n".join(
            f"- [{r.get('domain', r.get('url', '')[:40])}] {r.get('title', '')} — {(r.get('snippet') or '')[:200]}"
            for r in web_slice
        ) or "（无）"
        prompt = self.prompts["external_overlap_check"].format(
            idea_json=json.dumps(idea, ensure_ascii=False, indent=2),
            papers_summary=papers_summary,
            web_refs_summary=web_refs_summary,
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["external_overlap_check_system"],
            client=self.client,
            temperature=0.3,
        )
        result = extract_json_between_markers(text)
        if not isinstance(result, dict) or "overall_risk" not in result:
            print("[Stage5] external_overlap_check JSON parse failed")
            return None
        valid_risks = {"low", "medium", "high"}
        if result.get("overall_risk") not in valid_risks:
            result["overall_risk"] = "low"
        result.setdefault("overlapping_sources", [])
        result.setdefault("non_overlapping_features", [])
        result.setdefault("recommendation", "")
        return result

    def refine_with_charts(
        self,
        idea: Dict,
        charts_summary: str,
    ) -> Optional[Dict]:
        prompt = self.prompts["refine_with_charts"].format(
            idea_json=json.dumps(idea, ensure_ascii=False, indent=2),
            charts_summary=charts_summary,
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["refine_with_charts_system"],
            client=self.client,
            temperature=0.6,
        )
        new_idea = extract_json_between_markers(text)
        if isinstance(new_idea, dict):
            return new_idea
        return None

    def refine_with_overlap(
        self,
        idea: Dict,
        overlap_summary: str,
    ) -> Optional[Dict]:
        prompt = self.prompts["refine_with_overlap"].format(
            idea_json=json.dumps(idea, ensure_ascii=False, indent=2),
            overlap_summary=overlap_summary,
        )
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["refine_with_overlap_system"],
            client=self.client,
            temperature=0.6,
        )
        new_idea = extract_json_between_markers(text)
        if isinstance(new_idea, dict):
            return new_idea
        return None
