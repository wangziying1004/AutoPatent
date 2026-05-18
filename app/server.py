import asyncio
import json
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

import config
from app.runner import get_runner, list_history


app = FastAPI(title="Patent Innovation Agent")
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class StartRunRequest(BaseModel):
    direction: str
    end_date: Optional[str] = None
    # Stage 1 params
    num_ideas: Optional[int] = None
    num_idea_reflections: Optional[int] = None
    expand_layers: Optional[int] = None
    search_queries: Optional[int] = None
    search_patents_per_query: Optional[int] = None
    # Stage 2 + 3 params (shared)
    external_search_queries: Optional[int] = None
    external_search_per_query: Optional[int] = None
    paper_expand_layers: Optional[int] = None
    paper_expand_papers_per_layer: Optional[int] = None


@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


class Stage7Request(BaseModel):
    user_input: str


@app.post("/api/runs/current/stage7")
def trigger_stage7(req: Stage7Request):
    if not req.user_input.strip():
        raise HTTPException(400, "user_input 不能为空")
    runner = get_runner()
    if runner.is_running():
        raise HTTPException(409, "当前有任务正在运行，请等待完成后再提交")
    state = runner.get_state()
    if state is None:
        raise HTTPException(404, "没有活跃的运行，请先启动流水线")
    runner.trigger_stage7(req.user_input)
    return {"status": "started"}


@app.post("/api/runs")
def start_run(req: StartRunRequest):
    if not req.direction.strip():
        raise HTTPException(400, "direction 不能为空")
    runner = get_runner()
    if runner.is_running():
        raise HTTPException(409, "已有任务正在运行，请先中断或等待完成")
    hyperparams = {k: v for k, v in req.model_dump().items()
                   if k not in ("direction", "end_date") and v is not None}
    state = runner.start(direction=req.direction, end_date=req.end_date, hyperparams=hyperparams)
    return state.to_dict()


@app.get("/api/runs/current")
def get_current():
    runner = get_runner()
    state = runner.get_state()
    if state is None:
        return {"status": "idle"}
    return state


@app.get("/api/runs/current/events")
async def stream_events(request: Request):
    runner = get_runner()
    queue = runner.subscribe()

    async def event_generator():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = queue.get_nowait()
                    yield {"event": "message", "data": json.dumps(event, ensure_ascii=False)}
                except Exception:
                    state = runner.get_state()
                    if state and state.get("status") in ("completed", "failed", "interrupted"):
                        for _ in range(50):
                            try:
                                event = queue.get_nowait()
                                yield {"event": "message", "data": json.dumps(event, ensure_ascii=False)}
                            except Exception:
                                break
                        yield {"event": "end", "data": json.dumps({"status": state["status"]})}
                        await asyncio.sleep(0.1)
                        break
                    await asyncio.sleep(0.3)
        finally:
            runner.unsubscribe(queue)

    return EventSourceResponse(event_generator())


@app.post("/api/runs/current/cancel")
def cancel_run():
    runner = get_runner()
    if not runner.cancel():
        raise HTTPException(400, "当前没有正在运行的任务")
    return {"ok": True}


@app.post("/api/runs/current/resume")
def resume_run():
    runner = get_runner()
    state = runner.resume()
    if state is None:
        raise HTTPException(400, "没有可恢复的中断任务，或所有阶段已完成")
    return state.to_dict()


@app.get("/api/runs/current/events/log")
def get_event_log():
    runner = get_runner()
    return {"events": runner.get_event_log()}


@app.get("/api/runs/history")
def history():
    return {"items": list_history()}


@app.get("/api/runs/{dir_name}/stage/{stage}")
def get_stage_data(dir_name: str, stage: int):
    base = (config.OUTPUT_DIR / dir_name).resolve()
    if not str(base).startswith(str(config.OUTPUT_DIR.resolve())):
        raise HTTPException(400, "非法路径")
    file_map = {
        1: "stage1_patents.json",
        2: "stage2_papers.json",
        3: "stage3_web.json",
        4: "stage4_landscape.json",
        5: "stage5_ideas.json",
    }
    if stage not in file_map:
        raise HTTPException(400, "stage 必须是 1-5（stage 6 使用 /draft 端点）")
    path = base / file_map[stage]
    # backward compat: old stage 5 data was saved as stage2_ideas.json
    if stage == 5 and not path.exists():
        path = base / "stage2_ideas.json"
    if not path.exists():
        raise HTTPException(404, f"stage{stage} 数据不存在")
    return JSONResponse(json.loads(path.read_text(encoding="utf-8")))


@app.get("/api/runs/{dir_name}/draft")
def get_draft(dir_name: str):
    path = (config.OUTPUT_DIR / dir_name / "patent_draft.md").resolve()
    if not str(path).startswith(str(config.OUTPUT_DIR.resolve())):
        raise HTTPException(400, "非法路径")
    if not path.exists():
        raise HTTPException(404, "草稿不存在")
    return {"markdown": path.read_text(encoding="utf-8")}


@app.get("/api/runs/{dir_name}/charts")
def get_charts(dir_name: str):
    path = (config.OUTPUT_DIR / dir_name / "claim_charts.md").resolve()
    if not str(path).startswith(str(config.OUTPUT_DIR.resolve())):
        raise HTTPException(400, "非法路径")
    if not path.exists():
        raise HTTPException(404, "claim chart 不存在")
    return {"markdown": path.read_text(encoding="utf-8")}


@app.get("/api/runs/{dir_name}/download/{filename}")
def download(dir_name: str, filename: str):
    if filename not in {"patent_draft.md", "patent_draft.docx", "claim_charts.md"}:
        raise HTTPException(400, "不允许下载该文件")
    path = (config.OUTPUT_DIR / dir_name / filename).resolve()
    if not str(path).startswith(str(config.OUTPUT_DIR.resolve())):
        raise HTTPException(400, "非法路径")
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path), filename=filename)
