# AutoPatent

一个面向中文专利的自动化创新 idea 生成 + 专利初稿撰写 Agent，参考 PaSa（论文检索）和 AI-Scientist（论文生成）的双阶段架构，针对专利场景做了如下改造：

- 检索阶段使用 Google Patents（SerpAPI）抓取中文专利及其引证网络
- Idea 阶段引入 **Claim Chart** 工具做规避分析（element decomposition + all-elements rule）
- 撰写阶段按中国专利标准结构（说明书 + 权利要求书）生成

## 三阶段流水线

```
用户输入（专利方向 / 技术领域）
    ↓
Stage 1: retrieval/  →  相关专利树（含引证关系）
    ↓
Stage 2: ideation/   →  通过 claim chart 规避现有专利的新 idea
    ↓
Stage 3: drafting/   →  专利初稿（markdown / docx）
```

## 快速开始

```bash
pip install -r requirements.txt
cp .env.example .env
# 编辑 .env 填入 LLM_API_KEY 和 SERPAPI_KEY
```

### 方式 A：Web UI（推荐）

```bash
python -m uvicorn app.server:app --host 127.0.0.1 --port 8000
# 浏览器访问 http://127.0.0.1:8000
```

界面支持：
- 输入专利方向、调整高级参数
- SSE 实时显示三阶段进度（专利列表 / idea / claim chart / 章节）
- ⏸ 中断 / ▶ 恢复（断点从下一个未完成 Stage 继续）
- 历史记录侧边栏，点击可查看历史 run 的产物
- markdown / docx 一键下载

### 方式 B：CLI

```bash
python run_patent_agent.py --direction "基于多模态大模型的家电故障诊断"
```

每个 Stage 输出 JSON 落盘，可跳过已完成阶段：

```bash
python run_patent_agent.py --direction "..." --skip-stage1
python run_patent_agent.py --direction "..." --skip-stage1 --skip-stage2
```

## 切换 LLM

修改 `.env` 中 `LLM_PROVIDER / LLM_BASE_URL / LLM_MODEL` 三个字段即可，因为 DeepSeek、OpenAI、通义都兼容 OpenAI Chat Completions 协议。

## 模块概览

| 模块 | 职责 | 关键文件 |
|---|---|---|
| `llm/` | 统一 LLM 调用 | `client.py` |
| `retrieval/` | Stage 1 专利检索 | `patent_agent.py`, `sources/google_patents_cn.py` |
| `ideation/` | Stage 2 idea 生成 + claim chart | `claim_chart.py`, `idea_generator.py` |
| `drafting/` | Stage 3 初稿撰写 | `patent_drafter.py`, `claims_generator.py` |
