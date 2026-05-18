import os
from pathlib import Path
from dotenv import load_dotenv

# 项目根目录（patent_agent/），所有路径都基于此解析
ROOT_DIR = Path(__file__).resolve().parent
# 从 .env 文件加载环境变量；shell 中已存在的同名变量优先级更高
load_dotenv(ROOT_DIR / ".env")

# ---- LLM 配置（兼容 OpenAI Chat Completions 协议的所有提供商）----
# 提供商标识，仅用于日志/UI 展示。实际行为由 LLM_BASE_URL + LLM_MODEL 决定。
# 可选值：deepseek / openai / qwen（通义千问）/ azure 等
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "deepseek")

# LLM API 密钥。DeepSeek 的 key 以 sk- 开头
LLM_API_KEY = os.getenv("LLM_API_KEY", "")

# LLM API 的 base URL。切换提供商时只需改这一项 + LLM_MODEL：
# - DeepSeek: https://api.deepseek.com/v1
# - OpenAI:   https://api.openai.com/v1
# - 通义:     https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")

# 调用的具体模型名。默认 deepseek-chat（DeepSeek-V3）
# 备选：deepseek-reasoner / gpt-4o / qwen-max 等
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat")

# ---- 外部检索 API ----
# SerpAPI 密钥，用于通过 google_patents 引擎检索 Google Patents 上的中文专利
# 申请地址：https://serpapi.com/manage-api-key
SERPAPI_KEY = os.getenv("SERPAPI_KEY", "")

# ---- 文件路径 ----
# 三阶段产物落盘目录（每个 run 一个子目录，按时间戳命名）
# 子目录里包含 stage1_patents.json / stage2_ideas.json / patent_draft.md / .docx 等
OUTPUT_DIR = ROOT_DIR / os.getenv("OUTPUT_DIR", "data/outputs")

# SerpAPI 请求结果的本地缓存目录，避免对同一专利重复扣费
# 命中缓存时直接读取本地 JSON，不发起 HTTP 请求
CACHE_DIR = ROOT_DIR / os.getenv("CACHE_DIR", "data/cache")

# Prompt 模板目录，集中管理所有阶段的 system / user prompt
# 内含 retrieval / ideation / claim_chart / drafting 四个 JSON
PROMPTS_DIR = ROOT_DIR / "prompts"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ---- 流程默认超参（可被前端高级参数 / API 请求体覆盖）----
DEFAULT_HYPERPARAMS = {
    # === Stage 1 检索阶段 ===

    # Crawler 生成多少条不同角度的检索式（每条独立调用 SerpAPI）
    # 越大覆盖越广但 API 消耗越多。MVP 建议 2-3，正式跑 5
    "search_queries": 5,

    # 每条检索式从 Google Patents 召回的专利数量上限
    # SerpAPI 限制：单次请求 num 必须在 10-100 之间
    "search_patents_per_query": 10,

    # 引证网络展开层数。0 = 仅检索，不展开 cites/cited_by
    # 1 = 展开 1 层（每篇专利的直接引用），2 = 再展开一层（引用的引用）
    # 每多一层 API 调用量约翻 expand_patents_per_layer 倍，慎重提高
    "expand_layers": 2,

    # 每层展开时，按 selector 分数取前 N 篇专利来展开其引证关系
    # 限制爆炸式增长，避免引证网络无限放大
    "expand_patents_per_layer": 15,

    # 并发线程池大小，用于并行调用 SerpAPI（搜索 + 详情）
    # SerpAPI 免费额度有 QPS 限制，建议不超过 10
    "threads_num": 8,

    # Selector 给专利打分的相关性阈值（0-1）
    # 大于此值视为"高相关召回"，进入 Stage 2 的 landscape 分析
    # 低于此值仍保留在树里但不参与后续生成
    "selector_threshold": 0.5,

    # === Stage 2 创新点生成阶段 ===

    # 总共生成多少个候选 idea（最终从中选 1 个进入 Stage 3 撰写）
    # 多个 idea 互相参考避免重复，但每个都要走反思 + claim chart 检查，耗时线性增长
    "num_ideas": 3,

    # 每个 idea 的反思迭代轮数（含首轮）
    # 反思轮中 LLM 自批 + 改进 idea；遇到 "I am done" 提前结束
    "num_idea_reflections": 3,

    # 对每个 idea 做 claim chart 规避检查时，参与对比的专利数量
    # None = 比对全部检索到的专利（默认）
    # 设置具体数字（如 5）可加速：每张 chart ≈ 3 次 LLM 调用，专利越多耗时越长
    "claim_chart_top_k": None,

    # claim chart 风险阈值上限（0-1）
    # max_risk > max_risk_score → idea 标记为不可接受 (is_acceptable=False)
    # 但仍保留在结果里，由用户决定是否使用
    "max_risk_score": 0.7,

    # claim chart 风险阈值下限（0-1）
    # max_risk <= partial_risk_score → 直接通过，无需 refine
    # max_risk 在 partial 和 max 之间 → 触发 refine 循环改进 idea
    "partial_risk_score": 0.4,

    # === Stage 2：学术论文检索 ===

    # 生成多少条不同角度的 arxiv 检索式
    "paper_search_queries": 3,

    # 每条检索式从 arxiv 召回的论文数量
    "paper_search_per_query": 5,

    # 学术论文引用网络展开层数。0 = 仅搜索论文，不展开参考文献
    "paper_expand_layers": 0,

    # 每层按相关性取前 N 篇论文展开其 ar5iv 章节引用
    "paper_expand_papers_per_layer": 5,

    # === Stage 3：网络讨论检索 ===

    # 生成多少条网络讨论检索式
    "web_search_queries": 2,

    # 每条检索式召回的网页数量
    "web_search_per_query": 5,

    # === Stage 5：外部查重（论文 / Web）===

    # 外部查重时送入 LLM 的论文数量上限；None = 全部检索到的论文
    "overlap_check_papers_top_k": None,

    # 外部查重时送入 LLM 的网页数量上限；None = 全部检索到的网页
    "overlap_check_web_top_k": None,

    # 外部查重可接受的最高风险等级："low" / "medium" / "high"
    # "low"  → 只有 low 通过，medium / high 触发 refine
    # "medium" → low 和 medium 通过，high 触发 refine
    # "high" → 任何结果都通过（相当于关闭该门槛）
    "overlap_check_acceptable_risk": "low",
}
