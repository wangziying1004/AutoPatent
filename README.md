# AutoPatent

面向中文专利的自动化创新 Idea 生成 + 专利初稿撰写 Agent。参考 [PaSa](https://github.com/bytedance/pasa)（检索框架）和 [AI-Scientist](https://github.com/SakanaAI/AI-Scientist)（生成框架）的架构，针对专利场景做专项改造，采用 **7 阶段闭环流水线**，信息源扩展至专利 + 学术论文 + 网络讨论三路，创新点生成引入 **TRIZ 方法论**，并通过 Claim Chart 做侵权风险规避。

---

## 整体架构

```
用户输入（技术方向 + 截止日期 + 超参）
        ↓
┌──────────────────────────────────────────┐
│  Stage 1: 专利检索                        │  Google Patents（SerpAPI）
│  多角度检索 + 引证网络展开 + 相关性过滤     │
└──────────────────────────────────────────┘
        ↓ stage1_patents.json
┌──────────────────────────────────────────┐
│  Stage 2: 学术论文检索                    │  arxiv 免费 API
│  生成英文检索式 + 论文摘要 + 方法段提取    │
└──────────────────────────────────────────┘
        ↓ stage2_papers.json（含 external_queries）
┌──────────────────────────────────────────┐
│  Stage 3: 网络讨论检索                    │  SerpAPI Google 搜索
│  复用 Stage 2 检索式，论坛/博客/技术社区   │
└──────────────────────────────────────────┘
        ↓ stage3_web.json
┌──────────────────────────────────────────┐
│  Stage 4: 全景分析                        │  LLM 综合分析
│  三源融合 → 技术路线图 + 空白点 + 机会    │
└──────────────────────────────────────────┘
        ↓ stage4_landscape.json
┌──────────────────────────────────────────┐
│  Stage 5: 创新点生成                      │  TRIZ + Claim Chart + 外部查重
│  TRIZ（含外部文献约束）→ Idea 生成 →        │
│  Loop A: Claim Chart 规避 →               │
│  Loop B: 外部文献查重 → 双轨 Refine         │
└──────────────────────────────────────────┘
        ↓ stage5_ideas.json
┌──────────────────────────────────────────┐
│  Stage 6: 专利初稿撰写                    │  按中国专利标准结构
│  权利要求书 + 说明书 + 自审 + 导出        │
└──────────────────────────────────────────┘
        ↓ patent_draft.md / patent_draft.docx / claim_charts.md
┌──────────────────────────────────────────┐
│  Stage 7: 主动提问（可选）                 │  用户主动触发
│  用户输入已知专利/论文/网页 → 重叠检查 →   │
│  有重叠：重跑 Stage 5（含回避约束）+ Stage 6 │
│  无重叠：输出不重叠说明                    │
└──────────────────────────────────────────┘
        ↓ stage7_result.json（可选）
```

每个 Stage 完成后立即落盘 JSON，支持**随时中断、从任意阶段恢复**。Stage 7 为可选阶段，不影响正常流程。

---

## Stage 1：专利检索

**目标**：给定研究方向，构建带引证关系的结构化专利树。

### 检索流程

```
1. Crawler.generate_search_queries(direction)
   → LLM 生成 search_queries 条中文检索式（temperature=0 确保稳定）
     （关键词组合 / IPC 分类号 / 头部申请人定向）

2. 对每条检索式调用 SerpAPI (engine=google_patents)
   → 召回 max(search_patents_per_query, 10) 篇专利（SerpAPI 最少返回 10 条）
   → 截断到 search_patents_per_query 条后落盘
   → 结果已按 Google 相关度排序，取位置索引映射分数：
     score = selector_threshold + (1 - selector_threshold) × (total - idx) / total
     （第 1 名得满分，末位得 selector_threshold，全部通过阈值）

3. 引证网络展开（expand_layers 层）：
   → 取高相关专利的 cites + cited_by
   → 每层取 top expand_patents_per_layer 篇继续展开
   → 展开专利用 LLM Selector 打分（true/false → 1.0/0.0）
   → 低于 selector_threshold 的专利不进入 recall 列表

4. 去重（同族专利 family_id + 公开号）
   → 落盘 stage1_patents.json
```

> **注**：初始搜索结果（depth=0）直接使用 Google 相关度排序，不再调 LLM 打分，节省约一半 token。引证扩展专利（depth>0）无排序信号，仍走 LLM Selector。SerpAPI 对专利搜索强制返回至少 10 条结果，前端"每词专利召回"最小值为 10。

### PatentNode 数据结构

| 字段 | 说明 |
|---|---|
| `pub_no` | 公开号 |
| `title_cn / title_en` | 中英文标题 |
| `abstract` | 摘要 |
| `independent_claims` | 独立权利要求列表（Claim Chart 输入） |
| `applicants / inventors` | 申请人 / 发明人 |
| `pub_date / app_date` | 公开日 / 申请日 |
| `legal_status` | 法律状态 |
| `depth` | 引证层数（0=直接检索，1=一级引用，…） |
| `select_score` | 相关性分数（0-1） |
| `source` | 来源标签（Search / Expand-cites / Expand-cited_by） |

---

## Stage 2：学术论文检索

**目标**：从 arxiv 获取最新学术进展，补充专利信息源的时效性盲区。同时生成供 Stage 3 复用的外部检索式。

### 检索流程

```
1. Crawler.generate_arxiv_queries(direction)
   → LLM 生成 external_search_queries 条英文检索式（temperature=0 确保稳定）
   → 检索式保存到 stage2_papers.json["external_queries"]，供 Stage 3 直接复用

2. 调用 arxiv 免费 API (export.arxiv.org/api/query)
   → 每条检索式召回 external_search_per_query 篇论文 ID
   → 请求间隔 5s，失败自动重试最多 5 次（指数退避，覆盖 429 / 503 / Timeout）
   → 直接搜索结果（depth=0）使用位置打分，不调 LLM Selector

3. 串行拉取论文详情（max_workers=1，避免并发触发限速）：
   → 元数据：title / abstract / authors / pub_date（arxiv API）
   → 方法段：从 ar5iv.labs.arxiv.org 解析 HTML，提取 Method/Approach 节标题下文本
     每篇最多 3 个方法节，每节最多 800 字

4. 引用网络展开（paper_expand_layers 层）：
   → 每层按相关性取前 paper_expand_papers_per_layer 篇论文作为父节点
   → 解析父论文的 ar5iv HTML 章节列表
   → Crawler.select_sections_to_expand() 选择最多 3 个最值得展开的章节
   → 优先从所选章节中的 citation anchor 解析参考文献 arxiv ID
   → 如果章节引用无法解析，则回退扫描整篇参考文献中的 arxiv 链接
   → 新论文串行拉取详情并重新打分，depth=上一层+1，source=Arxiv-Expand

5. 汇总所有高相关搜索论文 + 展开论文
   → 落盘 stage2_papers.json（recalled_papers + external_queries 字段）
```

> **缓存**：arxiv 搜索结果和论文详情均缓存到 `data/cache/arxiv/`，相同 ID 第二次直接读取，不再请求网络。

### PaperNode 数据结构

| 字段 | 说明 |
|---|---|
| `arxiv_id` | arxiv ID（如 2404.07143） |
| `title / abstract` | 标题 / 摘要 |
| `authors` | 作者列表 |
| `pub_date` | 发表日期 |
| `method_text` | 论文方法段文本（ar5iv 解析，为空时仍保留论文） |
| `select_score` | 相关性分数 |
| `depth` | 引用展开层数（0=直接搜索，1=一级参考文献，…） |
| `source` | 来源标签（Arxiv-Search / Arxiv-Expand） |
| `parent_id` | 展开来源父论文 arxiv ID |
| `expanded_sections` | 父论文中被选中用于展开引用的章节 |

---

## Stage 3：网络讨论检索

**目标**：收集论坛、博客、技术社区对该技术方向的实践观点和痛点。

### 检索流程

```
1. 直接复用 Stage 2 生成并保存的 external_queries（英文检索式）
   → 从 stage2_papers.json["external_queries"] 加载，无需重新调 LLM
   → 保证 Stage 2 与 Stage 3 使用完全相同的检索式，结果可横向对比

2. 调用 SerpAPI (engine=google)
   → 每条检索式召回 external_search_per_query 条网页结果
   → 去重（url 去重）

3. 直接信任搜索引擎相关度排序，所有结果 select_score=1.0
   → 不经 LLM Selector 过滤（搜索引擎已做相关性排序）
   → 落盘 stage3_web.json（web_refs 字段）
```

> **容错**：Stage 3 整体包裹 try/except，失败时保存空列表并继续后续 Stage，不阻断流程。

### WebNode 数据结构

| 字段 | 说明 |
|---|---|
| `url / domain` | 网页 URL / 域名 |
| `title / snippet` | 标题 / 摘要 |
| `pub_date` | 发布日期（有则填写） |
| `select_score` | 相关性分数（固定 1.0） |

---

## Stage 4：全景分析

**目标**：综合三路信息源，产出结构化技术全景报告。

### 分析内容

```
输入：stage1_patents.json + stage2_papers.json + stage3_web.json
        ↓
LLM（landscape_analyze prompt）生成：
  ├── tech_routes：当前技术路线分布
  │     每条路线含代表专利、方法描述、局限性
  ├── unexplored_gaps：尚未被专利覆盖的技术空白点（Stage 5 TRIZ 的起点）
  ├── common_features：现有专利的共性技术特征（Stage 5 TRIZ 和 Idea 生成的"技术禁区"参考）
  ├── academic_insights：学术前沿洞察（来自 arxiv 论文）
  ├── web_insights：业界实践痛点（来自网络讨论）
  └── opportunity_summary：一句话总结最有潜力的创新方向
        ↓
落盘 stage4_landscape.json
```

---

## Stage 5：创新点生成

**目标**：基于全景报告，用 TRIZ 方法论生成真正新颖的专利创新点，并通过 **Claim Chart（专利侵权规避）** 和 **外部文献查重** 两条独立链路做双重新颖性检查。

### 5.1 TRIZ 分析（每个 Idea 独立一次）

```
输入：全景报告 + common_features（现有专利共性特征）
    + external_refs_summary（论文 + 网页摘要，每篇最多 150/100 字）
    + 已生成的 Idea（避免重复）
    + [可选] avoid_refs（Stage 7 主动提问触发时注入的强制回避约束）
        ↓
TRIZ 四步法：
  Step 1 定义问题：从 unexplored_gaps 出发（不从现有路线改进出发）
    → 明确 target_gap / pain_points / goal / constraints

  Step 2 提炼矛盾：判断矛盾类型
    → 技术矛盾（改善参数 X → 恶化参数 Y）
    → 物理矛盾（同一参数既要 A 又要非 A）
    → 物-场问题 / 复杂难题

  Step 3 工具匹配：
    → 技术矛盾：对照 39 个工程参数 → 矛盾矩阵 → 40 个发明原理
    → 物理矛盾：四大分离原理（时间 / 空间 / 条件 / 整体与部分）

  Step 4 创新方向（innovation_directions）：
    → 输出 2-4 个具体创新方向
    → 至少 1 个方向与 common_features（专利共性）AND external_refs（论文/网页）均有本质区别
    → 若有 avoid_refs 约束：所有方向的核心技术手段必须与用户指定参考资料无实质性重叠
        ↓
输出：triz_analysis JSON（含 contradiction_type / applicable_principles / innovation_directions）
```

### 5.2 Idea 生成（多轮反思）

```
输入：全景报告 + TRIZ 分析结果 + common_features + external_refs_summary
    + [可选] avoid_refs（Stage 7 回避约束，硬性限制）
        ↓
首轮（idea_from_triz prompt）：
  → 选取 innovation_directions 中专利价值最高的方向
  → KeyFeatures 中至少 1 个同时满足：
      ① 与 common_features（现有专利共性）有本质区别
      ② 与 external_refs（论文 / 网页）中的已知技术均有本质区别
    该特征标注为【核心区别特征】
  → 若有 avoid_refs 约束：所有【核心区别特征】必须与用户指定参考资料无实质性重叠

num_idea_reflections-1 轮反思（idea_reflection prompt）：
  1. 核查 TRIZPrinciples 是否真实落实到 KeyFeatures（而非只写在字段）
  2. 检查 KeyFeatures 是否存在至少 1 个与所有信息源（专利 + 外部文献）本质不同的核心区别特征
  3. 检查方案完整性、实施例可行性、评分客观性
  → 遇到 "I am done" 提前结束
```

### Idea JSON 完整字段

| 字段 | 说明 |
|---|---|
| `Name` | 短名称（拼音/英文，下划线分隔） |
| `Title` | 发明名称（中文） |
| `TRIZContradiction` | TRIZ 矛盾描述 |
| `TRIZPrinciples` | 应用的发明原理列表（如 `["15-动态化", "1-分割"]`） |
| `TechnicalProblem` | 要解决的技术问题 |
| `TechnicalSolution` | 技术方案概述（200 字内） |
| `KeyFeatures` | 关键技术特征列表；与所有信息源均有本质区别的特征标注为 `【核心区别特征】` |
| `Embodiments` | 具体实施例 |
| `Patentability / Feasibility / Novelty` | 自评分 1-10 |

### 5.3 Claim Chart 新颖性检查

基于专利侵权分析的 **all-elements rule**：

```
对每个 Idea，与所有检索到的专利（claim_chart_top_k=None 默认取全部）做对比：

  Step A：decompose_claim(prior_patent)
    → 将现有专利独立权利要求拆解为元素列表

  Step B：decompose_invention(idea)
    → 将 Idea 的 KeyFeatures 拆解为技术特征列表

  Step C：match_elements()
    → 逐元素对比，每条 prior element 输出覆盖判定：
       literal / equivalent / narrower / broader / absent
    → 综合输出 verdict（novel / partial / covered）+ risk_score（0-1）
```

### 5.4 外部文献查重

```
对每个 Idea，与全部检索到的论文 + 网页（默认全量，可配 top_k 截断）做重合度分析：

  LLM（external_overlap_check prompt）逐一评估每条信息来源：
    → 输出 overlap_level：none / partial / significant
    → 列出 overlap_aspects（重合点）

  汇总输出：
    overall_risk：low / medium / high（整体重合风险等级）
    non_overlapping_features：与外部文献无重合的特征（供前端展示）
    recommendation：综合修改建议
```

### 5.5 双轨独立 Refine 循环

Stage 5 为每个 Idea 串行执行两条独立的 Refine 循环，**均须通过才能进入 Stage 6**：

```
┌─────────────────────────────────────────────────────────┐
│  Loop A：Claim Chart 规避（专利侵权风险）                 │
│                                                         │
│  max_risk ≤ partial_risk_score (0.4)                    │
│    → 直接通过（patent_acceptable = True）                │
│  max_risk > partial_risk_score，且轮次未达上限            │
│    → refine_with_charts：LLM 读取高风险 Claim Chart       │
│      → 修改 KeyFeatures 落入 absent 位置，保留 TRIZ 方向  │
│  达到 max_refine_rounds 后：                             │
│    → max_risk ≤ max_risk_score (0.7) → patent_acceptable = True  │
│    → max_risk > max_risk_score (0.7) → patent_acceptable = False │
└─────────────────────────────────────────────────────────┘
        ↓（无论 A 是否通过，都继续执行 B）
┌─────────────────────────────────────────────────────────┐
│  Loop B：外部文献查重（论文 + 网页重合度）                  │
│                                                         │
│  overall_risk ≤ overlap_check_acceptable_risk ("low")   │
│    → 直接通过（ext_acceptable = True）                   │
│  overall_risk 超过可接受等级，且轮次未达上限               │
│    → refine_with_overlap：LLM 读取重合摘要               │
│      → 修改 KeyFeatures 以与外部文献拉开区别               │
│  达到 max_refine_rounds 后：                             │
│    → 仍超过阈值 → ext_acceptable = False                  │
└─────────────────────────────────────────────────────────┘

is_acceptable = patent_acceptable AND ext_acceptable
```

> **风险等级对比**：`_RISK_ORDER = ["low", "medium", "high"]`，使用索引比较。可在 `config.py` 的 `overlap_check_acceptable_risk` 调整可接受上限（默认 `"low"`）。

输出：`stage5_ideas.json`（含每个 Idea 的 TRIZ 分析、反思历史、Claim Chart、专利风险分数、外部文献风险等级）

---

## Stage 6：专利初稿撰写

**目标**：基于 Stage 5 选定的最优 Idea，按中国专利标准结构生成完整初稿。

### 撰写流程

```
第一步：生成权利要求书（最关键，先写）
  ① 独立权利要求：基于 KeyFeatures 写最宽 claim
  ② 从属权利要求：5-15 条，逐步限缩，提供防御层

第二步：分章节生成说明书
  技术领域 → 背景技术（引用 Stage 1 专利）→ 发明内容 → 具体实施方式 → 摘要

第三步：SelfReviewer 模拟审查员自审
  → 维度：新颖性、创造性、实用性、充分公开性、claim 清楚性
  → 输出 decision（通过 / 小改 / 大改）+ 修改建议

第四步：导出
  → patent_draft.md（markdown 格式，可直接阅读）
  → patent_draft.docx（python-docx 生成，Word 兼容）
  → claim_charts.md（Claim Chart 表格汇总，供人工审阅）
  → stage6_chosen_idea.json（记录选定的 idea，供 Stage 7 读取）
```

### 专利标准结构

```
1. 发明名称
2. 技术领域
3. 背景技术          ← 引用检索到的相关专利
4. 发明内容
   4.1 要解决的技术问题
   4.2 技术方案       ← 与权利要求书呼应
   4.3 有益效果
5. 附图说明          ← 示意图文字描述
6. 具体实施方式      ← 至少 3 个实施例
7. 权利要求书        ← 法律核心
8. 说明书摘要
```

---

## Stage 7：主动提问（可选）

**目标**：用户主动提交已知参考资料，系统检查是否与当前发明的核心特征存在技术重叠，有重叠则从 Stage 5 重新生成 idea 并重写报告。

### 触发条件

Stage 7 **非必须**，在 Stage 5/6 完成后，用户在 Web UI 中填写输入框并点击「提交检查」才触发。可多次触发。

### 工作流程

```
Step 1：解析用户输入（每行一条）
  → 专利号（如 CN202310001234A）→ type=patent
  → arXiv ID（如 2401.12345）    → type=arxiv
  → HTTP URL                      → type=url
  → 其他文字                       → type=text（描述）

Step 2：拉取参考资料详情
  → 专利：GooglePatentsCN.get_patent() 拉取标题 + 摘要
  → arXiv：ArxivSource.get_paper() 拉取标题 + 摘要
  → URL / 文字描述：直接使用原文
  → 每条实时推送 stage7_reference_fetched 事件（含 found 状态）

Step 3：加载当前已选 idea
  → 优先读 stage6_chosen_idea.json（Stage 6 选定方案）
  → 没有则从 Stage 5 的 idea pool 中选风险最低的一个
  → 提取所有标注了【核心区别特征】的 KeyFeatures 作为比对基准

Step 4：LLM 重叠度分析（temperature=0.3）
  → 输入：idea JSON + 核心区别特征列表 + 参考资料摘要
  → 输出 JSON：
    {
      "has_overlap": true/false,
      "analysis": [每条参考资料的逐项分析],
      "overall_conclusion": "总结",
      "no_overlap_reason": "无重叠时的说明",
      "recommendation": "建议"
    }

Step 5a：有重叠 → 从 Stage 5 重新生成（带回避约束）
  1. 将参考资料摘要 + 重叠特征整理为 avoid_refs 约束字符串
  2. 重新加载 landscape / patents / papers / web_refs
  3. 重跑 Stage 5（avoid_refs 同时注入 TRIZ 分析和 idea 生成 prompt）
     → 覆盖写 stage5_ideas.json
  4. 重跑 Stage 6（基于新 idea pool 重写完整报告）
     → 覆盖写 patent_draft.md / patent_draft.docx / claim_charts.md
  前端：旧 Stage 5 ideas 保存在"历史 idea"折叠区，新内容填入当前区域

Step 5b：无重叠 → 保存说明并告知用户
  → 保存 stage7_result.json（含参考资料 + 分析结果）
  → 前端显示绿色"✓ 检查完成，无实质性重叠"
```

### 输出文件

| 文件 | 说明 |
|---|---|
| `stage7_result.json` | 用户输入 + 拉取详情 + 重叠分析结果（+ 原始 idea，有重叠时） |
| `stage5_ideas.json` | 有重叠时覆盖写，为新一轮生成的 idea pool |
| `patent_draft.md` / `.docx` | 有重叠时覆盖写，为新 idea 对应的专利报告 |

---

## 中断与恢复

| 输出文件 | 对应 Stage | 存在即视为完成 |
|---|---|---|
| `stage1_patents.json` | Stage 1：专利检索 | ✓ |
| `stage2_papers.json` | Stage 2：学术检索 | ✓ |
| `stage3_web.json` | Stage 3：网络讨论 | ✓ |
| `stage4_landscape.json` | Stage 4：全景分析 | ✓ |
| `stage5_ideas.json` | Stage 5：创新点生成 | ✓ |
| `patent_draft.md` | Stage 6：初稿撰写 | ✓ |
| `stage7_result.json` | Stage 7：主动提问（可选） | — |

Web UI 中点击**中断**后，已完成 Stage 的 JSON 保留；再点击**恢复**，从第一个缺失 Stage 继续。Stage 7 不参与自动恢复判断，需用户手动再次提交。

---

## 目录结构

```
patent_agent/
├── README.md
├── requirements.txt
├── config.py                       配置 + 超参（含中文注释）
├── run_patent_agent.py             CLI 入口
│
├── prompts/                        Prompt 集中管理（JSON 格式）
│   ├── retrieval_prompts.json      检索相关 prompt
│   ├── ideation_prompts.json       全景分析 / TRIZ / Idea 生成 / Claim Chart / Stage 7
│   ├── claim_chart_prompts.json    Claim Chart 元素分解与对比
│   └── drafting_prompts.json       专利章节撰写
│
├── llm/                            LLM 抽象层
│   ├── client.py                   OpenAI 兼容客户端
│   └── utils.py                    JSON 解析、tagged list 解析
│
├── retrieval/                      Stage 1-3
│   ├── patent_node.py              PatentNode 数据结构
│   ├── paper_node.py               PaperNode 数据结构
│   ├── web_node.py                 WebNode 数据结构
│   ├── patent_agent.py             Stage 1 主控（专利检索 + 引证展开）
│   ├── academic_agent.py           Stage 2 主控（arxiv 检索）
│   ├── web_agent.py                Stage 3 主控（网络讨论检索，复用 Stage 2 检索式）
│   ├── crawler.py                  检索式生成（专利 / arxiv / 网络，temperature=0）
│   ├── selector.py                 LLM 相关性打分（专利 / 论文）
│   └── sources/
│       ├── base.py                 PatentSourceBase 抽象基类
│       ├── google_patents_cn.py    专利检索（SerpAPI，最少 10 条/次）
│       ├── arxiv_source.py         arxiv 检索（免费 API，5s 限速，自动重试）
│       └── web_search.py           网络检索（SerpAPI google engine）
│
├── ideation/                       Stage 4-5
│   ├── landscape_analyzer.py       Stage 4：三源全景分析
│   ├── idea_generator.py           Stage 5：TRIZ 分析 + Idea 生成 + 反思（支持 avoid_refs）
│   ├── claim_chart.py              Claim Chart 构建（all-elements rule）
│   └── novelty_checker.py          新颖性检查 + 规避 Refine 循环
│
├── drafting/                       Stage 6
│   ├── claims_generator.py         权利要求书生成
│   ├── patent_drafter.py           分章节说明书生成
│   ├── self_reviewer.py            模拟审查员自审
│   └── exporter.py                 markdown / docx / Claim Chart 导出
│
├── app/                            Web 服务
│   ├── server.py                   FastAPI（REST 接口 + SSE 流式推送）
│   ├── runner.py                   PipelineRunner 单例（Stage 1-7 生命周期管理）
│   ├── events.py                   AgentContext + SSE 事件系统
│   └── static/                     前端（Vue 3 CDN，零构建）
│       ├── index.html
│       ├── app.js
│       └── styles.css
│
├── tests/
│   └── test_academic_retrieval.py  学术检索模块独立测试脚本
│
└── data/
    ├── cache/                      API 响应本地缓存
    │   ├── google_patents/         SerpAPI 专利缓存
    │   ├── arxiv/                  arxiv 搜索结果 + 论文详情缓存
    │   └── web_search/             SerpAPI 网络搜索缓存
    └── outputs/                    每次 run 的产物（按时间戳命名）
        └── YYYYMMDD_HHMMSS_<方向>/
            ├── stage1_patents.json
            ├── stage2_papers.json      ← 含 external_queries 字段
            ├── stage3_web.json
            ├── stage4_landscape.json
            ├── stage5_ideas.json
            ├── stage6_chosen_idea.json
            ├── patent_draft.md
            ├── patent_draft.docx
            ├── claim_charts.md
            └── stage7_result.json      ← 可选，Stage 7 触发后生成
```

---

## Prompt 使用位置索引

所有 prompt 均集中在 `patent_agent/prompts/` 下，以 JSON key 的形式被代码读取。下面按文件列出每个 prompt 的具体调用位置。

### `prompts/retrieval_prompts.json`

| Prompt key | 使用位置 | 触发阶段 / 说明 |
|---|---|---|
| `generate_query_system` | `retrieval/crawler.py` → `Crawler.generate_search_queries()` | Stage 1：生成 Google Patents 普通关键词检索式时作为 system prompt |
| `generate_query` | `retrieval/crawler.py` → `Crawler.generate_search_queries()` | Stage 1：根据用户方向生成 `search_queries` 条专利检索式 |
| `generate_arxiv_query_system` | `retrieval/crawler.py` → `Crawler.generate_arxiv_queries()` | Stage 2/3：生成英文外部检索式时作为 system prompt |
| `generate_arxiv_query` | `retrieval/crawler.py` → `Crawler.generate_arxiv_queries()` | Stage 2：生成 `external_search_queries` 条检索式，同时供 Stage 3 复用；解析失败时会走 fallback |
| `generate_web_query_system` | `retrieval/crawler.py` → `Crawler.generate_web_queries()` | 保留（备用） |
| `generate_web_query` | `retrieval/crawler.py` → `Crawler.generate_web_queries()` | 保留（备用，Stage 3 当前复用 Stage 2 检索式） |
| `score_relevance_system` | `retrieval/selector.py` → `Selector.score()` | Stage 1 引证扩展专利、Stage 2 引用展开论文相关性判断时作为 system prompt |
| `score_relevance` | `retrieval/selector.py` → `Selector.score()` | Stage 1 depth>0 专利、Stage 2 depth>0 论文打分；初始搜索结果使用位置打分，不调此 prompt |
| `select_section_system` | `retrieval/crawler.py` → `Crawler.select_sections_to_expand()` | Stage 2：论文引用网络展开时，从 ar5iv 章节列表中选择最值得解析 citation 的章节 |
| `select_section` | `retrieval/crawler.py` → `Crawler.select_sections_to_expand()` | Stage 2：配合 `select_section_system` 使用，输出 `[Expand]章节名[/Expand]` |

### `prompts/ideation_prompts.json`

| Prompt key | 使用位置 | 触发阶段 / 说明 |
|---|---|---|
| `landscape_system` | `ideation/landscape_analyzer.py` → `LandscapeAnalyzer.analyze()` | Stage 4：三源全景分析时作为 system prompt |
| `landscape_analyze` | `ideation/landscape_analyzer.py` → `LandscapeAnalyzer.analyze()` | Stage 4：输入专利摘要、论文方法段、网络讨论摘要，输出 `stage4_landscape.json` |
| `triz_system` | `ideation/idea_generator.py` → `IdeaGenerator._triz_analyze()` | Stage 5：每个 idea 生成前做 TRIZ 分析时作为 system prompt |
| `triz_analyze` | `ideation/idea_generator.py` → `IdeaGenerator._triz_analyze()` | Stage 5：基于 `unexplored_gaps`、`common_features`、`external_refs_summary`、已有 idea 输出 TRIZ 分析 JSON；有 `avoid_refs` 时在 prompt 末尾追加强制回避约束块 |
| `idea_system` | `ideation/idea_generator.py` → `IdeaGenerator.generate_with_reflection()` | Stage 5：首轮 idea 生成和后续 reflection 共用的 system prompt |
| `idea_from_triz` | `ideation/idea_generator.py` → `IdeaGenerator.generate_with_reflection()` | Stage 5：基于 TRIZ 分析生成首轮 idea，要求至少一个 KeyFeature 同时与 `common_features` 和外部文献均有本质区别，标注为 `【核心区别特征】`；有 `avoid_refs` 时在 prompt 末尾追加硬性回避约束 |
| `idea_reflection` | `ideation/idea_generator.py` → `IdeaGenerator.generate_with_reflection()` | Stage 5：第 2 轮起反思迭代，检查 TRIZ 落地、核心区别特征（需区别于所有信息源）、可实施性与评分 |
| `refine_with_charts_system` | `ideation/idea_generator.py` → `IdeaGenerator.refine_with_charts()` | Stage 5 Loop A：Claim Chart 风险过高时，规避改写 idea 的 system prompt |
| `refine_with_charts` | `ideation/idea_generator.py` → `IdeaGenerator.refine_with_charts()` | Stage 5 Loop A：把高风险 Claim Chart 摘要传给 LLM，要求修改 KeyFeatures 以规避专利冲突 |
| `external_overlap_check_system` | `ideation/idea_generator.py` → `IdeaGenerator.check_external_overlap()` | Stage 5 Loop B：外部文献重合度检查时的 system prompt |
| `external_overlap_check` | `ideation/idea_generator.py` → `IdeaGenerator.check_external_overlap()` | Stage 5 Loop B：输入全量论文和网页摘要，对每条来源输出 `overlap_level`（none/partial/significant），汇总 `overall_risk`（low/medium/high） |
| `refine_with_overlap_system` | `ideation/idea_generator.py` → `IdeaGenerator.refine_with_overlap()` | Stage 5 Loop B：外部文献重合度过高时，规避改写 idea 的 system prompt |
| `refine_with_overlap` | `ideation/idea_generator.py` → `IdeaGenerator.refine_with_overlap()` | Stage 5 Loop B：把外部文献重合摘要传给 LLM，要求修改 KeyFeatures 以与论文/网页拉开区别 |
| `stage7_system` | `app/runner.py` → `PipelineRunner._stage7()` | Stage 7：主动提问重叠度分析时作为 system prompt |
| `stage7_overlap_check` | `app/runner.py` → `PipelineRunner._stage7()` | Stage 7：输入 idea JSON + 核心区别特征 + 用户参考资料摘要，输出 `has_overlap` / `analysis` / `overall_conclusion` / `no_overlap_reason` / `recommendation` |

### `prompts/claim_chart_prompts.json`

| Prompt key | 使用位置 | 触发阶段 / 说明 |
|---|---|---|
| `decompose_claim_system` | `ideation/claim_chart.py` → `ClaimChartBuilder.decompose_claim()` | Stage 5：拆解现有专利独立权利要求时作为 system prompt |
| `decompose_claim` | `ideation/claim_chart.py` → `ClaimChartBuilder.decompose_claim()` | Stage 5：把现有专利 claim 拆成 `prior_elements` |
| `decompose_invention_system` | `ideation/claim_chart.py` → `ClaimChartBuilder.decompose_invention()` | Stage 5：拆解候选 idea 技术特征时作为 system prompt |
| `decompose_invention` | `ideation/claim_chart.py` → `ClaimChartBuilder.decompose_invention()` | Stage 5：把 idea 的 `TechnicalSolution`、`KeyFeatures`、`Embodiments` 拆成 `invention_features` |
| `match_elements_system` | `ideation/claim_chart.py` → `ClaimChartBuilder.match_elements()` | Stage 5：逐元素比对时作为 system prompt |
| `match_elements` | `ideation/claim_chart.py` → `ClaimChartBuilder.match_elements()` | Stage 5：执行 all-elements rule，比对 prior elements 与 invention features，输出 `risk_score`、`overall_verdict`、区别点和修改建议 |

### `prompts/drafting_prompts.json`

| Prompt key | 使用位置 | 触发阶段 / 说明 |
|---|---|---|
| `independent_claim_system` | `drafting/claims_generator.py` → `ClaimsGenerator.generate_independent_claim()` | Stage 6：生成独立权利要求时作为 system prompt |
| `independent_claim` | `drafting/claims_generator.py` → `ClaimsGenerator.generate_independent_claim()` | Stage 6：根据 chosen idea 和高风险元素生成权利要求 1 |
| `dependent_claims_system` | `drafting/claims_generator.py` → `ClaimsGenerator.generate_dependent_claims()` | Stage 6：生成从属权利要求时作为 system prompt |
| `dependent_claims` | `drafting/claims_generator.py` → `ClaimsGenerator.generate_dependent_claims()` | Stage 6：根据独立权利要求、KeyFeatures、Embodiments 生成从属权利要求 |
| `section_system` | `drafting/patent_drafter.py` → `PatentDrafter._gen_section()` | Stage 6：所有说明书章节生成共用的 system prompt |
| `section_technical_field` | `drafting/patent_drafter.py` → `PatentDrafter.draft()` → `_gen_section()` | Stage 6：生成「技术领域」章节 |
| `section_background` | `drafting/patent_drafter.py` → `PatentDrafter.draft()` → `_gen_section()` | Stage 6：生成「背景技术」章节，输入包括相关专利摘要 |
| `section_invention_content` | `drafting/patent_drafter.py` → `PatentDrafter.draft()` → `_gen_section()` | Stage 6：生成「发明内容」章节，输入包括问题、方案、独立权利要求和 KeyFeatures |
| `section_embodiments` | `drafting/patent_drafter.py` → `PatentDrafter.draft()` → `_gen_section()` | Stage 6：生成「具体实施方式」章节 |
| `section_abstract` | `drafting/patent_drafter.py` → `PatentDrafter.draft()` → `_gen_section()` | Stage 6：生成「说明书摘要」 |
| `self_review_system` | `drafting/self_reviewer.py` → `SelfReviewer.review()` | Stage 6：自审时作为 system prompt |
| `self_review` | `drafting/self_reviewer.py` → `SelfReviewer.review()` | Stage 6：组装完整初稿 + 相关专利摘要，输出审查意见 JSON |

---

## 部署与快速开始

### 环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.9 及以上 |
| 操作系统 | macOS / Linux / Windows（WSL2 推荐）|
| 内存 | 建议 4GB 以上（LLM 为网络 API 调用，无 GPU 需求）|
| 网络 | 需访问 LLM API + SerpAPI + arxiv.org |

### 1. 安装依赖

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. 配置 API Key

```bash
cp .env.example .env
```

编辑 `.env`：

```dotenv
# LLM（DeepSeek 默认，兼容 OpenAI 协议）
LLM_PROVIDER=deepseek
LLM_API_KEY=sk-xxxxxxxxxxxxxxxx
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

# SerpAPI（专利检索 + 网络讨论检索，均通过 SerpAPI 调用）
SERPAPI_KEY=xxxxxxxxxxxxxxxx
```

> arxiv 使用**免费公开 API**，无需 Key。

### 3-A. 启动 Web UI（推荐）

```bash
python -m uvicorn app.server:app --host 127.0.0.1 --port 8000
# 浏览器访问 http://127.0.0.1:8000
```

**Web UI 功能：**
- 输入技术方向 + 调整高级参数（9 项）
- SSE 实时流式展示 7 阶段进度：专利列表 / 论文列表 / 网页列表 / 全景报告 / Idea（含 TRIZ 分析 + Claim Chart + 外部文献查重）/ 初稿章节 / 主动提问
- Idea 卡片高亮展示 **【核心区别特征】**（与所有信息源均有本质区别的关键技术特征）
- Claim Chart 风险分数与外部文献风险等级（low/medium/high）分别独立展示
- 外部文献查重来源按重合度分色显示（无/部分/显著重合）
- **中断 / 恢复**：随时暂停，已完成 Stage 产物保留
- 历史记录侧边栏：点击任意历史 run 加载查看
- 一键下载 `patent_draft.md` / `patent_draft.docx` / `claim_charts.md`
- **Stage 7 主动提问**：输入已知专利号/arXiv ID/URL/描述，自动拉取详情、检测重叠，有重叠时从 Stage 5 重新生成并保留原始 idea 历史

### 3-B. CLI 模式

```bash
python run_patent_agent.py --direction "基于多级缓存与异构算力的kvcache卸载加速推理"
```

### 4. 学术检索模块测试

```bash
# 快速验证（约 1 分钟，不发完整 Agent 请求）
python -m tests.test_academic_retrieval

# 完整端到端测试（约 5 分钟）
python -m tests.test_academic_retrieval --full
```

---

## 超参说明

所有超参在 `config.py` 的 `DEFAULT_HYPERPARAMS` 中定义，可通过 Web UI 高级参数面板覆盖：

### Stage 1：专利检索

| 参数 | 默认值 | 含义 |
|---|---|---|
| `search_queries` | 5 | 生成的中文检索式数量 |
| `search_patents_per_query` | 10 | 每条检索式召回的专利数（最少 10，受 SerpAPI 约束） |
| `expand_layers` | 2 | 引证网络展开层数（0=不展开） |
| `expand_patents_per_layer` | 15 | 每层取前 N 篇专利展开引证 |
| `threads_num` | 8 | 并发线程数（SerpAPI 有 QPS 限制，建议 ≤10） |
| `selector_threshold` | 0.5 | 相关性阈值，同时影响引证扩展专利过滤线和位置打分下界 |

### Stage 2 + Stage 3：外部信息检索（共享参数）

| 参数 | 默认值 | 含义 |
|---|---|---|
| `external_search_queries` | 3 | 生成的英文检索式数量（Stage 2 生成后，Stage 3 直接复用） |
| `external_search_per_query` | 5 | 每条检索式召回的论文/网页数量 |
| `paper_expand_layers` | 0 | 论文引用网络展开层数（0=不展开） |
| `paper_expand_papers_per_layer` | 5 | 每层取前 N 篇高相关论文展开其章节引用 |

### Stage 5：创新点生成

| 参数 | 默认值 | 含义 |
|---|---|---|
| `num_ideas` | 3 | 候选 Idea 数量 |
| `num_idea_reflections` | 3 | 每个 Idea 的反思迭代轮数（含首轮） |
| `claim_chart_top_k` | `None` | 每个 Idea 对比的专利数；`None` 表示与所有检索到的专利全量对比 |
| `max_risk_score` | 0.7 | Claim Chart 风险上限（Loop A）：超过则最终标记 `patent_acceptable=False` |
| `partial_risk_score` | 0.4 | Claim Chart 风险下限（Loop A）：低于则直接通过无需 Refine |
| `overlap_check_acceptable_risk` | `"low"` | 外部文献查重（Loop B）可接受风险等级：`"low"` / `"medium"` / `"high"` |
| `overlap_check_papers_top_k` | `None` | 外部查重时纳入的论文数量上限；`None` 表示全量 |
| `overlap_check_web_top_k` | `None` | 外部查重时纳入的网页数量上限；`None` 表示全量 |

---

## 切换 LLM

修改 `.env` 中三个字段即可（所有提供商均兼容 OpenAI Chat Completions 协议）：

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

## 性能参考（DeepSeek-V3，快速测试参数）

| 阶段 | 耗时估算 | 主要耗时来源 |
|---|---|---|
| Stage 1 专利检索（2 条检索式，不展开引证）| ~3 分钟 | SerpAPI 调用 |
| Stage 2 学术检索（2 条检索式，5 篇/条）| ~5 分钟 | arxiv API 限速（5s/次）|
| Stage 3 网络检索（复用 Stage 2 检索式）| ~1 分钟 | SerpAPI 调用 |
| Stage 4 全景分析 | ~2 分钟 | 1 次长上下文 LLM 调用 |
| Stage 5 Idea 生成（1 个 Idea，3 轮反思，全量 Claim Chart + 外部查重）| ~20 分钟 | TRIZ + Claim Chart + 外部查重 LLM 调用 |
| Stage 6 初稿撰写 | ~10 分钟 | 分章节 LLM 调用 |
| Stage 7 主动提问（有重叠，重跑 Stage 5+6）| ~30 分钟 | 相当于重跑 Stage 5+6 |
| **合计（Stage 1-6）** | **~40 分钟** | |

> **注**：`claim_chart_top_k=None`（默认）会与所有检索到的专利逐一做 Claim Chart，专利数量越多耗时越长。如需加速可在 `config.py` 将其设为具体数值（如 5）。

生产参数（`search_queries=5, expand_layers=2, num_ideas=3, claim_chart_top_k=None`）耗时约 120-200 分钟（视检索到的专利数量而定）。

---

## 常见问题

**Stage 2 arxiv 返回空结果**：arxiv API 有限速（5s 间隔，超出返回 429）。代码会自动重试 5 次（指数退避，最长等待 80s）。若仍失败，检查网络是否能访问 `export.arxiv.org`。

**Stage 2 arxiv 方法段为空**：ar5iv 并非所有论文都有 HTML 版本，方法段为空时论文仍会保留（abstract 作为主要信息来源）。

**Stage 3 网络检索为空**：检查 `SERPAPI_KEY` 是否有效，以及 SerpAPI 余额是否充足。

**Stage 5 Idea 专利风险分高**：`claim_chart_top_k` 默认为 `None`（全量比对）。可调整 `max_risk_score`（默认 0.7）/ `partial_risk_score`（默认 0.4）阈值松紧度。

**Stage 5 外部文献查重风险高**：调整 `overlap_check_acceptable_risk`（默认 `"low"`，可放宽为 `"medium"` 或 `"high"`）。如需限制查重论文/网页数量，可设置 `overlap_check_papers_top_k` / `overlap_check_web_top_k`。

**Stage 7 参考资料显示"未找到"**：专利号须为标准格式（如 `CN202310001234A`），arXiv ID 须为 `YYMM.NNNNN` 格式。网页 URL 和文字描述始终标记为已找到。

**Stage 7 触发后 Stage 5 重新生成但内容相似**：Stage 7 仅在 prompt 末尾注入回避约束，LLM 创意能力存在上限。可尝试增大 `num_ideas` 或调整 TRIZ 随机性（temperature 可在 `config.py` 调整）。

**中断后恢复失败**：检查 `data/outputs/<run_dir>/` 下对应 Stage 的 JSON 是否完整。若写入中途被强制终止导致文件损坏，删除该文件后重新运行。

**端口冲突**：`lsof -i :8000` 查看占用进程，`kill -9 <PID>` 结束后重启。

**LLM 调用失败**：代码使用 `backoff` 自动重试（最多 3 次指数退避）。检查 `.env` 中 `LLM_API_KEY` 是否有效。
