# AutoPatent

一个面向中文专利的自动化创新 Idea 生成 + 专利初稿撰写 Agent。参考 [PaSa](https://github.com/bytedance/pasa)（论文检索）和 [AI-Scientist](https://github.com/SakanaAI/AI-Scientist)（论文生成）的双阶段架构，针对专利场景做了专项改造：

- 检索阶段使用 Google Patents（SerpAPI）构建带引证关系的专利树
- Idea 阶段引入 **Claim Chart** 做逐元素规避分析（all-elements rule）
- 撰写阶段按中国专利标准结构（说明书 + 权利要求书）完整生成

---

## 整体架构

```
用户输入（专利方向 / 技术领域）
        ↓
┌─────────────────────────────────────┐
│  Stage 1: Patent Retrieval Agent    │  ← 仿 PaSa
│  专利检索 + 引证网络爬取             │
└─────────────────────────────────────┘
        ↓ 结构化专利树（PatentNode[]）
┌─────────────────────────────────────┐
│  Stage 2: Innovation Idea Agent     │  ← 仿 AI-Scientist
│  Landscape 分析 + Idea 生成 + 规避  │
└─────────────────────────────────────┘
        ↓ 候选 Idea JSON（含 Claim Chart 风险评估）
┌─────────────────────────────────────┐
│  Stage 3: Patent Drafting Agent     │  ← 仿 AI-Scientist writeup
│  按专利结构分章节撰写 + 自审         │
└─────────────────────────────────────┘
        ↓
   专利初稿（markdown / docx）
```

---

## Stage 1：Patent Retrieval Agent

**目标**：给定研究方向，构建一个带引证关系的结构化专利树。

### 1.1 双 Agent 设计

| Agent | 职责 |
|---|---|
| **Crawler** | 生成多角度检索式（中英文 + IPC/CPC 分类号 + 关键词组合）；决定哪些专利需要展开引证网络 |
| **Selector** | 对每篇召回专利打 0-1 相关性分数；基于技术领域与方案匹配，而非仅关键词命中 |

### 1.2 检索流程

```
1. Crawler.generate_queries(direction)
   → 生成 search_queries 条检索式

2. 对每条检索式调用 SerpAPI (google_patents engine)
   → 召回 search_patents_per_query 篇专利

3. Selector.score(patent, direction)
   → 对每篇专利打分，> selector_threshold 为高相关

4. 引证网络展开（expand_layers 层）：
   → 对高相关专利取 cited_by + cites
   → 每层取 top expand_patents_per_layer 篇继续展开
   → 用 SerpAPI (google_patents_details engine) 获取详情

5. 去重（同族专利 + 公开号）
   → 输出最终专利树，落盘为 stage1_patents.json
```

### 1.3 PatentNode 数据结构

每个节点包含：`pub_no`（公开号）、`title_cn/en`、`abstract`、`claims`（独立权利要求列表）、`ipc_codes`、`applicants`、`pub_date`、`legal_status`、`depth`（引证层数）、`select_score`。

### 1.4 关键改造点（vs PaSa）

- **法律状态过滤**：失效 / 驳回专利权重降低（技术内容仍可参考）
- **同族去重**：一个发明可能有多国版本，按同族 ID 合并
- **Claims 单独存储**：Stage 2 的 Claim Chart 需要逐条分析 claim 边界
- **SerpAPI 本地缓存**：相同请求直接读取 `data/cache/`，避免重复扣费

---

## Stage 2：Innovation Idea Agent

**目标**：从专利库中发现空白点，生成可专利化的新 Idea，并通过 Claim Chart 做规避验证。

### 2.1 Patent Landscape 分析

```
输入：stage1_patents.json 中的高相关专利
  ↓
LLM 提取每篇专利的「技术问题 + 技术方案 + 关键限定特征」三元组
  ↓
聚类分析：当前技术路线分几类？每类局限是什么？哪些组合还没人做？
  ↓
输出：landscape 报告（结构化 JSON，含机会区间列表）
```

### 2.2 Idea 生成（多轮反思循环）

仿 AI-Scientist `idea_first_prompt + idea_reflection_prompt`，生成 `num_ideas` 个候选 Idea：

**Idea JSON 字段**：
- `Title`：发明名称
- `TechnicalProblem`：要解决的技术问题
- `TechnicalSolution`：技术方案概述
- `KeyFeatures`：区别于现有技术的关键特征列表（Claim Chart 的输入）
- `Embodiments`：具体实施例设想
- `Patentability / Feasibility / Novelty`：自评分 1-10

每个 Idea 进行 `num_idea_reflections` 轮反思：LLM 自我批评 + 改进，出现 "I am done" 则提前结束。

### 2.3 Claim Chart 规避检查

这是专利场景特有的、AI-Scientist 中没有的核心步骤，基于专利侵权分析的 **all-elements rule**：

```
对每个 Idea，取 top claim_chart_top_k 篇相关专利做对比：

  Step A：decompose_claim(prior_patent)
    → 将现有专利的独立权利要求拆解为元素列表（prior_elements）

  Step B：decompose_invention(idea)
    → 将候选 Idea 的 KeyFeatures 拆解为特征列表（invention_features）

  Step C：match_elements(prior_elements, invention_features)
    → 元素级逐条比对，输出每个 prior element 的覆盖判定：
       - literal（字面相同）
       - equivalent（等效替代）
       - narrower（更窄）
       - broader（更宽）
       - absent（不存在，即规避成功）
    → 综合输出 verdict（novel / partial / covered）+ risk_score（0-1）
```

### 2.4 规避循环（Refine）

```
max_risk > partial_risk_score (0.4) ？
  ├── 否 → 直接通过，Idea 标记为 acceptable
  └── 是 → max_risk > max_risk_score (0.7) ?
              ├── 否 → 输出 Claim Chart 供 LLM 参考，refine Idea
              └── 是 → 标记为高风险，触发 refine（最多 2 轮）
                         仍高风险 → 保留 Idea，标注不可接受（用户手动决策）
```

最终输出：`stage2_ideas.json`，含所有 Idea 的反思历史、Claim Chart、风险分数、可接受性标记。

---

## Stage 3：Patent Drafting Agent

**目标**：基于选定的 Idea，按中国专利标准结构生成完整初稿。

### 3.1 专利标准结构

```
1. 发明名称
2. 技术领域
3. 背景技术          ← 引用 Stage 1 的相关专利
4. 发明内容
   4.1 要解决的技术问题
   4.2 技术方案       ← 与权利要求书呼应
   4.3 有益效果
5. 附图说明          ← 示意图文字描述
6. 具体实施方式      ← 至少 3 个实施例
7. 权利要求书        ← 法律核心
   - 1 条独立权利要求（覆盖所有 KeyFeatures，写到最宽）
   - N 条从属权利要求（逐步限缩，提供防御层）
8. 说明书摘要
```

### 3.2 写作流程

```
第一步：生成权利要求书（最关键，先写）
  ① ClaimsGenerator.write_independent_claim(idea)
     → 基于 KeyFeatures 生成最宽独立 claim
  ② ClaimsGenerator.write_dependent_claims(independent_claim)
     → 生成 5-15 条从属 claim，逐步限缩

第二步：分章节生成说明书
  → 依序生成：技术领域 → 背景技术 → 发明内容 → 实施方式 → 摘要
  → 每节 LLM 写初稿 → 自我精修

第三步：SelfReviewer 模拟审查员自审
  → 维度：新颖性、创造性、实用性、说明书充分公开性、claim 清楚性
  → 输出 decision（通过 / 小改 / 大改）+ 修改建议

第四步：导出
  → patent_draft.md（markdown 格式）
  → patent_draft.docx（python-docx 生成）
  → claim_charts.md（所有 Claim Chart 表格，供人工审阅）
```

---

## 中断与恢复

每个 Stage 完成后输出 JSON 落盘，支持从任意阶段断点续跑：

| 输出文件 | 对应 Stage |
|---|---|
| `stage1_patents.json` | Stage 1 完成标志 |
| `stage2_ideas.json` | Stage 2 完成标志 |
| `patent_draft.md` | Stage 3 完成标志 |

Web UI 中点击 **中断** 按钮后，已完成阶段的产物保留，再点击 **恢复** 从下一个未完成 Stage 继续。

CLI 中使用 `--skip-stage1` / `--skip-stage2` 跳过已完成阶段。

---

## 目录结构

```
patent_agent/
├── README.md
├── requirements.txt
├── .env.example                  环境变量模板
├── config.py                     配置 + 超参（含详细中文注释）
├── run_patent_agent.py           CLI 入口（三阶段贯通 + 断点恢复）
│
├── prompts/                      Prompt 集中管理
│   ├── retrieval_prompts.json
│   ├── ideation_prompts.json
│   ├── claim_chart_prompts.json
│   └── drafting_prompts.json
│
├── llm/                          LLM 抽象层
│   ├── client.py                 OpenAI 兼容客户端（DeepSeek/OpenAI/通义）
│   └── utils.py                  JSON 解析、tagged list 解析
│
├── retrieval/                    Stage 1
│   ├── patent_node.py            PatentNode 数据结构
│   ├── crawler.py                检索式生成 + 引证展开决策
│   ├── selector.py               相关性打分
│   ├── patent_agent.py           Stage 1 主控
│   └── sources/
│       ├── base.py               PatentSourceBase 抽象基类
│       ├── google_patents_cn.py  SerpAPI 实现（带本地文件缓存）
│       └── cnipa.py              CNIPA 预留接口
│
├── ideation/                     Stage 2
│   ├── landscape_analyzer.py     全景聚类分析
│   ├── idea_generator.py         反思循环 + Claim Chart 反馈修订
│   ├── claim_chart.py            ClaimChart（三步实现 + JSON/Markdown 双输出）
│   └── novelty_checker.py        多轮规避检查 + 自动 Refine
│
├── drafting/                     Stage 3
│   ├── claims_generator.py       独立/从属权利要求生成
│   ├── patent_drafter.py         分章节生成（先 claim 后说明书）
│   ├── self_reviewer.py          模拟审查员自审
│   └── exporter.py               markdown / docx / Claim Chart 表格导出
│
├── app/                          Web 服务
│   ├── server.py                 FastAPI（10 个 REST 接口 + SSE）
│   ├── runner.py                 PipelineRunner 单例（任务生命周期管理）
│   ├── events.py                 AgentContext + SSE 事件系统
│   └── static/                   前端（Vue 3 CDN，零构建）
│       ├── index.html
│       ├── app.js
│       └── styles.css
│
└── data/
    ├── cache/                    SerpAPI 响应本地缓存
    └── outputs/                  每次 run 的产物目录（按时间戳命名）
```

---

## 部署与快速开始

### 环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.9 及以上 |
| 操作系统 | macOS / Linux / Windows（WSL2 推荐）|
| 内存 | 建议 4GB 以上（LLM 为网络 API 调用，无 GPU 需求）|
| 网络 | 需能访问 LLM API + SerpAPI（SerpAPI 在服务器侧请求 Google，本地不需要代理）|

### 1. 安装依赖

```bash
# 推荐先建虚拟环境
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

### 2. 配置 API Key

```bash
cp .env.example .env
```

编辑 `.env`，填入以下字段：

```dotenv
# LLM（DeepSeek 默认，兼容 OpenAI 协议）
LLM_PROVIDER=deepseek
LLM_API_KEY=sk-xxxxxxxxxxxxxxxx    # 申请：https://platform.deepseek.com/api-keys
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

# SerpAPI（Google Patents 检索）
SERPAPI_KEY=xxxxxxxxxxxxxxxx        # 申请：https://serpapi.com/manage-api-key
```

### 3-A. 启动 Web UI（推荐）

```bash
python -m uvicorn app.server:app --host 127.0.0.1 --port 8000
# 浏览器访问 http://127.0.0.1:8000
```

**Web UI 功能：**
- 输入专利方向 + 调整高级参数（检索数量、Idea 数量等）
- SSE 实时流式展示三阶段进度：专利列表 / Landscape / Idea 反思轮次 / Claim Chart / 章节
- **中断 / 恢复**：可随时暂停，已完成阶段产物保留，恢复后从下一阶段继续
- 历史记录侧边栏：点击任意历史 run 加载查看
- 一键下载 `patent_draft.md` / `patent_draft.docx` / `claim_charts.md`

### 3-B. CLI 模式

```bash
python run_patent_agent.py --direction "基于多模态大模型的工业设备故障诊断"

# 跳过已完成阶段（断点续跑）
python run_patent_agent.py --direction "..." --skip-stage1
python run_patent_agent.py --direction "..." --skip-stage1 --skip-stage2
```

---
### 常见问题

**Stage 2 耗时过长**：`claim_chart_top_k` 是主要耗时来源。快速测试建议设置 `claim_chart_top_k=3`、`num_ideas=1`、`num_idea_reflections=1`，全程约 30 分钟。

**LLM 调用失败**：代码使用 `backoff` 自动重试（最多 3 次指数退避）。检查 `.env` 中 `LLM_API_KEY` 是否有效，以及是否需要配置 `HTTPS_PROXY` 环境变量。

**中断后恢复失败**：检查 `data/outputs/<run_dir>/` 下对应 Stage 的 JSON 是否完整。如文件在写入中途被强制终止导致内容损坏，删除该文件后重新运行。

**端口冲突**：`lsof -i :8000` 查看占用进程，`kill -9 <PID>` 结束后重启。

### 性能参考（DeepSeek-V3，快速测试参数）

| 阶段 | 耗时 | LLM 调用次数 |
|---|---|---|
| Stage 1 检索（1 条检索式，不展开引证）| ~3 分钟 | 3-5 次 |
| Stage 2 Idea 生成（1 个 Idea，1 轮反思，3 篇 Claim Chart）| ~10 分钟 | ~20 次 |
| Stage 3 撰写 | ~15 分钟 | ~15 次 |
| **合计** | **~30 分钟** | **~40 次** |

生产参数（`search_queries=5, expand_layers=2, num_ideas=3, claim_chart_top_k=8`）耗时约 90-150 分钟。

---

## 切换 LLM

修改 `.env` 中三个字段即可，所有提供商均兼容 OpenAI Chat Completions 协议：

```dotenv
# DeepSeek（默认）
LLM_PROVIDER=deepseek
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

# OpenAI
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o

# 通义千问
LLM_PROVIDER=qwen
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen-max
```

---

## 超参说明

所有超参在 `config.py` 的 `DEFAULT_HYPERPARAMS` 中定义，可通过 Web UI 的高级参数面板或 CLI 参数覆盖：

| 参数 | 默认值 | 含义 |
|---|---|---|
| `search_queries` | 5 | Crawler 生成的检索式数量 |
| `search_patents_per_query` | 10 | 每条检索式召回的专利上限（SerpAPI 限制 10-100）|
| `expand_layers` | 2 | 引证网络展开层数（0=不展开，每多一层 API 消耗翻倍）|
| `expand_patents_per_layer` | 15 | 每层取前 N 篇专利展开引证 |
| `threads_num` | 8 | 并发线程数（SerpAPI 免费额度有 QPS 限制，建议≤10）|
| `selector_threshold` | 0.5 | 相关性分数阈值，高于此值进入 Stage 2 |
| `num_ideas` | 3 | 生成候选 Idea 的数量 |
| `num_idea_reflections` | 3 | 每个 Idea 的反思轮数 |
| `claim_chart_top_k` | 3 | 每个 Idea 对比的专利数（主要耗时来源）|
| `max_risk_score` | 0.7 | 风险上限，超过则触发 Refine |
| `partial_risk_score` | 0.4 | 风险下限，低于则直接通过 |

---

