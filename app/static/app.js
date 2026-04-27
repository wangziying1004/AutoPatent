const { createApp, reactive, ref, computed, onMounted, watch } = Vue;

createApp({
  setup() {
    const direction = ref("基于多模态大模型的工业设备故障诊断");
    const hp = reactive({
      search_queries: 2,
      search_patents_per_query: 10,
      expand_layers: 0,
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
    const stage2 = reactive({ landscape: null, ideas: [], charts: [] });
    const stage3 = reactive({
      chosenIdea: null,
      independentClaim: "",
      dependentClaims: "",
      sections: [],
      review: null,
      exported: false,
    });
    const stageOpen = reactive({ 1: true, 2: true, 3: true });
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

    const statusLabel = computed(() => {
      const map = {
        idle: "空闲",
        running: "运行中",
        interrupted: "已中断",
        completed: "已完成",
        failed: "失败",
      };
      return map[runState.status] || runState.status;
    });
    const statusClass = computed(() => runState.status);

    const stageName = (s) =>
      ({ 1: "专利检索", 2: "创新点生成", 3: "专利初稿" })[s];
    const stageClass = (s) => {
      if (runState.stages_done.includes(s)) return "done";
      if (runState.current_stage === s && isRunning.value) return "active";
      return "pending";
    };

    const formatElapsed = (sec) => {
      sec = Math.round(sec || 0);
      const m = Math.floor(sec / 60),
        s = sec % 60;
      return `${m}m ${s}s`;
    };

    const riskClass = (r) => {
      if (r >= 0.7) return "score-hi";
      if (r >= 0.4) return "score-mid";
      return "score-lo";
    };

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
      if (group.refines && group.refines.length) {
        return group.refines[group.refines.length - 1].idea || {};
      }
      if (group.rounds && group.rounds.length) {
        return group.rounds[group.rounds.length - 1].idea || {};
      }
      return {};
    };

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
      Object.assign(stage2, { landscape: null, ideas: [], charts: [] });
      Object.assign(stage3, {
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
      const state = await resp.json();
      Object.assign(runState, state);
      connectEvents();
    };

    const cancelRun = async () => {
      if (!confirm("确定要中断当前任务吗？已完成的阶段会保留。")) return;
      const resp = await fetch("/api/runs/current/cancel", { method: "POST" });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        alert("中断失败: " + (err.detail || resp.statusText));
      }
    };

    const resumeRun = async () => {
      const resp = await fetch("/api/runs/current/resume", { method: "POST" });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        alert("恢复失败: " + (err.detail || resp.statusText));
        return;
      }
      const state = await resp.json();
      Object.assign(runState, state);
      connectEvents();
    };

    const handleEvent = (event) => {
      const { stage, type, data } = event;
      if (type === "run_started") {
        runState.run_id = data.run_id;
        runState.direction = data.direction;
        runState.output_dir = data.output_dir;
      } else if (type === "queries_generated") {
        stage1.queries = data.queries;
      } else if (type === "patent_found") {
        const exists = stage1.patents.find((p) => p.pub_no === data.pub_no);
        if (!exists) {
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
      } else if (type === "stage_completed" && stage === 1) {
        stage1.recallCount = data.recall_count;
        if (!runState.stages_done.includes(1)) runState.stages_done.push(1);
      } else if (type === "landscape_done") {
        stage2.landscape = data.report;
      } else if (type === "idea_generation_started") {
        let group = stage2.ideas.find((x) => x.idx === data.idx);
        if (!group) {
          group = {
            idx: data.idx,
            rounds: [],
            refines: [],
            riskHistory: [],
            maxRisk: undefined,
          };
          stage2.ideas.push(group);
          stage2.ideas.sort((a, b) => a.idx - b.idx);
        }
      } else if (type === "idea_generated") {
        let group = stage2.ideas.find((x) => x.idx === data.idx);
        if (!group) {
          group = {
            idx: data.idx,
            rounds: [],
            refines: [],
            riskHistory: [],
            maxRisk: undefined,
          };
          stage2.ideas.push(group);
          stage2.ideas.sort((a, b) => a.idx - b.idx);
        }
        const existing = group.rounds.find((r) => r.round === data.round);
        if (existing) existing.idea = data.idea;
        else group.rounds.push({ round: data.round, idea: data.idea });
      } else if (type === "claim_chart_built") {
        stage2.charts.push({
          idea_idx: data.idea_idx,
          round: data.round,
          prior_pub_no: data.prior_pub_no,
          prior_title: data.prior_title,
          verdict: data.verdict,
          risk_score: data.risk_score,
          chart: data.chart,
        });
      } else if (type === "idea_refined") {
        const group = stage2.ideas.find((x) => x.idx === data.idea_idx);
        if (group) {
          group.refines.push({ round: data.round, idea: data.idea });
        }
      } else if (type === "risk_evaluated") {
        const group = stage2.ideas.find((x) => x.idx === data.idea_idx);
        if (group) {
          group.riskHistory.push({
            round: data.round,
            max_risk: data.max_risk,
          });
          group.maxRisk = data.max_risk;
        }
      } else if (type === "idea_finalized") {
        const group = stage2.ideas.find((x) => x.idx === data.idea_idx);
        if (group) {
          group.maxRisk = data.max_risk;
          group.isAcceptable = data.is_acceptable;
        }
      } else if (type === "stage_completed" && stage === 2) {
        if (!runState.stages_done.includes(2)) runState.stages_done.push(2);
      } else if (type === "idea_chosen") {
        stage3.chosenIdea = { title: data.title, max_risk: data.max_risk };
      } else if (type === "independent_claim_done") {
        stage3.independentClaim = data.text;
      } else if (type === "dependent_claims_done") {
        stage3.dependentClaims = data.text;
      } else if (type === "section_drafted") {
        stage3.sections.push({
          section: data.section,
          label: data.label,
          text: data.text,
        });
      } else if (type === "review_done") {
        stage3.review = data.review;
      } else if (type === "exported") {
        stage3.exported = true;
        if (!runState.stages_done.includes(3)) runState.stages_done.push(3);
      } else if (type === "all_done") {
        runState.status = "completed";
        loadHistoryList();
      } else if (type === "cancelled") {
        runState.status = "interrupted";
      } else if (type === "error") {
        runState.status = "failed";
        alert("运行失败: " + data.message);
      }
      runState.elapsed =
        Date.now() / 1000 - (runState.started_at || Date.now() / 1000);
    };

    const connectEvents = () => {
      if (eventSource) eventSource.close();
      eventSource = new EventSource("/api/runs/current/events");
      eventSource.onmessage = (e) => {
        try {
          const event = JSON.parse(e.data);
          handleEvent(event);
        } catch (err) {
          console.error("parse event failed", err, e.data);
        }
      };
      eventSource.addEventListener("end", (e) => {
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
        if (runState.status === "running") {
          runState.elapsed = Date.now() / 1000 - startedAt;
        }
      }, 1000);
    };

    const pollState = async () => {
      try {
        const resp = await fetch("/api/runs/current");
        const data = await resp.json();
        if (data && data.status) {
          runState.status = data.status;
          if (data.stages_done) runState.stages_done = data.stages_done;
        }
      } catch {}
    };

    const loadHistoryList = async () => {
      try {
        const resp = await fetch("/api/runs/history");
        const data = await resp.json();
        history.value = data.items || [];
      } catch {}
    };

    const loadHistory = async (h) => {
      if (!confirm(`加载历史记录: ${h.direction || h.dir_name}?`)) return;
      try {
        if (h.stages_done.includes(1)) {
          const r = await fetch(`/api/runs/${h.dir_name}/stage/1`);
          const d = await r.json();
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
          const r = await fetch(`/api/runs/${h.dir_name}/stage/2`);
          const d = await r.json();
          stage2.landscape = d.landscape_report;
          stage2.ideas = (d.raw_ideas || []).map((idea, i) => ({
            idx: i + 1,
            rounds: [{ round: 1, idea }],
            refines: [],
            riskHistory: [],
            maxRisk: undefined,
            isAcceptable: undefined,
          }));
          (d.refined_ideas || []).forEach((r, ri) => {
            const group = stage2.ideas[ri];
            if (!group) return;
            group.maxRisk = r.max_risk_score;
            group.isAcceptable = r.is_acceptable;
            const refinedIdea = r.idea;
            const initial = group.rounds[0] && group.rounds[0].idea;
            if (
              initial &&
              JSON.stringify(initial) !== JSON.stringify(refinedIdea)
            ) {
              group.refines.push({ round: 1, idea: refinedIdea });
            }
          });
          stage2.charts = [];
          (d.refined_ideas || []).forEach((r, ri) => {
            (r.charts || []).forEach((c) => {
              stage2.charts.push({
                idea_idx: ri + 1,
                round: 0,
                prior_pub_no: c.prior_patent_pub_no,
                prior_title: c.prior_patent_title,
                verdict: c.overall_verdict,
                risk_score: c.risk_score,
                chart: c,
              });
            });
          });
        }
        if (h.stages_done.includes(3)) {
          const r = await fetch(`/api/runs/${h.dir_name}/draft`);
          const d = await r.json();
          stage3.sections = [
            { section: "full", label: "完整初稿", text: d.markdown },
          ];
          stage3.exported = true;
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

    onMounted(async () => {
      await loadHistoryList();
      const resp = await fetch("/api/runs/current");
      const data = await resp.json();
      if (data && data.status && data.status !== "idle") {
        Object.assign(runState, data);
        const log = await (await fetch("/api/runs/current/events/log")).json();
        (log.events || []).forEach(handleEvent);
        if (data.status === "running") {
          connectEvents();
        }
      }
    });

    return {
      direction,
      hp,
      runState,
      stage1,
      stage2,
      stage3,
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
      renderMd,
      downloadUrl,
      priorElText,
      invFeatTexts,
      latestIdea,
      startRun,
      cancelRun,
      resumeRun,
      resetUI,
      loadHistory,
      viewChart,
    };
  },
}).mount("#app");
