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
from retrieval import PatentNode, PatentRetrievalAgent


STAGE_NAMES = {1: "专利检索", 2: "创新点生成", 3: "专利初稿"}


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
            if start_from > 3:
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
        if (output_dir / "stage2_ideas.json").exists():
            done.append(2)
        if (output_dir / "patent_draft.md").exists():
            done.append(3)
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

        recalled: List[PatentNode] = []
        try:
            if start_from_stage <= 1:
                state.current_stage = 1
                self._update_state()
                recalled = self._stage1(ctx, state, end_date, hyperparams, output_dir)
                state.stages_done.append(1)
            else:
                recalled = self._load_recalled(output_dir)

            ctx.check_cancel()
            if start_from_stage <= 2:
                state.current_stage = 2
                self._update_state()
                self._stage2(ctx, state, recalled, hyperparams, output_dir)
                state.stages_done.append(2)

            ctx.check_cancel()
            if start_from_stage <= 3:
                state.current_stage = 3
                self._update_state()
                self._stage3(ctx, state, recalled, output_dir)
                state.stages_done.append(3)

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

    def _update_state(self):
        with self._lock:
            if self._active_run:
                self._active_run.updated_at = time.time()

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

    def _load_recalled(self, output_dir: Path) -> List[PatentNode]:
        path = output_dir / "stage1_patents.json"
        if not path.exists():
            raise FileNotFoundError(f"找不到 stage1_patents.json，无法跳过 Stage 1")
        data = json.loads(path.read_text(encoding="utf-8"))
        return [PatentNode(d) for d in data.get("recalled_patents", [])]

    def _stage2(self, ctx: AgentContext, state: RunState,
                recalled: List[PatentNode], hp: Dict, output_dir: Path):
        landscape = LandscapeAnalyzer(ctx=ctx).analyze(state.direction, recalled)
        generator = IdeaGenerator(ctx=ctx)
        num_ideas = hp.get("num_ideas") or config.DEFAULT_HYPERPARAMS["num_ideas"]
        num_reflections = hp.get("num_idea_reflections") or config.DEFAULT_HYPERPARAMS["num_idea_reflections"]
        raw_ideas = []
        for i in range(num_ideas):
            ctx.check_cancel()
            idea = generator.generate_with_reflection(
                user_query=state.direction,
                landscape_report=landscape,
                prev_ideas=raw_ideas,
                idx=i + 1,
                num_reflections=num_reflections,
            )
            if idea is not None:
                raw_ideas.append(idea)
        checker = NoveltyChecker(idea_generator=generator, hyperparams=hp, ctx=ctx)
        refined = checker.filter_and_refine(raw_ideas, recalled)
        payload = {
            "landscape_report": landscape,
            "raw_ideas": raw_ideas,
            "refined_ideas": refined,
        }
        (output_dir / "stage2_ideas.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _stage3(self, ctx: AgentContext, state: RunState,
                recalled: List[PatentNode], output_dir: Path):
        stage2_path = output_dir / "stage2_ideas.json"
        if not stage2_path.exists():
            raise FileNotFoundError("缺少 stage2_ideas.json，无法生成初稿")
        data = json.loads(stage2_path.read_text(encoding="utf-8"))
        refined = data.get("refined_ideas", [])
        if not refined:
            raise ValueError("Stage 2 没有可用 idea")
        acceptable = [r for r in refined if r.get("is_acceptable")]
        pool = acceptable if acceptable else refined
        chosen = min(pool, key=lambda r: r.get("max_risk_score", 1.0))
        chosen_idea = chosen["idea"]
        chosen_charts = chosen.get("charts", [])
        ctx.emit(stage=3, type_="idea_chosen",
                 title=chosen_idea.get("Title", ""),
                 max_risk=chosen.get("max_risk_score", 0.0))

        drafter = PatentDrafter(ctx=ctx)
        draft = drafter.draft(chosen_idea, charts=chosen_charts, prior_patents=recalled)

        ctx.check_cancel()
        ctx.emit(stage=3, type_="review_started")
        review = SelfReviewer().review(draft, prior_patents=recalled)
        ctx.emit(stage=3, type_="review_done", decision=review.get("decision", ""), review=review)

        exporter = Exporter(draft, claim_charts=chosen_charts)
        md_path = exporter.write_markdown(output_dir)
        chart_path = exporter.write_claim_charts_markdown(output_dir)
        try:
            docx_path = exporter.write_docx(output_dir)
        except Exception as e:
            print(f"[Stage3] docx 导出失败: {e}")
            docx_path = None

        (output_dir / "stage3_review.json").write_text(
            json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "stage3_chosen_idea.json").write_text(
            json.dumps(chosen, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        ctx.emit(
            stage=3,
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
        if (d / "stage2_ideas.json").exists():
            stages_done.append(2)
        if (d / "patent_draft.md").exists():
            stages_done.append(3)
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
