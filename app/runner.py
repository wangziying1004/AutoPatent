import json
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Dict, List, Optional

import config
from app.events import AgentContext, Event, RunCancelled
from drafting import Exporter, PatentDrafter, SelfReviewer
from ideation import IdeaGenerator, LandscapeAnalyzer, NoveltyChecker
from retrieval import (
    PatentNode, PatentRetrievalAgent,
    PaperNode, AcademicRetrievalAgent,
    WebNode, WebDiscussionAgent,
)
from retrieval.crawler import Crawler


STAGE_NAMES = {
    1: "专利检索",
    2: "学术检索",
    3: "网络讨论",
    4: "全景分析",
    5: "创新点生成",
    6: "专利初稿",
}
MAX_STAGE = 6


@dataclass
class RunState:
    run_id: str
    direction: str
    status: str = "idle"
    current_stage: int = 0
    stages_done: List[int] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    output_dir: str = ""
    error: str = ""
    hyperparams: Dict[str, Any] = field(default_factory=dict)
    end_date: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "direction": self.direction,
            "status": self.status,
            "current_stage": self.current_stage,
            "stages_done": self.stages_done,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "output_dir": self.output_dir,
            "error": self.error,
            "elapsed": time.time() - self.started_at,
            "hyperparams": self.hyperparams,
            "end_date": self.end_date,
        }


def _safe_dirname(direction: str) -> str:
    s = direction[:30].replace("/", "_").replace("\\", "_").replace(" ", "_")
    return f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{s}"


