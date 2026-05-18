const { createApp, reactive, ref, computed, onMounted } = Vue;

createApp({
  setup() {
    const direction = ref("基于多级缓存与异构算力的kvcache卸载加速推理");
    const hp = reactive({
      search_queries: 2,
      search_patents_per_query: 10,
      expand_layers: 0,
      external_search_queries: 3,
      external_search_per_query: 5,
      paper_expand_layers: 0,
      paper_expand_papers_per_layer: 5,
      num_ideas: 1,
      num_idea_reflections: 1,
    });

    const runState = reactive({
      run_id: "",
      direction: "",
      status: "idle",
      current_stage: 0,
      stages_done: [],
      elapsed: 0,
      output_dir: "",
    });

    const stage1 = reactive({ queries: [], patents: [], recallCount: 0 });
    const stage2 = reactive({ queries: [], papers: [], recallCount: 0 });
    const stage3 = reactive({ queries: [], refs: [] });
    const stage4 = reactive({ landscape: null });
    const stage5 = reactive({
      ideas: [],
      charts: [],
      overlapChecks: [],
      previousIdeas: [],
      previousCharts: [],
      previousOverlapChecks: [],
    });
    const stage6 = reactive({
      chosenIdea: null,
      independentClaim: "",
      dependentClaims: "",
      sections: [],
      review: null,
      exported: false,
    });

    const stage7 = reactive({
      status: "idle", // idle | running | done
      references: [],
      overlapResult: null,
      refinedIdea: null,
      redraftStarted: false,
      restageMessage: "",
      completedNoOverlap: false,
    });
    const stage7Input = ref("");

    const stageOpen = reactive({
      1: true,
      2: false,
      3: false,
      4: true,
      5: true,
      6: true,
      7: true,
    });
    const history = ref([]);
    const modalChart = ref(null);

    let eventSource = null;
    let elapsedTimer = null;

    const hasRunStarted = computed(() => runState.status !== "idle");
    const isRunning = computed(() => runState.status === "running");
    const isInterrupted = computed(() => runState.status === "interrupted");
    const canStartNew = computed(
      () => runState.status === "completed" || runState.status === "failed",
    );

    const statusLabel = computed(
      () =>
        ({
          idle: "空闲",
          running: "运行中",
          interrupted: "已中断",
          completed: "已完成",
          failed: "失败",
        })[runState.status] || runState.status,
    );
    const statusClass = computed(() => runState.status);

    const stageName = (s) =>
      ({
        1: "专利检索",
        2: "学术检索",
        3: "网络讨论",
        4: "全景分析",
        5: "创新点生成",
        6: "专利初稿",
        7: "主动提问",
      })[s];
    const stageClass = (s) => {
      if (runState.stages_done.includes(s)) return "done";
      if (runState.current_stage === s && isRunning.value) return "active";
      return "pending";
    };

    const formatElapsed = (sec) => {
      sec = Math.round(sec || 0);
      return `${Math.floor(sec / 60)}m ${sec % 60}s`;
    };
    const riskClass = (r) =>
      r >= 0.7 ? "score-hi" : r >= 0.4 ? "score-mid" : "score-lo";
    const riskLabel = (risk) =>
      ({ low: "低风险", medium: "中风险", high: "高风险" })[risk] ||
      risk ||
      "—";
    const riskLabelClass = (risk) =>
      ({ low: "score-lo", medium: "score-mid", high: "score-hi" })[risk] || "";
    const renderMd = (text) => marked.parse(text || "");
    const downloadUrl = (filename) => {
      const dirName = runState.output_dir.split("/").pop();
      return `/api/runs/${dirName}/download/${filename}`;
    };
    const priorElText = (chart, id) => {
      const e = (chart.prior_elements || []).find((x) => x.id === id);
      return e ? `${id}: ${e.text}` : id;
    };
    const invFeatTexts = (chart, ids) => {
      if (!ids || !ids.length) return "（无）";
      return ids
        .map((id) => {
          const f = (chart.invention_features || []).find((x) => x.id === id);
          return f ? f.text : id;
        })
        .join(" / ");
    };
    const latestIdea = (group) => {
      if (group.refines && group.refines.length)
        return group.refines[group.refines.length - 1].idea || {};
      if (group.rounds && group.rounds.length)
        return group.rounds[group.rounds.length - 1].idea || {};
      return {};
    };
    const coreFeatures = (idea) =>
      (idea.KeyFeatures || []).filter((f) => f.includes("【核心区别特征】"));
    const regularFeatures = (idea) =>
      (idea.KeyFeatures || []).filter((f) => !f.includes("【核心区别特征】"));

    const resetUI = () => {
      Object.assign(runState, {
        run_id: "",
        direction: "",
        status: "idle",
        current_stage: 0,
        stages_done: [],
        elapsed: 0,
        output_dir: "",
      });
      Object.assign(stage1, { queries: [], patents: [], recallCount: 0 });
      Object.assign(stage2, { queries: [], papers: [], recallCount: 0 });
      Object.assign(stage3, { queries: [], refs: [] });
      Object.assign(stage4, { landscape: null });
      Object.assign(stage5, { ideas: [], charts: [], overlapChecks: [] });
      Object.assign(stage6, {
        chosenIdea: null,
        independentClaim: "",
        dependentClaims: "",
        sections: [],
        review: null,
        exported: false,
      });
    };

    const startRun = async () => {
      resetUI();
      const body = {
        direction: direction.value,
        ...Object.fromEntries(
          Object.entries(hp).filter(([_, v]) => v !== null && v !== ""),
        ),
      };
      const resp = await fetch("/api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        alert("启动失败: " + (err.detail || resp.statusText));
        return;
      }
      Object.assign(runState, await resp.json());
      connectEvents();
    };

    const cancelRun = async () => {
      if (!confirm("确定要中断当前任务吗？已完成的阶段会保留。")) return;
      const resp = await fetch("/api/runs/current/cancel", { method: "POST" });
      if (!resp.ok)
        alert(
          "中断失败: " +
            ((await resp.json().catch(() => ({}))).detail || resp.statusText),
        );
    };

    const resumeRun = async () => {
      const resp = await fetch("/api/runs/current/resume", { method: "POST" });
      if (!resp.ok) {
        alert(
          "恢复失败: " +
            ((await resp.json().catch(() => ({}))).detail || resp.statusText),
        );
        return;
      }
      Object.assign(runState, await resp.json());
      connectEvents();
    };

    const handleEvent = (event) => {
      const { stage, type, data } = event;

      if (type === "run_started") {
        runState.run_id = data.run_id;
        runState.direction = data.direction;
        runState.output_dir = data.output_dir;

        // ── universal stage completion ──────────────────────────────────
      } else if (type === "stage_completed") {
        if (!runState.stages_done.includes(stage))
          runState.stages_done.push(stage);

        // ── Stage 1: Patents ────────────────────────────────────────────
      } else if (type === "queries_generated") {
        stage1.queries = data.queries;
      } else if (type === "patent_found") {
        if (!stage1.patents.find((p) => p.pub_no === data.pub_no)) {
          stage1.patents.push({
            pub_no: data.pub_no,
            title: data.title,
            abstract: data.abstract,
            applicants: data.applicants,
            pub_date: data.pub_date,
            score: data.score,
            source: data.source,
            depth: data.depth,
          });
          stage1.patents.sort((a, b) => b.score - a.score);
        }
        // patent_found also carries recall_count from stage_completed; handled above

        // ── Stage 2: Academic papers ────────────────────────────────────
      } else if (type === "arxiv_queries_generated") {
        stage2.queries = data.queries;
      } else if (type === "paper_found") {
        if (!stage2.papers.find((p) => p.arxiv_id === data.arxiv_id)) {
          stage2.papers.push({
            arxiv_id: data.arxiv_id,
            title: data.title,
            abstract: data.abstract,
            pub_date: data.pub_date,
            score: data.score,
            source: data.source,
            depth: data.depth,
            parent_id: data.parent_id,
          });
          stage2.papers.sort((a, b) => b.score - a.score);
        }

        // ── Stage 3: Web discussions ────────────────────────────────────
      } else if (type === "web_queries_generated") {
        stage3.queries = data.queries;
      } else if (type === "web_ref_found") {
        stage3.refs.push({
          url: data.url,
          title: data.title,
          snippet: data.snippet,
          domain: data.domain,
          score: data.score,
        });

        // ── Stage 4: Landscape ──────────────────────────────────────────
      } else if (type === "landscape_done") {
        stage4.landscape = data.report;

        // ── Stage 5: Ideas + Novelty ────────────────────────────────────
      } else if (type === "idea_generation_started") {
        if (!stage5.ideas.find((x) => x.idx === data.idx)) {
          stage5.ideas.push({
            idx: data.idx,
            rounds: [],
            refines: [],
            riskHistory: [],
            maxRisk: undefined,
          });
          stage5.ideas.sort((a, b) => a.idx - b.idx);
        }
      } else if (type === "idea_generated") {
        let group = stage5.ideas.find((x) => x.idx === data.idx);
        if (!group) {
          group = {
            idx: data.idx,
            rounds: [],
            refines: [],
            riskHistory: [],
            maxRisk: undefined,
          };
          stage5.ideas.push(group);
          stage5.ideas.sort((a, b) => a.idx - b.idx);
        }
        const existing = group.rounds.find((r) => r.round === data.round);
        if (existing) existing.idea = data.idea;
        else group.rounds.push({ round: data.round, idea: data.idea });
      } else if (type === "claim_chart_built") {
        stage5.charts.push({
          idea_idx: data.idea_idx,
          round: data.round,
          prior_pub_no: data.prior_pub_no,
          prior_title: data.prior_title,
          verdict: data.verdict,
          risk_score: data.risk_score,
          chart: data.chart,
        });
      } else if (type === "idea_refined") {
        const group = stage5.ideas.find((x) => x.idx === data.idea_idx);
        if (group) group.refines.push({ round: data.round, idea: data.idea });
      } else if (type === "risk_evaluated") {
        const group = stage5.ideas.find((x) => x.idx === data.idea_idx);
        if (group) {
          group.riskHistory.push({
            round: data.round,
            max_risk: data.max_risk,
          });
          group.maxRisk = data.max_risk;
        }
      } else if (type === "idea_finalized") {
        const group = stage5.ideas.find((x) => x.idx === data.idea_idx);
        if (group) {
          group.maxRisk = data.patent_max_risk;
          group.patentAcceptable = data.patent_acceptable;
          group.extOverallRisk = data.ext_overall_risk;
          group.extAcceptable = data.ext_acceptable;
          group.isAcceptable = data.is_acceptable;
        }
      } else if (type === "external_overlap_per_idea") {
        const payload = {
          idea_idx: data.idea_idx,
          round: data.round,
          overall_risk: data.overall_risk || "unknown",
          overlapping_sources: data.overlapping_sources || [],
          non_overlapping_features: data.non_overlapping_features || [],
          recommendation: data.recommendation || "",
        };
        const oc = stage5.overlapChecks.find(
          (x) => x.idea_idx === data.idea_idx,
        );
        if (oc) Object.assign(oc, payload);
        else stage5.overlapChecks.push(payload);

        // ── Stage 6: Draft ──────────────────────────────────────────────
      } else if (type === "idea_chosen") {
        stage6.chosenIdea = {
          title: data.title,
          patent_max_risk: data.patent_max_risk ?? 0,
          ext_overall_risk: data.ext_overall_risk || null,
          patent_acceptable: data.patent_acceptable,
          ext_acceptable: data.ext_acceptable,
        };
      } else if (type === "independent_claim_done") {
        stage6.independentClaim = data.text;
      } else if (type === "dependent_claims_done") {
        stage6.dependentClaims = data.text;
      } else if (type === "section_drafted") {
        stage6.sections.push({
          section: data.section,
          label: data.label,
          text: data.text,
        });
      } else if (type === "review_done") {
        stage6.review = data.review;
      } else if (type === "exported") {
        stage6.exported = true;
        if (!runState.stages_done.includes(6)) runState.stages_done.push(6);

        // ── Stage 7: 主动提问 ────────────────────────────────────────────
      } else if (type === "stage7_started") {
        stage7.status = "running";
        stage7.references = [];
        stage7.overlapResult = null;
        stage7.refinedIdea = null;
        stage7.redraftStarted = false;
        stage7.restageMessage = "";
        stage7.completedNoOverlap = false;
        stageOpen[7] = true;
      } else if (type === "stage7_reference_fetched") {
        stage7.references.push({
          type: data.ref_type,
          id: data.ref_id,
          title: data.title,
          abstract: data.abstract,
          found: data.found !== false,
        });
      } else if (type === "stage7_overlap_result") {
        stage7.overlapResult = {
          has_overlap: data.has_overlap,
          analysis: data.analysis || [],
          overall_conclusion: data.overall_conclusion || "",
          no_overlap_reason: data.no_overlap_reason || "",
          recommendation: data.recommendation || "",
        };
      } else if (type === "stage7_restage5_started") {
        stage7.redraftStarted = true;
        stage7.restageMessage = data.message || "重新生成 idea...";
        // 将旧 idea 存入历史，清空当前列表供新一轮填入
        stage5.previousIdeas = stage5.ideas.slice();
        stage5.previousCharts = stage5.charts.slice();
        stage5.previousOverlapChecks = stage5.overlapChecks.slice();
        stage5.ideas = [];
        stage5.charts = [];
        stage5.overlapChecks = [];
        stageOpen[5] = true;
      } else if (type === "stage7_restage6_started") {
        stage7.restageMessage = data.message || "重新撰写专利报告...";
        // 重置 Stage 6 显示
        stage6.sections = [];
        stage6.review = null;
        stage6.exported = false;
        stage6.chosenIdea = null;
        stageOpen[6] = true;
      } else if (type === "stage7_completed") {
        stage7.status = "done";
        stage7.completedNoOverlap = data.has_overlap === false;
        if (!runState.stages_done.includes(7)) runState.stages_done.push(7);

        // ── Global ──────────────────────────────────────────────────────
      } else if (type === "run_finished") {
        runState.status =
          data.status === "completed" ? "completed" : data.status;
        if (data.status === "completed") loadHistoryList();
      } else if (type === "all_done") {
        runState.status = "completed";
        loadHistoryList();
      } else if (type === "cancelled") {
        runState.status = "interrupted";
      } else if (type === "error") {
        runState.status = "failed";
        alert("运行失败: " + data.message);
      } else if (type === "stage7_error") {
        stage7.status = "done";
        runState.status = "completed";
        alert("Stage 7 错误: " + data.message);
      }

      runState.elapsed =
        Date.now() / 1000 - (runState.started_at || Date.now() / 1000);
    };

    const connectEvents = () => {
      if (eventSource) eventSource.close();
      eventSource = new EventSource("/api/runs/current/events");
      eventSource.onmessage = (e) => {
        try {
          handleEvent(JSON.parse(e.data));
        } catch (err) {
          console.error("parse event failed", err, e.data);
        }
      };
      eventSource.addEventListener("end", () => {
        eventSource.close();
        eventSource = null;
        pollState();
      });
      eventSource.onerror = () => {
        eventSource.close();
        eventSource = null;
        setTimeout(pollState, 1000);
      };
      startElapsedTimer();
    };

    const startElapsedTimer = () => {
      if (elapsedTimer) clearInterval(elapsedTimer);
      const startedAt = Date.now() / 1000;
      runState.started_at = startedAt;
      elapsedTimer = setInterval(() => {
        if (runState.status === "running")
          runState.elapsed = Date.now() / 1000 - startedAt;
      }, 1000);
    };

    const pollState = async () => {
      try {
        const data = await (await fetch("/api/runs/current")).json();
        if (data && data.status) {
          runState.status = data.status;
          if (data.stages_done) runState.stages_done = data.stages_done;
        }
      } catch {}
    };

    const loadHistoryList = async () => {
      try {
        const data = await (await fetch("/api/runs/history")).json();
        history.value = data.items || [];
      } catch {}
    };

    const loadHistory = async (h) => {
      if (!confirm(`加载历史记录: ${h.direction || h.dir_name}?`)) return;
      try {
        if (h.stages_done.includes(1)) {
          const d = await (
            await fetch(`/api/runs/${h.dir_name}/stage/1`)
          ).json();
          stage1.patents = (d.recalled_patents || []).map((p) => ({
            pub_no: p.pub_no,
            title: p.title_cn || p.title_en,
            abstract: (p.abstract || "").slice(0, 200),
            applicants: p.applicants,
            pub_date: p.pub_date,
            score: p.select_score,
            source: p.source,
            depth: p.depth,
          }));
          stage1.recallCount = stage1.patents.length;
        }
        if (h.stages_done.includes(2)) {
          const d = await (
            await fetch(`/api/runs/${h.dir_name}/stage/2`)
          ).json();
          stage2.papers = (d.recalled_papers || []).map((p) => ({
            arxiv_id: p.arxiv_id,
            title: p.title,
            abstract: (p.abstract || "").slice(0, 200),
            pub_date: p.pub_date,
            score: p.select_score,
            source: p.source,
            depth: p.depth,
            parent_id: p.parent_id,
          }));
          stage2.recallCount = stage2.papers.length;
        }
        if (h.stages_done.includes(3)) {
          const d = await (
            await fetch(`/api/runs/${h.dir_name}/stage/3`)
          ).json();
          stage3.refs = (d.web_refs || []).map((r) => ({
            url: r.url,
            title: r.title,
            snippet: r.snippet,
            domain: r.domain,
            score: r.select_score,
          }));
        }
        if (h.stages_done.includes(4)) {
          const d = await (
            await fetch(`/api/runs/${h.dir_name}/stage/4`)
          ).json();
          stage4.landscape = d.landscape_report;
        }
        if (h.stages_done.includes(5)) {
          const d = await (
            await fetch(`/api/runs/${h.dir_name}/stage/5`)
          ).json();
          stage4.landscape = stage4.landscape || d.landscape_report;
          stage5.ideas = (d.raw_ideas || []).map((idea, i) => ({
            idx: i + 1,
            rounds: [{ round: 1, idea }],
            refines: [],
            riskHistory: [],
            maxRisk: undefined,
            isAcceptable: undefined,
          }));
          stage5.charts = [];
          stage5.overlapChecks = [];
          (d.refined_ideas || []).forEach((r, ri) => {
            const group = stage5.ideas[ri];
            if (!group) return;
            group.maxRisk = r.patent_max_risk;
            group.patentAcceptable = r.patent_acceptable;
            group.extOverallRisk = r.ext_overall_risk;
            group.extAcceptable = r.ext_acceptable;
            group.isAcceptable = r.is_acceptable;
            const refinedIdea = r.idea;
            const initial = group.rounds[0] && group.rounds[0].idea;
            if (
              initial &&
              JSON.stringify(initial) !== JSON.stringify(refinedIdea)
            )
              group.refines.push({ round: 1, idea: refinedIdea });
            (r.charts || []).forEach((c) => {
              stage5.charts.push({
                idea_idx: ri + 1,
                round: 0,
                prior_pub_no: c.prior_patent_pub_no,
                prior_title: c.prior_patent_title,
                verdict: c.overall_verdict,
                risk_score: c.risk_score,
                chart: c,
              });
            });
            if (r.external_overlap) {
              stage5.overlapChecks.push({
                idea_idx: ri + 1,
                overall_risk:
                  r.ext_overall_risk ||
                  r.external_overlap.overall_risk ||
                  "unknown",
                ext_acceptable: r.ext_acceptable,
                overlapping_sources:
                  r.external_overlap.overlapping_sources || [],
                non_overlapping_features:
                  r.external_overlap.non_overlapping_features || [],
                recommendation: r.external_overlap.recommendation || "",
              });
            }
          });
        }
        if (h.stages_done.includes(6)) {
          const d = await (await fetch(`/api/runs/${h.dir_name}/draft`)).json();
          stage6.sections = [
            { section: "full", label: "完整初稿", text: d.markdown },
          ];
          stage6.exported = true;
        }
        runState.run_id = h.dir_name;
        runState.direction = h.direction;
        runState.status = "completed";
        runState.stages_done = h.stages_done;
        runState.output_dir = `data/outputs/${h.dir_name}`;
      } catch (e) {
        alert("加载失败: " + e.message);
      }
    };

    const viewChart = (chart) => {
      modalChart.value = chart;
    };

    const triggerStage7 = async () => {
      if (!stage7Input.value.trim()) return;
      stage7.status = "running";
      stage7.references = [];
      stage7.overlapResult = null;
      stage7.refinedIdea = null;
      stage7.redraftStarted = false;
      stageOpen[7] = true;
      const resp = await fetch("/api/runs/current/stage7", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_input: stage7Input.value }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        alert("提交失败: " + (err.detail || resp.statusText));
        stage7.status = "idle";
        return;
      }
      connectEvents();
    };

    onMounted(async () => {
      await loadHistoryList();
      const data = await (await fetch("/api/runs/current")).json();
      if (data && data.status && data.status !== "idle") {
        Object.assign(runState, data);
        const log = await (await fetch("/api/runs/current/events/log")).json();
        (log.events || []).forEach(handleEvent);
        if (data.status === "running") connectEvents();
      }
    });

    return {
      direction,
      hp,
      runState,
      stage1,
      stage2,
      stage3,
      stage4,
      stage5,
      stage6,
      stage7,
      stage7Input,
      stageOpen,
      history,
      modalChart,
      hasRunStarted,
      isRunning,
      isInterrupted,
      canStartNew,
      statusLabel,
      statusClass,
      stageName,
      stageClass,
      formatElapsed,
      riskClass,
      riskLabel,
      riskLabelClass,
      renderMd,
      downloadUrl,
      priorElText,
      invFeatTexts,
      latestIdea,
      coreFeatures,
      regularFeatures,
      startRun,
      cancelRun,
      resumeRun,
      resetUI,
      loadHistory,
      viewChart,
      triggerStage7,
    };
  },
}).mount("#app");
