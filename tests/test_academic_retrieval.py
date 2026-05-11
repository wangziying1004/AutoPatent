"""
学术检索模块独立测试脚本
运行方式（在 patent_agent 目录下）：
    python -m tests.test_academic_retrieval
    python -m tests.test_academic_retrieval --full   # 含完整 Agent 流程（耗时较长）
"""

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ─────────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────────

_PASS = "\033[32mPASS\033[0m"
_FAIL = "\033[31mFAIL\033[0m"
_SKIP = "\033[33mSKIP\033[0m"

results: list[tuple[str, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    status = _PASS if condition else _FAIL
    results.append((name, status, detail))
    mark = "✓" if condition else "✗"
    print(f"  {mark} [{status}] {name}" + (f": {detail}" if detail else ""))
    return condition


def skip(name: str, reason: str):
    results.append((name, _SKIP, reason))
    print(f"  - [SKIP] {name}: {reason}")


def section(title: str):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


def cooldown(seconds: int, reason: str = ""):
    msg = f"  ⏳ 等待 {seconds}s 避免 arxiv 限速" + (f"（{reason}）" if reason else "") + "..."
    print(msg)
    time.sleep(seconds)


# ─────────────────────────────────────────────
# 测试 1：arxiv API 直连（通过 ArxivSource._get 含重试）
# ─────────────────────────────────────────────

def test_arxiv_api_direct() -> bool:
    """
    诊断性测试：验证 arxiv API 当前是否可访问。
    若被 rate-limit（429/5xx）则标记为 SKIP，不计入失败，
    因为这取决于 IP 当前窗口状态而非代码问题。
    """
    section("Test 1: arxiv API 直连（诊断）")
    import xml.etree.ElementTree as ET
    from retrieval.sources.arxiv_source import ArxivSource, ARXIV_API

    src = ArxivSource()
    params = {
        "search_query": "all:retrieval augmented generation",
        "max_results": 3,
        "sortBy": "relevance",
        "sortOrder": "descending",
    }
    resp = src._get(ARXIV_API, params)
    if resp is None:
        skip("API 直连", "全部重试均失败（可能是 rate-limit 或网络问题），不影响缓存模式下的其他测试")
        return False

    check("HTTP 状态 200", resp.status_code == 200, f"got {resp.status_code}")
    check("Content-Type 为 atom+xml", "atom+xml" in resp.headers.get("content-type", ""))

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    try:
        root = ET.fromstring(resp.text)
        entries = root.findall("atom:entry", ns)
        check("返回至少 1 条结果", len(entries) >= 1, f"got {len(entries)}")
        if entries:
            title_elem = entries[0].find("atom:title", ns)
            title = (title_elem.text or "").strip() if title_elem is not None else ""
            check("第一条有标题", bool(title), title[:60])
    except Exception as e:
        check("XML 解析无异常", False, str(e))
        return False
    return True


# ─────────────────────────────────────────────
# 测试 2：ArxivSource.search()
# ─────────────────────────────────────────────

def test_arxiv_source_search():
    section("Test 2: ArxivSource.search()")
    from retrieval.sources.arxiv_source import ArxivSource

    src = ArxivSource()
    query = "graph neural network knowledge retrieval"

    ids = src.search(query, num=3)
    check("search() 返回列表", isinstance(ids, list))
    has_results = check("至少返回 1 个 arxiv ID", len(ids) >= 1, f"got {len(ids)}: {ids}")
    if ids:
        check("ID 格式正确 (YYMM.NNNNN)", all(len(i) >= 9 and "." in i for i in ids), str(ids))

    if has_results:
        # 缓存命中验证（第二次调用应立即返回，不再请求网络）
        t0 = time.time()
        ids2 = src.search(query, num=3)
        elapsed = time.time() - t0
        check("缓存命中后 <0.5s 返回", elapsed < 0.5, f"{elapsed:.2f}s")
        check("缓存结果与首次一致", ids == ids2)
    else:
        skip("缓存命中验证", "首次查询无结果，跳过")


# ─────────────────────────────────────────────
# 测试 3：ArxivSource.get_paper()
# ─────────────────────────────────────────────

def test_arxiv_source_get_paper():
    section("Test 3: ArxivSource.get_paper()")
    from retrieval.sources.arxiv_source import ArxivSource

    src = ArxivSource()
    arxiv_id = "2404.07143"  # HippoRAG — 已知 ID，用于稳定测试

    paper = src.get_paper(arxiv_id)
    ok = check("get_paper() 返回 dict", isinstance(paper, dict), "None" if paper is None else "dict")
    if not ok:
        return

    check("arxiv_id 字段正确", paper.get("arxiv_id") == arxiv_id)
    check("title 非空", bool(paper.get("title")), paper.get("title", "")[:60])
    check("abstract 非空", bool(paper.get("abstract")))
    check("pub_date 格式 YYYY-MM-DD", len(paper.get("pub_date", "")) == 10, paper.get("pub_date"))
    check("authors 为列表", isinstance(paper.get("authors"), list))
    check("method_text 字段存在", "method_text" in paper)
    print(f"    method_text 长度: {len(paper.get('method_text', ''))}")

    # 缓存命中
    t0 = time.time()
    paper2 = src.get_paper(arxiv_id)
    elapsed = time.time() - t0
    check("get_paper 缓存命中后 <0.5s", elapsed < 0.5, f"{elapsed:.2f}s")


# ─────────────────────────────────────────────
# 测试 4：429 / 503 重试机制（mock，不实际请求网络）
# ─────────────────────────────────────────────

def test_retry_logic():
    section("Test 4: 重试机制（mock，不发真实请求）")
    from unittest.mock import patch, MagicMock
    from retrieval.sources.arxiv_source import ArxivSource

    src = ArxivSource()

    def make_mock(status: int) -> MagicMock:
        m = MagicMock()
        m.status_code = status
        m.text = """<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>http://arxiv.org/abs/2401.00001v1</id></entry>
        </feed>"""
        m.headers = {"content-type": "application/atom+xml"}
        return m

    mock_429 = make_mock(429)
    mock_503 = make_mock(503)
    mock_200 = make_mock(200)

    # 429 → 成功
    with patch("requests.get", side_effect=[mock_429, mock_200]), patch("time.sleep"):
        resp = src._get("http://test", {})
    check("429 后重试成功", resp is not None and resp.status_code == 200)

    # 503 → 成功
    with patch("requests.get", side_effect=[mock_503, mock_200]), patch("time.sleep"):
        resp = src._get("http://test", {})
    check("503 后重试成功", resp is not None and resp.status_code == 200)

    # 连续 5 次 429 → 耗尽返回 None
    with patch("requests.get", return_value=mock_429), patch("time.sleep"):
        resp = src._get("http://test", {})
    check("5 次重试耗尽后返回 None", resp is None)

    # Timeout → 重试后成功
    import requests as req_mod
    with patch("requests.get", side_effect=[req_mod.Timeout, mock_200]), patch("time.sleep"):
        resp = src._get("http://test", {})
    check("Timeout 后重试成功", resp is not None and resp.status_code == 200)


# ─────────────────────────────────────────────
# 测试 5：Crawler.generate_arxiv_queries()
# ─────────────────────────────────────────────

def test_generate_arxiv_queries():
    section("Test 5: Crawler.generate_arxiv_queries()")
    from retrieval.crawler import Crawler

    crawler = Crawler()
    query = "一种全新的 RAG 检索增强生成方法，区别于图 RAG"
    queries = crawler.generate_arxiv_queries(query, num_queries=3)

    check("返回列表", isinstance(queries, list))
    check("至少生成 1 条查询", len(queries) >= 1, f"got {len(queries)}: {queries}")
    if queries:
        check("查询包含英文字符", all(any(c.isascii() and c.isalpha() for c in q) for q in queries), str(queries))
        check("查询长度合理（3-100 字符）", all(3 <= len(q) <= 100 for q in queries))
    print(f"    生成的查询: {queries}")


# ─────────────────────────────────────────────
# 测试 6：完整 AcademicRetrievalAgent 流程
# ─────────────────────────────────────────────

def test_full_agent():
    section("Test 6: 完整 AcademicRetrievalAgent 流程（耗时约 3-5 分钟）")
    from retrieval.academic_agent import AcademicRetrievalAgent
    from app.events import AgentContext

    ctx = AgentContext.null()
    agent = AcademicRetrievalAgent(
        user_query="novel RAG retrieval augmented generation beyond graph RAG",
        hyperparams={"paper_search_queries": 2, "paper_search_per_query": 3},
        ctx=ctx,
    )

    recalled = agent.run()

    check("run() 返回列表", isinstance(recalled, list))
    print(f"    召回论文数: {len(recalled)}")

    if recalled:
        p = recalled[0]
        check("PaperNode 有 arxiv_id", bool(p.arxiv_id))
        check("PaperNode 有 title", bool(p.title))
        check("PaperNode 有 select_score", hasattr(p, "select_score"))
        check("select_score >= 0.5", p.select_score >= 0.5, f"{p.select_score}")
        print(f"    Top paper: [{p.select_score:.2f}] {p.title[:70]}")
    else:
        skip("PaperNode 字段验证", "无召回结果（可能是 selector 过滤或 API 无结果）")


# ─────────────────────────────────────────────
# 汇总
# ─────────────────────────────────────────────

def print_summary() -> bool:
    print(f"\n{'='*60}")
    print("  测试汇总")
    print(f"{'='*60}")
    passed = sum(1 for _, s, _ in results if "PASS" in s)
    failed = sum(1 for _, s, _ in results if "FAIL" in s)
    skipped = sum(1 for _, s, _ in results if "SKIP" in s)
    for name, status, detail in results:
        suffix = f" ({detail})" if detail and "FAIL" in status else ""
        print(f"  {status}  {name}{suffix}")
    print(f"\n  共 {len(results)} 项：{passed} 通过 / {failed} 失败 / {skipped} 跳过")
    return failed == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="运行完整 Agent 流程（耗时较长）")
    args = parser.parse_args()

    # Test 4 不发真实请求，放最前面，不占用 rate-limit 窗口
    test_retry_logic()
    test_generate_arxiv_queries()

    cooldown(8, "Test 1 前预热")
    api_ok = test_arxiv_api_direct()

    cooldown(8, "Test 2 前冷却")
    test_arxiv_source_search()

    cooldown(8, "Test 3 前冷却")
    test_arxiv_source_get_paper()

    if args.full:
        cooldown(10, "Test 6 前冷却")
        test_full_agent()
    else:
        section("Test 6: 完整 Agent 流程")
        skip("AcademicRetrievalAgent.run()", "未传 --full 参数，跳过（避免耗时）")

    ok = print_summary()
    sys.exit(0 if ok else 1)
