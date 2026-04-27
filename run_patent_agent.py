import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import config
from drafting import Exporter, PatentDrafter, SelfReviewer
from ideation import IdeaGenerator, LandscapeAnalyzer, NoveltyChecker
from retrieval import PatentNode, PatentRetrievalAgent


def parse_args():
    p = argparse.ArgumentParser(description="Patent innovation agent (中文专利)")
    p.add_argument("--direction", type=str, required=True, help="专利方向描述")
    p.add_argument("--end-date", type=str, default=None, help="检索截止日期 YYYYMMDD")
    p.add_argument("--num-ideas", type=int, default=None)
    p.add_argument("--skip-stage1", action="store_true", help="跳过专利检索（读取已有 stage1_patents.json）")
    p.add_argument("--skip-stage2", action="store_true", help="跳过 idea 生成（读取已有 stage2_ideas.json）")
    p.add_argument("--output-name", type=str, default=None, help="输出子目录名")
    return p.parse_args()


def stage1_retrieve(direction: str, end_date: str, output_dir: Path) -> Path:
    out_path = output_dir / "stage1_patents.json"
    print("=" * 60)
    print("Stage 1: 专利检索")
    print("=" * 60)
    agent = PatentRetrievalAgent(user_query=direction, end_date=end_date)
    root = agent.run()
    payload = {
        "user_query": direction,
        "end_date": end_date,
        "tree": root.to_dict(),
        "recalled_pub_nos": [n.pub_no for n in agent.get_recalled_patents()],
        "recalled_patents": [n.to_dict() for n in agent.get_recalled_patents()],
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Stage1] 保存至 {out_path}")
    return out_path


def load_recalled_patents(stage1_path: Path) -> list[PatentNode]:
    data = json.loads(stage1_path.read_text(encoding="utf-8"))
    return [PatentNode(d) for d in data.get("recalled_patents", [])]


def stage2_ideate(
    direction: str, recalled_patents: list[PatentNode], output_dir: Path, num_ideas: int
) -> Path:
    out_path = output_dir / "stage2_ideas.json"
    print("=" * 60)
    print("Stage 2: 创新点生成 + Claim Chart 规避检查")
    print("=" * 60)

    landscape = LandscapeAnalyzer().analyze(direction, recalled_patents)
    print(f"[Stage2] 全景分析完成，识别 {len(landscape.get('tech_routes', []))} 条技术路线，"
          f"{len(landscape.get('unexplored_gaps', []))} 个空白点")

    generator = IdeaGenerator()
    raw_ideas = []
    for i in range(num_ideas):
        print(f"[Stage2] 生成 idea {i+1}/{num_ideas}")
        idea = generator.generate_with_reflection(
            user_query=direction,
            landscape_report=landscape,
            prev_ideas=raw_ideas,
            idx=i + 1,
            num_reflections=config.DEFAULT_HYPERPARAMS["num_idea_reflections"],
        )
        if idea is not None:
            raw_ideas.append(idea)

    checker = NoveltyChecker(idea_generator=generator)
    refined = checker.filter_and_refine(raw_ideas, recalled_patents)

    payload = {
        "landscape_report": landscape,
        "raw_ideas": raw_ideas,
        "refined_ideas": refined,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Stage2] 保存至 {out_path}")
    return out_path


def stage3_draft(
    stage2_path: Path,
    recalled_patents: list[PatentNode],
    output_dir: Path,
):
    print("=" * 60)
    print("Stage 3: 专利初稿撰写")
    print("=" * 60)
    data = json.loads(stage2_path.read_text(encoding="utf-8"))
    refined = data.get("refined_ideas", [])
    if not refined:
        print("[Stage3] 没有可用 idea，退出")
        return

    acceptable = [r for r in refined if r.get("is_acceptable")]
    pool = acceptable if acceptable else refined
    chosen = min(pool, key=lambda r: r.get("max_risk_score", 1.0))
    chosen_idea = chosen["idea"]
    chosen_charts = chosen.get("charts", [])
    print(f"[Stage3] 选中 idea：{chosen_idea.get('Title', '?')} "
          f"(max_risk={chosen.get('max_risk_score', 0):.2f})")

    drafter = PatentDrafter()
    draft = drafter.draft(chosen_idea, charts=chosen_charts, prior_patents=recalled_patents)

    print("[Stage3] 自审...")
    review = SelfReviewer().review(draft, prior_patents=recalled_patents)
    print(f"[Stage3] 自审结论：{review.get('decision', 'unknown')}")

    exporter = Exporter(draft, claim_charts=chosen_charts)
    md_path = exporter.write_markdown(output_dir)
    chart_path = exporter.write_claim_charts_markdown(output_dir)
    try:
        docx_path = exporter.write_docx(output_dir)
    except Exception as e:
        print(f"[Stage3] docx 导出失败（缺少 python-docx 或字体），跳过：{e}")
        docx_path = None

    (output_dir / "stage3_review.json").write_text(
        json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / "stage3_chosen_idea.json").write_text(
        json.dumps(chosen, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[Stage3] markdown -> {md_path}")
    print(f"[Stage3] claim charts -> {chart_path}")
    if docx_path:
        print(f"[Stage3] docx -> {docx_path}")


def main():
    args = parse_args()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_name = args.output_name or f"{timestamp}_{args.direction[:20]}"
    output_dir = config.OUTPUT_DIR / output_name
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"输出目录：{output_dir}")

    end_date = args.end_date or datetime.now().strftime("%Y%m%d")
    num_ideas = args.num_ideas or config.DEFAULT_HYPERPARAMS["num_ideas"]

    stage1_path = output_dir / "stage1_patents.json"
    if not args.skip_stage1:
        stage1_retrieve(args.direction, end_date, output_dir)
    if not stage1_path.exists():
        print("[Main] stage1_patents.json 不存在，无法继续")
        sys.exit(1)
    recalled = load_recalled_patents(stage1_path)
    print(f"[Main] 加载 {len(recalled)} 篇召回专利")

    stage2_path = output_dir / "stage2_ideas.json"
    if not args.skip_stage2:
        stage2_ideate(args.direction, recalled, output_dir, num_ideas)
    if not stage2_path.exists():
        print("[Main] stage2_ideas.json 不存在，无法继续")
        sys.exit(1)

    stage3_draft(stage2_path, recalled, output_dir)
    print("=" * 60)
    print(f"全流程完成。输出目录：{output_dir}")


if __name__ == "__main__":
    main()
