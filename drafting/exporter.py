from pathlib import Path
from typing import Dict, List, Optional


class Exporter:
    def __init__(self, draft: Dict[str, str], claim_charts: Optional[List[Dict]] = None):
        self.draft = draft
        self.claim_charts = claim_charts or []

    def to_markdown(self) -> str:
        d = self.draft
        return "\n".join([
            f"# {d.get('title', '')}",
            "",
            "## 说明书摘要",
            d.get("abstract", ""),
            "",
            "## 技术领域",
            d.get("technical_field", ""),
            "",
            "## 背景技术",
            d.get("background", ""),
            "",
            "## 发明内容",
            d.get("invention_content", ""),
            "",
            "## 具体实施方式",
            d.get("embodiments", ""),
            "",
            "## 权利要求书",
            "",
            "**1.** " + d.get("independent_claim", "").lstrip("1.").lstrip(),
            "",
            d.get("dependent_claims", ""),
        ])

    def write_markdown(self, output_dir: Path, basename: str = "patent_draft") -> Path:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / f"{basename}.md"
        path.write_text(self.to_markdown(), encoding="utf-8")
        return path

    def write_docx(self, output_dir: Path, basename: str = "patent_draft") -> Path:
        from docx import Document
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        d = self.draft
        doc = Document()
        doc.add_heading(d.get("title", ""), level=0)

        sections = [
            ("说明书摘要", d.get("abstract", "")),
            ("技术领域", d.get("technical_field", "")),
            ("背景技术", d.get("background", "")),
            ("发明内容", d.get("invention_content", "")),
            ("具体实施方式", d.get("embodiments", "")),
        ]
        for heading, text in sections:
            doc.add_heading(heading, level=1)
            for para in text.split("\n"):
                if para.strip():
                    doc.add_paragraph(para)

        doc.add_heading("权利要求书", level=1)
        doc.add_paragraph("1. " + d.get("independent_claim", "").lstrip("1.").lstrip())
        for line in d.get("dependent_claims", "").split("\n"):
            if line.strip():
                doc.add_paragraph(line)

        path = output_dir / f"{basename}.docx"
        doc.save(str(path))
        return path

    def write_claim_charts_markdown(
        self, output_dir: Path, basename: str = "claim_charts"
    ) -> Path:
        from ideation.claim_chart import ClaimChart
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        sections = []
        for chart_dict in self.claim_charts:
            chart = ClaimChart(
                target_invention=chart_dict.get("target_invention", {}),
                prior_patent_pub_no=chart_dict.get("prior_patent_pub_no", ""),
                prior_patent_title=chart_dict.get("prior_patent_title", ""),
                prior_elements=chart_dict.get("prior_elements", []),
                invention_features=chart_dict.get("invention_features", []),
                matches=chart_dict.get("matches", []),
                overall_verdict=chart_dict.get("overall_verdict", ""),
                risk_score=chart_dict.get("risk_score", 0.0),
                key_distinctions=chart_dict.get("key_distinctions", []),
                suggested_modifications=chart_dict.get("suggested_modifications", []),
            )
            sections.append(chart.to_markdown())

        path = output_dir / f"{basename}.md"
        path.write_text("\n\n---\n\n".join(sections), encoding="utf-8")
        return path