class PipelineRunner:
    def __init__(self):
        self._lock = threading.Lock()
        self._active_run: Optional[RunState] = None
        self._cancel_event: Optional[threading.Event] = None
        self._event_queue: Optional[Queue] = None
        self._thread: Optional[threading.Thread] = None
        self._sse_subscribers: List[Queue] = []
        self._sse_lock = threading.Lock()
        self._event_log: List[Event] = []

    def is_running(self) -> bool:
        with self._lock:
            return self._active_run is not None and self._active_run.status == "running"

    def get_state(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._active_run.to_dict() if self._active_run else None

    def get_event_log(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [e.to_dict() for e in self._event_log]

    def start(self, direction: str, end_date: Optional[str] = None,
              hyperparams: Optional[Dict] = None,
              start_from_stage: int = 1, run_id: Optional[str] = None,
              existing_dir: Optional[str] = None) -> RunState:
        with self._lock:
            if self._active_run is not None and self._active_run.status == "running":
                raise RuntimeError("已有任务正在运行，请先中断或等待完成")

            run_id = run_id or uuid.uuid4().hex[:12]
            output_dir = (config.OUTPUT_DIR / (existing_dir or _safe_dirname(direction))).resolve()
            output_dir.mkdir(parents=True, exist_ok=True)

            preserved_stages = []
            if existing_dir:
                preserved_stages = self._detect_completed_stages(output_dir)

            state = RunState(
                run_id=run_id,
                direction=direction,
                status="running",
                current_stage=start_from_stage,
                stages_done=list(preserved_stages),
                output_dir=str(output_dir),
                hyperparams=dict(hyperparams or {}),
                end_date=end_date,
            )
            self._active_run = state
            self._cancel_event = threading.Event()
            self._event_queue = Queue()
            self._event_log = []

        self._thread = threading.Thread(
            target=self._run_pipeline,
            args=(state, end_date, hyperparams or {}, start_from_stage, output_dir),
            daemon=True,
        )
        self._thread.start()
        threading.Thread(target=self._dispatch_events, daemon=True).start()
        return state

    def trigger_stage7(self, user_input: str) -> None:
        with self._lock:
            if self._active_run is None:
                raise RuntimeError("没有活跃的运行")
            self._active_run.status = "running"
            self._active_run.current_stage = 7
            self._cancel_event = threading.Event()
        output_dir = Path(self._active_run.output_dir)
        self._thread = threading.Thread(
            target=self._run_stage7_thread,
            args=(user_input, output_dir),
            daemon=True,
        )
        self._thread.start()
        threading.Thread(target=self._dispatch_events, daemon=True).start()

    def _run_stage7_thread(self, user_input: str, output_dir: Path) -> None:
        ctx = AgentContext(
            run_id=self._active_run.run_id,
            cancel_event=self._cancel_event,
            event_queue=self._event_queue,
        )
        try:
            self._stage7(user_input, output_dir, ctx)
            with self._lock:
                self._active_run.status = "completed"
                if 7 not in self._active_run.stages_done:
                    self._active_run.stages_done.append(7)
            ctx.emit(stage=0, type_="run_finished", status="completed")
        except RunCancelled:
            with self._lock:
                self._active_run.status = "cancelled"
            ctx.emit(stage=0, type_="run_finished", status="cancelled")
        except Exception as e:
            traceback.print_exc()
            with self._lock:
                self._active_run.status = "error"
            ctx.emit(stage=7, type_="stage7_error", message=str(e))
            ctx.emit(stage=0, type_="run_finished", status="error")

    def _stage7(self, user_input: str, output_dir: Path, ctx: AgentContext) -> None:
        import re as _re
        from llm import get_default_client, get_response_from_llm, extract_json_between_markers
        from retrieval.sources.google_patents_cn import GooglePatentsCN
        from retrieval.sources.arxiv_source import ArxivSource

        # ── 1. 解析用户输入 ──────────────────────────────────────────────
        refs = []
        for line in user_input.strip().split("\n"):
            line = line.strip()
            if not line:
                continue
            if _re.match(r"^[A-Z]{2}\d", line):
                refs.append({"type": "patent", "id": line.split()[0]})
            elif _re.match(r"^\d{4}\.\d{4,5}$", line):
                refs.append({"type": "arxiv", "id": line})
            elif line.lower().startswith("http"):
                refs.append({"type": "url", "url": line})
            else:
                refs.append({"type": "text", "content": line})

        ctx.emit(stage=7, type_="stage7_started",
                 user_input=user_input, references_count=len(refs))

        # ── 2. 拉取各参考资料详情 ─────────────────────────────────────
        patent_src = GooglePatentsCN()
        arxiv_src = ArxivSource()
        fetched = []
        for ref in refs:
            ctx.check_cancel()
            detail: Dict = {}
            if ref["type"] == "patent":
                d = patent_src.get_patent(ref["id"])
                detail = {
                    "type": "patent", "id": ref["id"],
                    "title": (d or {}).get("title_cn", "") or ref["id"],
                    "abstract": ((d or {}).get("abstract", "") or "")[:300],
                    "found": d is not None,
                }
            elif ref["type"] == "arxiv":
                d = arxiv_src.get_paper(ref["id"])
                detail = {
                    "type": "arxiv", "id": ref["id"],
                    "title": (d or {}).get("title", "") or ref["id"],
                    "abstract": ((d or {}).get("abstract", "") or "")[:300],
                    "found": d is not None,
                }
            elif ref["type"] == "url":
                detail = {"type": "url", "id": ref["url"],
                          "title": ref["url"], "abstract": "（网页内容）", "found": True}
            else:
                detail = {"type": "text", "id": "用户描述",
                          "title": "用户描述", "abstract": ref["content"], "found": True}
            fetched.append(detail)
            ctx.emit(stage=7, type_="stage7_reference_fetched",
                     ref_type=detail["type"], ref_id=detail["id"],
                     title=detail["title"], abstract=detail["abstract"],
                     found=detail["found"])

        # ── 3. 加载当前已选 idea ──────────────────────────────────────
        chosen_path = output_dir / "stage6_chosen_idea.json"
        if not chosen_path.exists():
            refined = self._load_stage5(output_dir)
            if not refined:
                ctx.emit(stage=7, type_="stage7_error", message="找不到已生成的创新点，请先完成 Stage 5")
                return
            _ext_num = {"low": 0.2, "medium": 0.55, "high": 0.85}
            pool = [r for r in refined if r.get("is_acceptable")] or refined
            chosen = min(pool, key=lambda r: max(
                r.get("patent_max_risk", 1.0),
                _ext_num.get(r.get("ext_overall_risk") or "low", 0.0)
            ))
        else:
            chosen = json.loads(chosen_path.read_text(encoding="utf-8"))

        chosen_idea = chosen.get("idea", chosen)
        core_features = [f for f in chosen_idea.get("KeyFeatures", [])
                         if "【核心区别特征】" in f]

        # ── 4. 格式化参考资料摘要 ─────────────────────────────────────
        refs_lines = []
        for d in fetched:
            tag = {"patent": "专利", "arxiv": "论文", "url": "网页", "text": "描述"}.get(d["type"], "?")
            refs_lines.append(f"[{tag}] {d['id']}: {d['title']}")
            if d["abstract"] and d["abstract"] != "（网页内容）":
                refs_lines.append(f"  摘要：{d['abstract']}")
        refs_summary = "\n".join(refs_lines) if refs_lines else "（无参考资料）"
        core_str = "\n".join(f"- {f}" for f in core_features) if core_features else "（当前 idea 无核心区别特征标注）"

        # ── 5. LLM 重合度检查 ─────────────────────────────────────────
        prompts_data = json.loads((config.PROMPTS_DIR / "ideation_prompts.json").read_text(encoding="utf-8"))
        prompt = prompts_data["stage7_overlap_check"].format(
            idea_json=json.dumps(chosen_idea, ensure_ascii=False, indent=2),
            core_features=core_str,
            references_summary=refs_summary,
        )
        ctx.emit(stage=7, type_="stage7_checking")
        text, _ = get_response_from_llm(
            prompt,
            system_message=prompts_data["stage7_system"],
            client=get_default_client(),
            temperature=0.3,
        )
        result = extract_json_between_markers(text)
        if not isinstance(result, dict):
            result = {"has_overlap": False, "overall_conclusion": "分析失败，请重试",
                      "analysis": [], "no_overlap_reason": text[:300]}

        ctx.emit(stage=7, type_="stage7_overlap_result",
                 has_overlap=result.get("has_overlap", False),
                 analysis=result.get("analysis", []),
                 overall_conclusion=result.get("overall_conclusion", ""),
                 no_overlap_reason=result.get("no_overlap_reason", ""),
                 recommendation=result.get("recommendation", ""))

        # ── 6. 有重合 → 从 Stage 5 重新生成 idea，再重写 Stage 6 ────────
        if result.get("has_overlap"):
            # 构建回避约束字符串，注入到 Stage 5 生成中
            avoid_lines = []
            for d in fetched:
                tag = {"patent": "专利", "arxiv": "论文", "url": "网页", "text": "描述"}.get(d["type"], "?")
                avoid_lines.append(f"[{tag}] {d['id']}: {d['title']}")
                if d["abstract"] and d["abstract"] != "（网页内容）":
                    avoid_lines.append(f"  摘要：{d['abstract']}")
            for item in result.get("analysis", []):
                if item.get("has_overlap"):
                    feats = item.get("specific_features") or []
                    avoid_lines.append(
                        f"  → 与「{item.get('reference_id', '')}」重叠的核心特征：{', '.join(feats)}"
                    )
            if result.get("recommendation"):
                avoid_lines.append(f"回避建议：{result['recommendation']}")
            avoid_refs_str = "\n".join(avoid_lines)

            # 保存 Stage 7 中间结果
            stage7_payload = {
                "user_input": user_input,
                "fetched_references": fetched,
                "overlap_result": result,
                "original_idea": chosen_idea,
            }
            (output_dir / "stage7_result.json").write_text(
                json.dumps(stage7_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # 加载 Stage 5 所需的上下文数据
            landscape = self._load_stage4(output_dir)
            patents = self._load_stage1(output_dir)
            papers = self._load_stage2(output_dir)
            web_refs = self._load_stage3(output_dir)
            hp = self._active_run.hyperparams

            # 重新运行 Stage 5（带回避约束，覆盖 stage5_ideas.json）
            ctx.emit(stage=7, type_="stage7_restage5_started",
                     message="重新生成 idea（已注入回避约束）...")
            self._active_run.current_stage = 5
            self._stage5(ctx, self._active_run, landscape, patents,
                         papers, web_refs, hp, output_dir,
                         avoid_refs=avoid_refs_str)
            ctx.emit(stage=5, type_="stage_completed")

            # 重新运行 Stage 6
            ctx.emit(stage=7, type_="stage7_restage6_started",
                     message="基于新 idea 重新撰写专利报告...")
            self._active_run.current_stage = 6
            self._stage6(ctx, self._active_run, patents, output_dir)
            ctx.emit(stage=6, type_="stage_completed")

            self._active_run.current_stage = 7
            ctx.emit(stage=7, type_="stage7_completed",
                     has_overlap=True, new_draft=True)
        else:
            # 无重合 → 保存说明并告知用户
            stage7_payload = {
                "user_input": user_input,
                "fetched_references": fetched,
                "overlap_result": result,
            }
            (output_dir / "stage7_result.json").write_text(
                json.dumps(stage7_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            ctx.emit(stage=7, type_="stage7_completed",
                     has_overlap=False, new_draft=False)

    def cancel(self) -> bool:
        with self._lock:
            if not self._active_run or self._active_run.status != "running":
                return False
            if self._cancel_event:
                self._cancel_event.set()
            return True

    def resume(self) -> Optional[RunState]:
        with self._lock:
            if not self._active_run or self._active_run.status != "interrupted":
                return None
            output_dir = Path(self._active_run.output_dir)
            stages_done = self._detect_completed_stages(output_dir)
            start_from = max(stages_done) + 1 if stages_done else 1
            if start_from > MAX_STAGE:
                return None
            direction = self._active_run.direction
            existing_dir = output_dir.name
            run_id = self._active_run.run_id
            preserved_hp = dict(self._active_run.hyperparams or {})
            preserved_end_date = self._active_run.end_date
        return self.start(
            direction=direction,
            end_date=preserved_end_date,
            hyperparams=preserved_hp,
            run_id=run_id,
            existing_dir=existing_dir,
            start_from_stage=start_from,
        )

    @staticmethod
    def _detect_completed_stages(output_dir: Path) -> List[int]:
        done = []
        if (output_dir / "stage1_patents.json").exists():
            done.append(1)
        if (output_dir / "stage2_papers.json").exists():
            done.append(2)
        if (output_dir / "stage3_web.json").exists():
            done.append(3)
        if (output_dir / "stage4_landscape.json").exists():
            done.append(4)
        # backward compat: old runs used stage2_ideas.json
        if (output_dir / "stage5_ideas.json").exists() or (output_dir / "stage2_ideas.json").exists():
            done.append(5)
        if (output_dir / "patent_draft.md").exists():
            done.append(6)
        return done

    def subscribe(self) -> Queue:
        q: Queue = Queue()
        with self._sse_lock:
            for ev in self._event_log:
                q.put(ev.to_dict())
            self._sse_subscribers.append(q)
        return q

    def unsubscribe(self, q: Queue) -> None:
        with self._sse_lock:
            if q in self._sse_subscribers:
                self._sse_subscribers.remove(q)

    def _dispatch_events(self):
        while True:
            with self._lock:
                queue = self._event_queue
                state = self._active_run
            if queue is None:
                return
            try:
                event = queue.get(timeout=0.5)
            except Empty:
                if state and state.status in ("completed", "failed", "interrupted"):
                    return
                continue
            with self._lock:
                self._event_log.append(event)
            with self._sse_lock:
                for sub in list(self._sse_subscribers):
                    try:
                        sub.put_nowait(event.to_dict())
                    except Exception:
                        pass

    def _update_state(self):
        with self._lock:
            if self._active_run:
                self._active_run.updated_at = time.time()

    # ---- pipeline orchestrator ----

    def _run_pipeline(self, state: RunState, end_date: Optional[str],
                      hyperparams: Dict, start_from_stage: int, output_dir: Path):
        ctx = AgentContext(
            run_id=state.run_id,
            cancel_event=self._cancel_event,
            event_queue=self._event_queue,
        )
        ctx.emit(stage=0, type_="run_started",
                 run_id=state.run_id, direction=state.direction,
                 start_from_stage=start_from_stage, output_dir=str(output_dir))

        try:
            # ── Stage 1: Patent retrieval ─────────────────────────────────
            if start_from_stage <= 1:
                state.current_stage = 1
                self._update_state()
                patents = self._stage1(ctx, state, end_date, hyperparams, output_dir)
                state.stages_done.append(1)
                ctx.emit(stage=1, type_="stage_completed",
                         recall_count=len(patents))
            else:
                patents = self._load_stage1(output_dir)

            ctx.check_cancel()

            # ── Stage 2: Academic paper retrieval ─────────────────────────
            if start_from_stage <= 2:
                state.current_stage = 2
                self._update_state()
                papers, ext_queries = self._stage2(ctx, state, end_date, hyperparams, output_dir)
                state.stages_done.append(2)
                ctx.emit(stage=2, type_="stage_completed",
                         recall_count=len(papers))
            else:
                papers = self._load_stage2(output_dir)
                ext_queries = self._load_external_queries(output_dir)

            ctx.check_cancel()

            # ── Stage 3: Web discussion retrieval ─────────────────────────
            if start_from_stage <= 3:
                state.current_stage = 3
                self._update_state()
                web_refs = self._stage3(ctx, state, end_date, hyperparams, output_dir, ext_queries)
                state.stages_done.append(3)
                ctx.emit(stage=3, type_="stage_completed",
                         recall_count=len(web_refs))
            else:
                web_refs = self._load_stage3(output_dir)

            ctx.check_cancel()

            # ── Stage 4: Landscape analysis ───────────────────────────────
            if start_from_stage <= 4:
                state.current_stage = 4
                self._update_state()
                landscape = self._stage4(ctx, state, patents, papers, web_refs, output_dir)
                state.stages_done.append(4)
                ctx.emit(stage=4, type_="stage_completed")
            else:
                landscape = self._load_stage4(output_dir)

            ctx.check_cancel()

            # ── Stage 5: Idea generation + novelty check ──────────────────
            if start_from_stage <= 5:
                state.current_stage = 5
                self._update_state()
                self._stage5(ctx, state, landscape, patents, papers, web_refs, hyperparams, output_dir)
                state.stages_done.append(5)
                ctx.emit(stage=5, type_="stage_completed")

            ctx.check_cancel()

            # ── Stage 6: Patent drafting ──────────────────────────────────
            if start_from_stage <= 6:
                state.current_stage = 6
                self._update_state()
                self._stage6(ctx, state, patents, output_dir)
                state.stages_done.append(6)

            with self._lock:
                state.status = "completed"
                state.updated_at = time.time()
            ctx.emit(stage=0, type_="all_done",
                     stages_done=state.stages_done,
                     elapsed=time.time() - state.started_at)

        except RunCancelled:
            with self._lock:
                state.status = "interrupted"
                state.updated_at = time.time()
            ctx.emit(stage=0, type_="cancelled", current_stage=state.current_stage)
        except Exception as e:
            tb = traceback.format_exc()
            print(f"[Pipeline error] {tb}")
            with self._lock:
                state.status = "failed"
                state.error = str(e)
                state.updated_at = time.time()
            ctx.emit(stage=0, type_="error", message=str(e), traceback=tb)

    # ---- stage implementations ----

    def _stage1(self, ctx: AgentContext, state: RunState,
                end_date: Optional[str], hp: Dict, output_dir: Path) -> List[PatentNode]:
        agent = PatentRetrievalAgent(
            user_query=state.direction,
            end_date=end_date,
            hyperparams=hp,
            ctx=ctx,
        )
        root = agent.run()
        recalled = agent.get_recalled_patents()
        payload = {
            "user_query": state.direction,
            "end_date": end_date,
            "tree": root.to_dict(),
            "recalled_pub_nos": [n.pub_no for n in recalled],
            "recalled_patents": [n.to_dict() for n in recalled],
        }
        (output_dir / "stage1_patents.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return recalled

    @staticmethod
    def _load_stage1(output_dir: Path) -> List[PatentNode]:
        path = output_dir / "stage1_patents.json"
        if not path.exists():
            raise FileNotFoundError("找不到 stage1_patents.json，无法跳过 Stage 1")
        data = json.loads(path.read_text(encoding="utf-8"))
        return [PatentNode(d) for d in data.get("recalled_patents", [])]

    def _stage2(self, ctx: AgentContext, state: RunState,
                end_date: Optional[str], hp: Dict, output_dir: Path):
        num_queries = hp.get("external_search_queries", config.DEFAULT_HYPERPARAMS["external_search_queries"])
        queries = Crawler().generate_arxiv_queries(state.direction, num_queries=num_queries)
        agent = AcademicRetrievalAgent(
            user_query=state.direction,
            end_date=end_date,
            hyperparams=hp,
            ctx=ctx,
            queries=queries,
        )
        recalled = agent.run()
        payload = {
            "user_query": state.direction,
            "external_queries": queries,
            "recalled_arxiv_ids": [p.arxiv_id for p in recalled],
            "recalled_papers": [p.to_dict() for p in recalled],
        }
        (output_dir / "stage2_papers.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return recalled, queries

    @staticmethod
    def _load_stage2(output_dir: Path) -> List[PaperNode]:
        path = output_dir / "stage2_papers.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [PaperNode(d) for d in data.get("recalled_papers", [])]

    @staticmethod
    def _load_external_queries(output_dir: Path) -> List[str]:
        path = output_dir / "stage2_papers.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("external_queries", [])

    def _stage3(self, ctx: AgentContext, state: RunState,
                end_date: Optional[str], hp: Dict, output_dir: Path,
                queries: Optional[List[str]] = None) -> List[WebNode]:
        try:
            agent = WebDiscussionAgent(
                user_query=state.direction,
                end_date=end_date,
                hyperparams=hp,
                ctx=ctx,
                queries=queries or [],
            )
            recalled = agent.run()
        except Exception as e:
            print(f"[Stage3] 网络讨论检索失败（不影响后续流程）: {e}")
            recalled = []
        payload = {
            "user_query": state.direction,
            "web_refs": [r.to_dict() for r in recalled],
        }
        (output_dir / "stage3_web.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return recalled

    @staticmethod
    def _load_stage3(output_dir: Path) -> List[WebNode]:
        path = output_dir / "stage3_web.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [WebNode(d) for d in data.get("web_refs", [])]

    def _stage4(self, ctx: AgentContext, state: RunState,
                patents: List[PatentNode], papers: List[PaperNode],
                web_refs: List[WebNode], output_dir: Path) -> Dict:
        landscape = LandscapeAnalyzer(ctx=ctx).analyze(
            state.direction, patents, papers, web_refs
        )
        (output_dir / "stage4_landscape.json").write_text(
            json.dumps({"landscape_report": landscape}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return landscape

    @staticmethod
    def _load_stage4(output_dir: Path) -> Dict:
        path = output_dir / "stage4_landscape.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("landscape_report", {})

    def _stage5(self, ctx: AgentContext, state: RunState,
                landscape: Dict, patents: List[PatentNode],
                papers: list, web_refs: list,
                hp: Dict, output_dir: Path,
                avoid_refs: Optional[str] = None):
        generator = IdeaGenerator(ctx=ctx)
        num_ideas = hp.get("num_ideas") or config.DEFAULT_HYPERPARAMS["num_ideas"]
        num_reflections = hp.get("num_idea_reflections") or config.DEFAULT_HYPERPARAMS["num_idea_reflections"]
        papers_dicts = [p.to_dict() if hasattr(p, "to_dict") else p for p in papers]
        web_refs_dicts = [r.to_dict() if hasattr(r, "to_dict") else r for r in web_refs]
        raw_ideas = []
        for i in range(num_ideas):
            ctx.check_cancel()
            idea = generator.generate_with_reflection(
                user_query=state.direction,
                landscape_report=landscape,
                prev_ideas=raw_ideas,
                idx=i + 1,
                num_reflections=num_reflections,
                papers=papers_dicts,
                web_refs=web_refs_dicts,
                avoid_refs=avoid_refs,
            )
            if idea is not None:
                raw_ideas.append(idea)
        checker = NoveltyChecker(idea_generator=generator, hyperparams=hp, ctx=ctx)
        refined = checker.filter_and_refine(raw_ideas, patents, papers=papers, web_refs=web_refs)
        payload = {
            "landscape_report": landscape,
            "raw_ideas": raw_ideas,
            "refined_ideas": refined,
        }
        (output_dir / "stage5_ideas.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @staticmethod
    def _load_stage5(output_dir: Path) -> List[Dict]:
        for name in ("stage5_ideas.json", "stage2_ideas.json"):
            path = output_dir / name
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("refined_ideas", [])
        return []

    def _stage6(self, ctx: AgentContext, state: RunState,
                patents: List[PatentNode], output_dir: Path):
        refined = self._load_stage5(output_dir)
        if not refined:
            raise ValueError("Stage 5 没有可用 idea，无法生成初稿")
        acceptable = [r for r in refined if r.get("is_acceptable")]
        pool = acceptable if acceptable else refined
        _ext_numeric = {"low": 0.2, "medium": 0.55, "high": 0.85}
        def _combined(r):
            patent = r.get("patent_max_risk", 1.0)
            ext = _ext_numeric.get(r.get("ext_overall_risk") or "low", 0.0)
            return max(patent, ext)
        chosen = min(pool, key=_combined)
        chosen_idea = chosen["idea"]
        chosen_charts = chosen.get("charts", [])
        ctx.emit(stage=6, type_="idea_chosen",
                 title=chosen_idea.get("Title", ""),
                 patent_max_risk=chosen.get("patent_max_risk", 0.0),
                 ext_overall_risk=chosen.get("ext_overall_risk"),
                 patent_acceptable=chosen.get("patent_acceptable", True),
                 ext_acceptable=chosen.get("ext_acceptable", True))

        drafter = PatentDrafter(ctx=ctx)
        draft = drafter.draft(chosen_idea, charts=chosen_charts, prior_patents=patents)

        ctx.check_cancel()
        ctx.emit(stage=6, type_="review_started")
        review = SelfReviewer().review(draft, prior_patents=patents)
        ctx.emit(stage=6, type_="review_done", decision=review.get("decision", ""), review=review)

        exporter = Exporter(draft, claim_charts=chosen_charts)
        md_path = exporter.write_markdown(output_dir)
        chart_path = exporter.write_claim_charts_markdown(output_dir)
        try:
            docx_path = exporter.write_docx(output_dir)
        except Exception as e:
            print(f"[Stage6] docx 导出失败: {e}")
            docx_path = None

        (output_dir / "stage6_review.json").write_text(
            json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "stage6_chosen_idea.json").write_text(
            json.dumps(chosen, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        ctx.emit(
            stage=6,
            type_="exported",
            md_path=str(md_path),
            charts_path=str(chart_path),
            docx_path=str(docx_path) if docx_path else "",
        )


_runner_singleton: Optional[PipelineRunner] = None


def get_runner() -> PipelineRunner:
    global _runner_singleton
    if _runner_singleton is None:
        _runner_singleton = PipelineRunner()
    return _runner_singleton


def list_history() -> List[Dict[str, Any]]:
    items = []
    if not config.OUTPUT_DIR.exists():
        return items
    for d in sorted(config.OUTPUT_DIR.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        stages_done = []
        if (d / "stage1_patents.json").exists():
            stages_done.append(1)
        if (d / "stage2_papers.json").exists():
            stages_done.append(2)
        if (d / "stage3_web.json").exists():
            stages_done.append(3)
        if (d / "stage4_landscape.json").exists():
            stages_done.append(4)
        if (d / "stage5_ideas.json").exists() or (d / "stage2_ideas.json").exists():
            stages_done.append(5)
        if (d / "patent_draft.md").exists():
            stages_done.append(6)
        direction = ""
        try:
            if (d / "stage1_patents.json").exists():
                data = json.loads((d / "stage1_patents.json").read_text(encoding="utf-8"))
                direction = data.get("user_query", "")
        except Exception:
            pass
        items.append({
            "dir_name": d.name,
            "direction": direction,
            "stages_done": stages_done,
            "mtime": d.stat().st_mtime,
        })
    return items
