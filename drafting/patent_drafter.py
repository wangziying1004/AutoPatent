import json
from pathlib import Path
from typing import Dict, List, Optional

import config
from app.events import AgentContext
from drafting.claims_generator import ClaimsGenerator
from llm import LLMClient, get_default_client, get_response_from_llm
from retrieval.patent_node import PatentNode


class PatentDrafter:
    def __init__(
        self,
        client: LLMClient = None,
        claims_generator: Optional[ClaimsGenerator] = None,
        prompts_path: Path = None,
        ctx: Optional[AgentContext] = None,
    ):
        self.client = client or get_default_client()
        self.claims_generator = claims_generator or ClaimsGenerator(client=self.client)
        prompts_path = prompts_path or (config.PROMPTS_DIR / "drafting_prompts.json")
        self.prompts = json.loads(Path(prompts_path).read_text(encoding="utf-8"))
        self.ctx = ctx or AgentContext.null()

    def _gen_section(self, key: str, **fmt_args) -> str:
        prompt = self.prompts[key].format(**fmt_args)
        text, _ = get_response_from_llm(
            prompt,
            system_message=self.prompts["section_system"],
            client=self.client,
            temperature=0.5,
            max_tokens=2500,
        )
        return text.strip()

    @staticmethod
    def _summarize_prior_patents(patents: List[PatentNode], max_items: int = 5) -> str:
        lines = []
        for p in patents[:max_items]:
            lines.append(
                f"- 公开号 {p.pub_no} | 标题：{p.title} | 摘要：{p.abstract[:200]}"
            )
        return "\n".join(lines) if lines else "无"

    def draft(
        self,
        idea: Dict,
        charts: Optional[List[Dict]] = None,
        prior_patents: Optional[List[PatentNode]] = None,
    ) -> Dict[str, str]:
        prior_patents = prior_patents or []
        prior_summary = self._summarize_prior_patents(prior_patents)

        self.ctx.check_cancel()
        self.ctx.emit(stage=6, type_="claim_drafting_started")
        print("[Stage3] 生成独立权利要求")
        independent_claim = self.claims_generator.generate_independent_claim(idea, charts)
        self.ctx.emit(stage=6, type_="independent_claim_done", text=independent_claim)

        self.ctx.check_cancel()
        print("[Stage3] 生成从属权利要求")
        dependent_claims = self.claims_generator.generate_dependent_claims(
            independent_claim, idea, num_dependent=8
        )
        self.ctx.emit(stage=6, type_="dependent_claims_done", text=dependent_claims)

        sections_to_draft = [
            ("technical_field", "技术领域", "section_technical_field",
                {"solution": idea.get("TechnicalSolution", "")}),
            ("background", "背景技术", "section_background",
                {"problem": idea.get("TechnicalProblem", ""), "prior_patents": prior_summary}),
            ("invention_content", "发明内容", "section_invention_content",
                {"problem": idea.get("TechnicalProblem", ""),
                 "solution": idea.get("TechnicalSolution", ""),
                 "independent_claim": independent_claim,
                 "key_features": "\n".join(f"- {kf}" for kf in idea.get("KeyFeatures", []))}),
            ("embodiments", "具体实施方式", "section_embodiments",
                {"independent_claim": independent_claim,
                 "dependent_claims": dependent_claims,
                 "embodiments": "\n".join(f"- {e}" for e in idea.get("Embodiments", []))}),
        ]
        results = {}
        for key, label, prompt_key, kwargs in sections_to_draft:
            self.ctx.check_cancel()
            self.ctx.emit(stage=6, type_="section_drafting_started", section=key, label=label)
            print(f"[Stage3] 撰写{label}")
            text = self._gen_section(prompt_key, **kwargs)
            results[key] = text
            self.ctx.emit(stage=6, type_="section_drafted", section=key, label=label, text=text)

        self.ctx.check_cancel()
        self.ctx.emit(stage=6, type_="section_drafting_started", section="abstract", label="说明书摘要")
        print("[Stage3] 撰写说明书摘要")
        abstract_section = self._gen_section(
            "section_abstract",
            solution=idea.get("TechnicalSolution", ""),
            benefits=results["invention_content"][-800:],
        )
        self.ctx.emit(stage=6, type_="section_drafted", section="abstract", label="说明书摘要", text=abstract_section)

        return {
            "title": idea.get("Title", "未命名发明"),
            "abstract": abstract_section,
            "technical_field": results["technical_field"],
            "background": results["background"],
            "invention_content": results["invention_content"],
            "embodiments": results["embodiments"],
            "independent_claim": independent_claim,
            "dependent_claims": dependent_claims,
        }
