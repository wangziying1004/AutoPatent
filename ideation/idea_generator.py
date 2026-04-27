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

    def generate_with_reflection(
        self,
        user_query: str,
        landscape_report: Dict,
        prev_ideas: List[Dict],
        idx: int,
        num_reflections: int = 3,
    ) -> Optional[Dict]:
        self.ctx.check_cancel()
        self.ctx.emit(stage=2, type_="idea_generation_started", idx=idx, total_reflections=num_reflections)
        landscape_str = json.dumps(landscape_report, ensure_ascii=False, indent=2)
        prev_str = json.dumps(prev_ideas, ensure_ascii=False, indent=2) if prev_ideas else "无"

        first_prompt = self.prompts["idea_first"].format(
            user_query=user_query,
            landscape_report=landscape_str,
            prev_ideas=prev_str,
            idx=idx,
            num_reflections=num_reflections,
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
            print(f"[IdeaGenerator] idea {idx} 首轮解析失败")
            self.ctx.emit(stage=2, type_="idea_failed", idx=idx, reason="首轮 JSON 解析失败")
            return None
        self.ctx.emit(stage=2, type_="idea_generated", idx=idx, round=1, idea=idea)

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
                self.ctx.emit(stage=2, type_="idea_generated", idx=idx, round=r + 2, idea=idea)
            if "I am done" in text:
                break
        return idea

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
