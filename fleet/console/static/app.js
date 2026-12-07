/* DexBench Operations Console (docs/stage-7.md).
   Read-only: it shows the logs as written and re-judges nothing. The operations view uses only the
   orchestrator's events; the audit view, loaded on its own, adds audit.json and the executor's
   hidden state after the run. Fleet decisions come from the orchestrator's DISPATCH rows. */
(function () {
  "use strict";

  const SVGNS = "http://www.w3.org/2000/svg";
  const LEFT = 78, RIGHT = 14;
  const NOTABLE_ACTIONS = new Set(["A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "C1", "J1", "J2", "J3",
    "R1", "H2", "O2", "O3", "O4"]);
  const VERDICT_CLASS = { V2: "changed", V3: "mismatch", V4: "failed", V5: "changed", V6: "unknown", V7: "unknown",
    T2: "failed", T3: "unknown" };
  const ACTION_CLASS = { A2: "retry", A5: "retry", A3: "escalate", A4: "escalate", A6: "escalate", A7: "escalate",
    A9: "escalate", O3: "escalate", O4: "escalate", A8: "resume", C1: "recover", J1: "recover", J2: "recover",
    J3: "recover", R1: "defer", H2: "wait", O2: "confirm" };
  const DOMAIN = { retail: "리테일", logistics: "물류", manufacturing: "제조", hotel: "호텔" };
  const MARK = { TRUE: "✓", FALSE: "✗", UNKNOWN: "?", WAITING: "…" };
  const RESULT = { TRUE: "참", FALSE: "거짓", UNKNOWN: "모름", WAITING: "대기" };
  const STEP_TEXT = { SUCCEEDED: "응답 SUCCEEDED", FAILED: "응답 FAILED", lost: "명령 유실 (저널 NOT_RECEIVED)",
    open: "최종 응답 대기", clear: "시야 확보" };
  const JOB_TITLE = { run: "시나리오 실행", "run-all": "전체 실행 (run-all)", test: "테스트 (unittest)" };
  const EPS = 1e-6;

  const S = {
    mode: "server", entries: [], ops: null, audit: null, X: null, t: 0, end: 0, tick: -1,
    playing: false, speed: 1, last: 0, selected: null, follow: true, tab: "ops", shown: 0, rows: [],
    timelines: {}, query: new URLSearchParams(location.search), load: 0
  };

  const $ = (id) => document.getElementById(id);
  const f1 = (t) => (Math.floor(t * 10 + EPS) / 10).toFixed(1);
  const at = (e, t) => e != null && e.t <= t + EPS;
  const css = (robot) => (robot === "--" ? "fleet" : robot.replace(/[^A-Za-z0-9_-]/g, "_"));

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" })[c]);
  }
  function show(value) {
    if (value === null || value === undefined) return "-";
    return Array.isArray(value) ? "[" + value.join(",") + "]" : String(value);
  }
  function node(tag, attrs, text) {
    const n = document.createElementNS(SVGNS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  function count(list, t, key) {  // how many items of a list sorted by `key` are at or before t
    let lo = 0, hi = list.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (list[mid][key || "t"] <= t + EPS) lo = mid + 1; else hi = mid; }
    return lo;
  }
  function lastAt(list, t, key) { const n = count(list, t, key); return n ? list[n - 1] : null; }
  function showError(message) { const box = $("error"); box.textContent = message; box.hidden = false; }
  function clearError() { $("error").hidden = true; }  // also on a click on the box (its tooltip: 눌러서 닫기)
  const reason = (err) => (err && err.message ? err.message : String(err));
  const fail = (err) => showError("오류: " + reason(err));
  window.addEventListener("error", (e) => showError("화면 오류: " + e.message));
  window.addEventListener("unhandledrejection", (e) => fail(e.reason));

  // --- the log, indexed for display (nothing here decides anything) -----------------------------

  function isNotable(e) {
    switch (e.kind) {
      case "VERDICT": return e.rule !== "V1" && e.rule !== "T1";
      case "ACTION": return NOTABLE_ACTIONS.has(e.rule) || e.rule === "L1" || e.rule === "L2";
      case "CMD": return e.purpose === "clear_view" || !!e.resend || e.attempt > 1;
      case "LINK": return !e.first;
      case "HB_MISS": case "QUERY": case "JOURNAL": case "TICKET": case "OPERATOR": case "DISPATCH": return true;
      default: return false;
    }
  }
  const followable = (e) => isNotable(e) && e.kind !== "CMD" && e.kind !== "HB_MISS" && e.kind !== "QUERY";

  function index(ops) {
    const X = { robots: ops.robots.map((r) => r.id), domains: {}, R: {}, events: ops.events, dispatch: [],
      tickets: [], operator: [], follow: [], taskInfo: {}, end: ops.end || 0 };
    ops.robots.forEach((r) => {
      X.domains[r.id] = r.domain;
      X.R[r.id] = { tasks: [], steps: [], marks: [], links: [], misses: [], decisions: [], done: [], actions: [],
        notable: [], planned: 0, idle: null };
    });
    const openTask = {}, openStep = {};
    ops.events.forEach((e, i) => {
      e.i = i;
      if (followable(e)) X.follow.push(e);
      if (e.kind === "DISPATCH") { X.dispatch.push(e); return; }
      const R = X.R[e.robot];
      if (!R) return;
      if (followable(e)) R.notable.push(e);
      if (e.kind === "PLAN") R.planned = e.tasks.length;
      else if (e.kind === "TASK") { X.taskInfo[e.task_run] = e; startTask(R, openTask, e.robot, e.task_run, e.t, false); }
      else if (e.kind === "ACTION") {
        R.actions.push(e);
        if (e.action === "DEFER") endTask(openTask, e.robot, e.t, "deferred");
        else if (e.action === "HAND_OVER") startTask(R, openTask, e.robot, e.task_run, e.t, true);
        else if (e.action === "TASK_DONE") { endTask(openTask, e.robot, e.t, "done"); R.done.push(e); }
        if (NOTABLE_ACTIONS.has(e.rule)) R.marks.push({ t: e.t, code: e.rule, cls: ACTION_CLASS[e.rule], shape: "circle", e });
      } else if (e.kind === "CMD") {
        closeStep(openStep, e.robot, e.t, "open");
        openStep[e.robot] = { t0: e.t, t1: null, status: "open", e, clear: e.purpose === "clear_view" };
        R.steps.push(openStep[e.robot]);
      } else if (e.kind === "RESP" || e.kind === "JOURNAL") {
        const s = openStep[e.robot];
        const final = e.kind === "RESP" ? (e.status === "SUCCEEDED" || e.status === "FAILED") : e.status !== "RUNNING";
        if (s && !e.stale && s.e.cmd_id === e.cmd_id && final) {
          closeStep(openStep, e.robot, e.t, e.status === "NOT_RECEIVED" ? "lost" : e.status);
        }
      } else if (e.kind === "LINK") R.links.push(e);
      else if (e.kind === "HB_MISS") R.misses.push(e);
      else if (e.kind === "VERDICT" && isNotable(e)) R.marks.push({ t: e.t, code: e.rule, cls: VERDICT_CLASS[e.rule] || "unknown", shape: "diamond", e });
      else if (e.kind === "TICKET") { X.tickets.push(e); R.marks.push({ t: e.t, code: e.ticket, cls: "ticket", shape: "flag", e }); }
      else if (e.kind === "OPERATOR") X.operator.push(e);
      else if (e.kind === "IDLE") R.idle = e.t;
    });
    X.robots.forEach((r) => { endTask(openTask, r, X.end, "open"); closeStep(openStep, r, X.end, "open"); });
    X.dispatch.forEach((d) => d.fleet.forEach((row) => { if (X.R[row.robot]) X.R[row.robot].decisions.push({ t: d.t, row, e: d }); }));
    return X;
  }
  function startTask(R, open, robot, run, t, resumed) {
    endTask(open, robot, t, "open");
    open[robot] = { run, t0: t, t1: null, how: "open", resumed };
    R.tasks.push(open[robot]);
  }
  function endTask(open, robot, t, how) { const s = open[robot]; if (s) { s.t1 = t; s.how = how; delete open[robot]; } }
  function closeStep(open, robot, t, status) { const s = open[robot]; if (s) { s.t1 = t; s.status = status; delete open[robot]; } }

  // --- loading ----------------------------------------------------------------------------------

  async function getJSON(path) {
    let response;
    try {
      response = await fetch(path, { cache: "no-store" });
    } catch (err) {  // no answer at all (the browser says only "Failed to fetch")
      throw new Error("콘솔 서버에 연결하지 못했습니다. python -m fleet console이 실행 중인지 확인하세요.");
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || path + " → " + response.status);
    return data;
  }

  async function init() {
    bindControls();
    const q = S.query;
    if (q.get("clean") === "1") document.body.classList.add("clean");
    const embedded = $("fleet-data");
    let start = q.has("t") ? parseFloat(q.get("t")) : null;
    if (embedded) {
      S.mode = "export";
      document.body.classList.add("export");
      const data = JSON.parse(embedded.textContent);
      S.entries = [{ name: data.operations.name, description: data.operations.description, run: true, scenario: true }];
      fillRunSelect(data.operations.name);
      useRun(data.operations, data.audit, start);
    } else {
      await loadEntries();
      const name = q.get("run") || (S.entries.find((e) => e.run) || {}).name;
      if (!name) { showEmpty("실행 기록이 없습니다. [전체 실행]을 누르거나 명령줄에서 python -m fleet run-all을 실행하세요."); return; }
      await openRun(name, start);
    }
    if (parseFloat(q.get("speed")) > 0) setSpeed(parseFloat(q.get("speed")));
    if (q.get("tab") === "audit") switchTab("audit");
    if (q.get("play") === "1") play();
  }

  async function loadEntries() {
    S.entries = (await getJSON("api/runs")).entries;
    fillRunSelect(S.ops ? S.ops.name : null);
  }

  function fillRunSelect(current) {
    $("run-select").innerHTML = S.entries.map((e) => {
      const audit = e.audit ? (e.audit.passed ? " · 사후 검증 통과" : " · 사후 검증 실패") : "";
      const label = !e.run ? `${e.name}  (실행 전)` : e.unreadable ? `${e.name}  (기록을 읽을 수 없음)`
        : `${e.name}  (${e.done}/${e.planned} · ${f1(e.end)} s${audit})`;
      return `<option value="${esc(e.name)}">${esc(label)}</option>`;
    }).join("");
    if (current) $("run-select").value = current;
  }

  async function openRun(name, start) {
    pause();
    clearError();  // a new choice: an earlier failure no longer applies
    const load = ++S.load;
    const entry = S.entries.find((e) => e.name === name);
    $("run-select").value = name;
    $("run-desc").textContent = entry ? entry.description : "";
    if (!entry || !entry.run) {
      showEmpty(`${name}: 아직 실행하지 않았습니다. [시나리오 실행]을 누르면 python -m fleet run으로 실행합니다.`);
      return;
    }
    let ops;
    try {
      ops = await getJSON("api/run/" + encodeURIComponent(name));
    } catch (err) {
      if (load === S.load) showEmpty(`${name}: ${reason(err)}`);
      return;
    }
    if (load === S.load) useRun(ops, null, start);  // arrow keys in the list pick runs fast: the last choice wins
  }

  function useRun(ops, audit, start) {
    S.ops = ops; S.audit = audit; S.X = index(ops); S.end = S.X.end; S.tick = -1; S.timelines = {};
    S.selected = undefined;  // not null: the first selection, even of nothing, draws the evidence panel
    $("run-desc").textContent = ops.description || "";
    $("run-desc").title = ops.description || "";
    $("empty").hidden = true;
    $("ops").hidden = S.tab !== "ops";
    $("audit").hidden = S.tab !== "audit";
    $("scrub").max = String(Math.round(S.end * 10));
    $("clock-end").textContent = "/ " + f1(S.end);
    buildLog();
    if (S.tab === "ops") drawOpsTimeline();
    else showAudit().catch(fail);
    setTime(start != null && isFinite(start) ? start : S.end);
  }

  function showEmpty(message) {
    S.ops = null; S.audit = null; S.X = null;  // nothing to play: the controls do nothing until a run opens
    $("ops").hidden = true; $("audit").hidden = true;
    $("empty").hidden = false; $("empty").textContent = message;
    $("clock-t").textContent = "0.0"; $("clock-end").textContent = "";
  }

  // --- time ---------------------------------------------------------------------------------------

  function setTime(t) {
    if (!S.X) return;
    S.t = Math.max(0, Math.min(S.end, t));
    $("clock-t").textContent = f1(S.t);
    $("scrub").value = String(Math.round(S.t * 10));
    Object.values(S.timelines).forEach((tl) => tl.moveTo(S.t));
    const tick = Math.floor(S.t * 10 + EPS);
    if (tick === S.tick) return;
    S.tick = tick;
    renderCards();
    revealLog();
    if (S.follow) followSelect();
  }
  function play() {
    if (!S.X) return;
    if (S.t >= S.end - EPS) setTime(0);
    S.playing = true; S.last = performance.now(); $("play").textContent = "⏸";
    requestAnimationFrame(frame);
  }
  function pause() { S.playing = false; $("play").textContent = "▶"; }
  function frame(now) {
    if (!S.playing) return;
    const dt = Math.min(0.25, (now - S.last) / 1000);
    S.last = now;
    setTime(S.t + dt * S.speed);
    if (S.t >= S.end - EPS) { pause(); return; }
    requestAnimationFrame(frame);
  }
  function setSpeed(x) { S.speed = x; $("speed").value = String(x); }

  // --- status cards ---------------------------------------------------------------------------------

  function decisionAt(R, t) {  // the orchestrator's own words: its latest DISPATCH row for this robot
    if (R.idle != null && R.idle <= t + EPS) return { decision: "완료", rule: "--", reason: "작업 지시를 모두 마침", cls: "done" };
    const d = lastAt(R.decisions, t);
    if (!d) return { decision: "기록된 네 도메인 판단 없음", rule: "", reason: "예외가 없어 DISPATCH가 아직 없음: 자기 작업을 자율로 수행", cls: "" };
    return Object.assign({}, d.row, { cls: d.row.rule === "--" ? "done" : d.row.rule });
  }

  function robotCard(robot, R, t) {
    const d = decisionAt(R, t);
    const link = lastAt(R.links, t);
    const misses = R.misses.filter((m) => at(m, t) && link && m.t > link.t + EPS);
    let linkHtml = `<span class="link none">링크 시작 전</span>`;
    if (link && link.state === "DOWN") linkHtml = `<span class="link down">● 링크 DOWN ${f1(link.t)}~</span>`;
    else if (link) linkHtml = `<span class="link up">● 링크 UP</span>` + (misses.length
      ? ` <span class="link down">누락 ${misses.length}/${misses[misses.length - 1].of}</span>` : "");
    const seg = lastAt(R.tasks, t, "t0");
    const info = seg ? S.X.taskInfo[seg.run] : null;
    let task = "작업 전";
    if (seg) {
      const ended = seg.t1 != null && seg.t1 <= t + EPS;
      task = seg.run + (ended && seg.how === "done" ? " 완료" : ended && seg.how === "deferred" ? " 미룸 (R1)" : "")
        + (seg.resumed && !ended ? " (미뤘던 작업)" : "");
    }
    const step = lastAt(R.steps, t, "t0");
    let stepText = "";
    if (step) {
      const c = step.e;
      const what = step.clear ? `시야 확보 ${c.skill}` : `단계 ${c.step}/${c.of} ${c.skill}` + (c.attempt > 1 ? ` · 시도 ${c.attempt}/${c.max_attempts}` : "");
      const status = step.t1 != null && step.t1 <= t + EPS ? (STEP_TEXT[step.status] || step.status) : "실행 중";
      stepText = `${c.cmd_id} ${what}${c.resend ? " (재전송)" : ""} · ${status}`;
    }
    const last = lastAt(R.notable, t);
    return `<div class="card ${esc(d.cls)}">
      <div class="head"><span class="id">${esc(robot)}</span><span class="domain">${esc(DOMAIN[S.X.domains[robot]] || S.X.domains[robot] || "")}</span>${linkHtml}</div>
      <div><span class="badge ${esc(d.cls)}">${esc(d.decision)}${d.rule && d.rule !== "--" ? " " + esc(d.rule) : ""}</span></div>
      <div class="reason" title="${esc(d.reason)}">${esc(d.reason)}</div>
      <div class="task" title="${esc(info ? info.instruction : "")}">${esc(task)}</div>
      <div class="step">${esc(stepText)}</div>
      <div class="last" data-i="${last ? last.i : ""}" title="${esc(last ? last.text : "")}">${last ? esc(`${f1(last.t)} ${last.kind} ${last.text}`) : ""}</div>
      <div class="progress">작업 ${count(R.done, t)}/${R.planned} 완료</div></div>`;
  }

  function activeTicket(t) {
    let active = null;
    S.X.operator.forEach((e) => {
      if (!at(e, t)) return;
      if (e.status === "ASSIGNED") active = e;
      else if ((e.status === "DONE" || e.status === "UNABLE") && active && active.ticket === e.ticket) active = null;
    });
    return active;
  }

  function ticketFacts(k) {  // the logged events that mark a ticket's way through the desk
    const R = S.X.R[k.robot], ops = S.X.operator.filter((e) => e.ticket === k.ticket);
    const find = (status) => ops.find((e) => e.status === status) || null;
    const ended = find("DONE") || find("UNABLE");
    return {
      assigned: find("ASSIGNED"), started: find("STARTED"), ended,
      defer: R.actions.find((a) => a.action === "DEFER" && a.task_run === k.task_run && Math.abs(a.t - k.t) < EPS) || null,
      hand: R.actions.find((a) => a.action === "HAND_OVER" && a.task_run === k.task_run && a.t >= k.t - EPS) || null,
      confirm: R.actions.find((a) => (a.rule === "O2" && a.ticket === k.ticket)
        || (a.rule === "O3" && ended && ended.status === "DONE" && a.t >= ended.t - EPS)) || null
    };
  }

  function ticketState(k, t) {
    const f = ticketFacts(k);
    if (at(f.confirm, t)) return f.confirm.rule === "O2" ? "관측으로 확인 (O2), 자율 재개" : "확인 안 됨 → 다시 이관 (O3)";
    if (at(f.ended, t)) return f.ended.status === "DONE" ? "완료 보고 → 관측 확인 중" : "조작자 처리 불가 (O4)";
    if (at(f.started, t)) return "원격 조작 중";
    if (at(f.assigned, t)) return "배정됨 (O1)";
    if (at(f.defer, t) && !at(f.hand, t)) return "미룸 (R1), 다음 작업 경계에서 넘김";
    const d = lastAt(S.X.dispatch, t);
    const queue = d ? d.operator.queue : [];
    const k1 = queue.findIndex((entry) => entry.startsWith(k.ticket + " "));
    return k1 >= 0 ? `조작자 대기 ${k1 + 1}/${queue.length}` : "조작자 대기";
  }

  function operatorCard(t) {
    const active = activeTicket(t);
    const d = lastAt(S.X.dispatch, t);
    const queue = d ? d.operator.queue : [];
    const rows = S.X.tickets.filter((k) => at(k, t)).map((k) => `<div class="ticket" data-i="${k.i}">
      <span class="prio ${esc(k.priority)}">${esc(k.priority)}</span><b>${esc(k.ticket)}</b> ${esc(k.robot)} ${esc(k.task_run)}${k.step ? " 단계 " + k.step : " 작업"}
      <span class="state">${esc(ticketState(k, t))}</span></div>`).join("");
    return `<div class="card operator ${active ? "R2" : ""}">
      <div class="head"><span class="id">조작자</span><span class="domain">1명 · 한 번에 1대</span></div>
      <div><span class="badge ${active ? "R2" : "done"}">${active ? esc(`${active.ticket} (${active.robot}) 처리 중`) : "비어 있음"}</span></div>
      <div class="reason">대기열: ${queue.length ? esc(queue.join(", ")) : "없음"}</div>
      ${rows || `<div class="reason">티켓 없음</div>`}</div>`;
  }

  function renderCards() {
    const t = S.t;
    $("cards").innerHTML = S.X.robots.map((r) => robotCard(r, S.X.R[r], t)).join("") + operatorCard(t);
  }

  // --- event list ---------------------------------------------------------------------------------

  function buildLog() {
    const robots = S.X.robots.concat(["--"]);
    $("log").innerHTML = S.X.events.map((e) => `<div class="row future r-${css(e.robot)}${isNotable(e) ? " notable" : ""}" data-i="${e.i}">`
      + `<span class="t">${f1(e.t)}</span><span class="r">${esc(e.robot)}</span><span class="k">${esc(e.kind)}</span>`
      + `<span class="x">${esc(e.text)}</span></div>`).join("");
    S.rows = $("log").children;
    S.shown = 0;
    $("log-filters").innerHTML = robots.map((r) => `<label><input type="checkbox" data-robot="${esc(r)}" checked>${r === "--" ? "네 도메인" : esc(r)}</label>`).join("");
    let style = $("log-style");
    if (!style) { style = document.createElement("style"); style.id = "log-style"; document.head.appendChild(style); }
    style.textContent = robots.map((r) => `#log.hide-${css(r)} .r-${css(r)} { display: none; }`).join("\n");
    robots.forEach((r) => $("log").classList.remove("hide-" + css(r)));
  }

  function revealLog() {
    const n = count(S.X.events, S.t);
    for (let i = S.shown; i < n; i++) S.rows[i].classList.remove("future");
    for (let i = n; i < S.shown; i++) S.rows[i].classList.add("future");
    const changed = n !== S.shown;
    S.shown = n;
    if (changed && S.follow) $("log").scrollTop = $("log").scrollHeight;
  }

  function select(i, byUser) {
    if (byUser) { S.follow = false; $("follow").checked = false; }
    if (S.selected === i) return;
    if (S.selected != null && S.rows[S.selected]) S.rows[S.selected].classList.remove("sel");
    S.selected = i;
    if (i != null && S.rows[i]) {
      S.rows[i].classList.add("sel");
      if (byUser) S.rows[i].scrollIntoView({ block: "nearest" });
    }
    Object.values(S.timelines).forEach((tl) => tl.highlight(i));
    renderDetail(i == null ? null : S.X.events[i]);
  }
  function followSelect() { const e = lastAt(S.X.follow, S.t); select(e ? e.i : null, false); }

  // --- evidence -----------------------------------------------------------------------------------

  function renderDetail(e) {
    if (!e) {
      $("detail-title").textContent = "";
      $("detail").innerHTML = `<div class="muted">재생 위치까지 주요 사건이 없습니다. 타임라인의 표시나 이벤트를 누르면 그 내용이 여기 나옵니다.</div>`;
      return;
    }
    $("detail-title").textContent = `t=${f1(e.t)} ${e.robot} ${e.kind}`;
    const view = { VERDICT: verdictView, DISPATCH: dispatchView, TICKET: ticketView, ACTION: actionView }[e.kind] || linesView;
    $("detail").innerHTML = view(e);
  }

  function checks(items, label) {
    if (!items || !items.length) return "";
    return `<table><tr><th>${esc(label)}</th><th>조건</th><th>관측 (값 [센서 시각])</th></tr>` + items.map((c) => {
      const seen = c.readings.map((r) => esc(`${r.subject}.${r.field}=${show(r.value)} [${r.sensor} ${f1(r.t)}]`)).join("<br>")
        || `<span class="muted">${c.cause === "hidden" ? "가려짐" : c.cause === "no_sensor" ? "보고할 센서 없음" : "새 관측 없음"}</span>`;
      return `<tr><td class="res-${esc(c.result)}">${MARK[c.result] || "?"} ${esc(RESULT[c.result] || c.result)}</td>`
        + `<td>${esc(c.check)}${c.note ? `<div class="muted">${esc(c.note)}</div>` : ""}</td><td class="readings">${seen}</td></tr>`;
    }).join("") + `</table>`;
  }

  function nextAction(e) {
    const a = S.X.R[e.robot] ? S.X.R[e.robot].actions.find((x) => x.i > e.i) : null;
    return a ? `<div class="meta">다음 조치: <b>${esc(a.action)} [${esc(a.rule)}]</b> ${esc(a.detail)}</div>` : "";
  }

  function verdictView(e) {
    const where = e.scope === "step"
      ? `${e.task_run} ${e.step}/${e.of} ${e.skill}${e.attempt > 1 ? ` · 시도 ${e.attempt}/${e.max_attempts}` : ""} · ${e.cmd_id}`
      : `${e.task_run} 작업 성공 조건`;
    const response = e.scope === "step" ? `응답 <b>${esc(e.response)}</b>${e.reason ? ": " + esc(e.reason) : ""} · ` : "";
    return `<h3>${esc(e.rule)} ${esc(e.verdict)}${e.outcome ? ` <span class="muted">(${esc(e.outcome)})</span>` : ""}</h3>
      <div class="meta">${esc(where)}<br>${response}${esc(f1(e.since))}초 이후 관측만 근거로 씀</div>
      ${checks(e.evidence, e.scope === "step" ? "작업 후 상태" : "성공 조건")}${checks(e.pre, "시작 조건")}${nextAction(e)}`;
  }

  function actionView(e) {
    const about = e.ticket ? ` · ${esc(e.ticket)}` : "";
    return `<h3>${esc(e.action)} [${esc(e.rule)}]</h3><div class="meta">${esc(e.task_run || "")}${about}</div>
      <div>${esc(e.detail)}</div>${checks(e.evidence, e.rule === "O2" ? "목표 상태" : e.rule === "A8" ? "시작 조건" : "근거")}`;
  }

  function dispatchView(e) {
    const rows = e.fleet.map((r) => `<tr><td><b>${esc(r.robot)}</b></td><td><span class="badge ${esc(r.rule === "--" ? "done" : r.rule)}">${esc(r.decision)} ${esc(r.rule === "--" ? "" : r.rule)}</span></td>`
      + `<td>${esc(r.task_run || "")}</td><td>${esc(r.reason)}</td></tr>`).join("");
    const desk = e.operator;
    return `<h3>네 도메인 판단 (DISPATCH)</h3><div class="meta">원인: ${esc(e.causes.join("; "))}</div>
      <table><tr><th>로봇</th><th>판단</th><th>작업</th><th>근거 (상위 시스템이 기록한 그대로)</th></tr>${rows}</table>
      <div class="meta">조작자: ${esc(desk.active || "비어 있음")} · 대기열: ${esc(desk.queue.join(", ") || "없음")}</div>`;
  }

  function ticketView(e) {
    const where = e.step ? `${e.task_run} 단계 ${e.step}/${e.of} ${e.skill} (${e.rerun})` : `${e.task_run} 작업`;
    const list = (items) => `<ul>${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`;
    const attempts = (e.attempts || []).map((a) => `시도 ${a.attempt} ${a.cmd_id}${a.variant ? " " + a.variant : ""}: ${a.response || "-"}${a.verdict ? " → " + a.verdict : ""}`);
    return `<h3>${esc(e.ticket)} <span class="prio ${esc(e.priority)}">${esc(e.priority)}</span> ${esc(e.verdict)}</h3>
      <div class="meta">${esc(e.robot)} ${esc(where)} · ${esc(e.instruction)}</div>
      <div>${esc(e.why)}</div>
      <div class="meta">요청</div><div>${esc(e.request)}</div>
      <div class="meta">하면 안 되는 것</div>${list(e.must_not || [])}
      <div class="meta">목표 상태와 재개 조건</div>${list(e.more.filter((line) => line.startsWith("목표 상태") || line.startsWith("재개 조건")))}
      ${attempts.length ? `<div class="meta">시도 이력</div>${list(attempts)}` : ""}${checks(e.observations, "최근 관측")}`;
  }

  function linesView(e) {
    return `<pre>${esc([e.text].concat(e.more || []).join("\n"))}</pre>`;
  }

  // --- timelines ----------------------------------------------------------------------------------

  function makeTimeline(host, height, end) {
    host.innerHTML = "";
    const width = Math.max(640, host.clientWidth || 1200);
    const svg = node("svg", { class: "tl", width, height, viewBox: `0 0 ${width} ${height}` });
    host.appendChild(svg);
    const x0 = LEFT, x1 = width - RIGHT, span = Math.max(end, 1);
    const tl = { svg, width, height, end: span, moveTo: () => {}, highlight: () => {} };
    tl.x = (t) => x0 + (x1 - x0) * Math.max(0, Math.min(span, t)) / span;
    tl.time = (px) => (px - x0) / (x1 - x0) * span;
    tl.add = (tag, attrs, text) => svg.appendChild(node(tag, attrs, text));
    tl.titled = (tag, attrs, title) => { const n = tl.add(tag, attrs); n.appendChild(node("title", {}, title)); return n; };
    let dragging = false;
    const timeAt = (ev) => { const box = svg.getBoundingClientRect(); return tl.time((ev.clientX - box.left) * width / box.width); };
    svg.addEventListener("mousedown", (ev) => {
      const hit = ev.target.closest("[data-i]");
      if (hit) { const i = +hit.getAttribute("data-i"); pause(); setTime(S.X.events[i].t); select(i, true); return; }
      dragging = true; pause(); setTime(timeAt(ev));
    });
    svg.addEventListener("mousemove", (ev) => { if (dragging) setTime(timeAt(ev)); });
    window.addEventListener("mouseup", () => { dragging = false; });
    return tl;
  }

  function tickStep(tl) {
    const px = (tl.width - LEFT - RIGHT) / tl.end;
    return [1, 2, 5, 10, 20, 30, 60, 120].find((s) => s * px >= 64) || 120;
  }
  function gridAndAxis(tl, y) {
    const step = tickStep(tl);
    for (let t = 0; t <= tl.end + EPS; t += step) {
      const x = tl.x(t);
      tl.add("line", { x1: x, x2: x, y1: 0, y2: y, class: "grid" });
      tl.add("text", { x, y: y + 14, class: "tick", "text-anchor": "middle" }, String(Math.round(t)));
    }
    tl.add("text", { x: 8, y: y + 14, class: "sub" }, "가상 시각 s");
  }
  function playhead(tl, bottom) {
    const line = tl.add("line", { x1: LEFT, x2: LEFT, y1: 0, y2: bottom, class: "playhead" });
    tl.moveTo = (t) => { const x = tl.x(t); line.setAttribute("x1", x); line.setAttribute("x2", x); };
    tl.highlight = (i) => {
      tl.svg.querySelectorAll(".sel").forEach((n) => n.classList.remove("sel"));
      if (i != null) tl.svg.querySelectorAll(`[data-i="${i}"]`).forEach((n) => n.classList.add("sel"));
    };
    tl.moveTo(S.t);
    tl.highlight(S.selected);
  }
  function lane(tl, y, h, label, sub) {
    tl.add("rect", { x: 0, y: y + 1, width: tl.width, height: h - 2, class: "lane" });
    tl.add("text", { x: 8, y: y + h / 2 + (sub ? -2 : 4), class: "lab" }, label);
    if (sub) tl.add("text", { x: 8, y: y + h / 2 + 12, class: "sub" }, sub);
  }
  function bar(tl, t0, t1, y, h, cls, title, extra) {
    const x = tl.x(t0), w = Math.max(1.5, tl.x(t1 == null ? tl.end : t1) - x);
    return tl.titled("rect", Object.assign({ x, y, width: w, height: h, class: cls }, extra || {}), title);
  }
  function mark(tl, m, x, y) {
    const attrs = { class: `mk c-${m.cls}`, "data-i": m.e.i };
    const title = `${f1(m.t)} ${m.e.kind} ${m.e.text}`;
    if (m.shape === "diamond") return tl.titled("path", Object.assign(attrs, { d: `M${x},${y - 6} L${x + 6},${y} L${x},${y + 6} L${x - 6},${y} Z` }), title);
    if (m.shape === "flag") return tl.titled("path", Object.assign(attrs, { d: `M${x - 1},${y + 7} L${x - 1},${y - 7} L${x + 8},${y - 4} L${x},${y - 1} Z` }), title);
    return tl.titled("circle", Object.assign(attrs, { cx: x, cy: y, r: 4.5 }), title);
  }
  function markGroups(marks, x) {  // marks within 10 px share one label, "V4·A3·TK-001·R1", in one of two rows
    const groups = [];
    marks.forEach((m) => {
      const px = x(m.t), g = groups[groups.length - 1];
      if (g && px - g.first < 10) g.marks.push(m); else groups.push({ first: px, marks: [m] });
    });
    const rows = [[], []];
    groups.forEach((g) => {
      g.x = g.marks.reduce((sum, m) => sum + x(m.t), 0) / g.marks.length;
      const w = g.marks.reduce((sum, m) => sum + m.code.length + 1, 0) * 5.8 + 4;
      g.row = rows.findIndex((taken) => taken.every(([a, b]) => g.x + w / 2 < a || g.x - w / 2 > b));
      if (g.row >= 0) rows[g.row].push([g.x - w / 2, g.x + w / 2]);
    });
    return groups;
  }

  const FLEET_H = 24, ROBOT_H = 72, OPER_H = 44, AXIS_H = 22;

  function drawOpsTimeline() {
    const X = S.X;
    const height = FLEET_H + X.robots.length * ROBOT_H + OPER_H + AXIS_H;
    const tl = makeTimeline($("timeline"), height, X.end);
    lane(tl, 0, FLEET_H, "네 도메인");
    X.dispatch.forEach((d) => {
      const x = tl.x(d.t);
      tl.titled("path", { d: `M${x - 5},5 L${x + 5},5 L${x},16 Z`, class: "mk c-fleet", "data-i": d.i },
        `${f1(d.t)} DISPATCH: ${d.causes.join("; ")}`);
    });
    X.robots.forEach((r, k) => robotLane(tl, r, X.R[r], FLEET_H + k * ROBOT_H));
    operatorLane(tl, FLEET_H + X.robots.length * ROBOT_H);
    gridAndAxis(tl, height - AXIS_H);
    playhead(tl, height - AXIS_H);
    S.timelines.ops = tl;
  }

  function robotLane(tl, robot, R, y) {
    lane(tl, y, ROBOT_H, robot, DOMAIN[S.X.domains[robot]] || "");
    R.tasks.forEach((s) => {
      const title = `${s.run} ${f1(s.t0)}–${f1(s.t1 == null ? S.X.end : s.t1)} s` + (s.how === "deferred" ? " · 미룸 (R1)" : "")
        + (s.resumed ? " · 미뤘던 작업을 작업 경계에서 조작자에게 넘긴 뒤" : "");
      const b = bar(tl, s.t0, s.t1, y + 31, 20, "task" + (s.how === "deferred" ? " deferred" : ""), title, { rx: 3 });
      if (+b.getAttribute("width") > 46) tl.add("text", { x: tl.x(s.t0) + 4, y: y + 43, class: "tasklab" }, s.run + (s.resumed ? " ↺" : ""));
    });
    R.steps.forEach((s) => {
      const cls = s.clear ? "clear" : s.status;
      bar(tl, s.t0, s.t1, y + 46, 5, "step " + cls, `${s.e.cmd_id} ${s.e.skill} ${f1(s.t0)}–${f1(s.t1)} s · ${STEP_TEXT[cls] || cls}`, { "data-i": s.e.i });
    });
    const stop = R.idle != null ? R.idle : S.X.end;  // a DISPATCH row holds until the next one, or until the robot is idle
    R.decisions.forEach((d, k) => {
      if (d.row.rule === "--") return;
      const next = Math.min(k + 1 < R.decisions.length ? R.decisions[k + 1].t : S.X.end, stop);
      if (next > d.t) bar(tl, d.t, next, y + 54, 5, "dec " + d.row.rule, `${f1(d.t)} ${d.row.decision} ${d.row.rule}: ${d.row.reason}`);
    });
    if (R.idle != null) bar(tl, R.idle, S.X.end, y + 54, 5, "dec done", `${f1(R.idle)} s~ 완료: 작업 지시를 모두 마침`);
    let from = 0, state = "none";
    R.links.forEach((l) => { bar(tl, from, l.t, y + 62, 5, "link " + state, `링크 ${state === "none" ? "시작 전" : state.toUpperCase()} ${f1(from)}–${f1(l.t)} s`); from = l.t; state = l.state === "UP" ? "up" : "down"; });
    bar(tl, from, S.X.end, y + 62, 5, "link " + state, `링크 ${state.toUpperCase()} ${f1(from)} s~`);
    R.misses.forEach((m) => tl.titled("rect", { x: tl.x(m.t) - 1, y: y + 59, width: 2, height: 11, class: "miss" }, `${f1(m.t)} 하트비트 누락 ${m.missed}/${m.of}`));
    markGroups(R.marks, tl.x).forEach((g) => {
      g.marks.forEach((m, k) => mark(tl, m, g.x + (k - (g.marks.length - 1) / 2) * 7, y + 24));
      if (g.row < 0) return;  // no free label row: the marks keep their tooltips
      const label = tl.add("text", { x: g.x, y: y + 15 - g.row * 9, class: "mklab", "text-anchor": "middle" });
      g.marks.forEach((m, k) => {
        if (k) label.appendChild(node("tspan", { class: "c-sep" }, "·"));
        label.appendChild(node("tspan", { class: "c-" + m.cls }, m.code));
      });
    });
  }

  function operatorLane(tl, y) {
    lane(tl, y, OPER_H, "조작자", "1명");
    const rows = [];
    S.X.tickets.forEach((k) => {
      const f = ticketFacts(k);
      const finish = f.confirm ? f.confirm.t : f.ended ? f.ended.t : S.X.end;
      let row = rows.findIndex((busyUntil) => busyUntil < k.t - EPS);
      if (row < 0) { row = rows.length; rows.push(0); }
      rows[row] = finish;
      const top = y + 4 + Math.min(row, 1) * 19, h = 16, i = { "data-i": k.i, rx: 3 };
      let t = k.t;
      if (f.defer) { const until = f.hand ? f.hand.t : (f.assigned ? f.assigned.t : null); bar(tl, t, until, top, h, "op defer", `${k.ticket} 미룸 (R1): ${k.task_run}을 미루고 다음 작업 먼저`, i); t = until == null ? t : until; }
      bar(tl, t, f.assigned ? f.assigned.t : null, top, h, "op wait", `${k.ticket} ${k.priority} 조작자 대기`, i);
      if (f.assigned) bar(tl, f.assigned.t, f.started ? f.started.t : (f.ended ? f.ended.t : null), top, h, "op assigned", `${k.ticket} 배정 (O1), 조작자 응답 대기`, i);
      if (f.started) bar(tl, f.started.t, f.ended ? f.ended.t : null, top, h, "op teleop", `${k.ticket} 원격 조작 ${f1(f.started.t)}–${f.ended ? f1(f.ended.t) : "…"} s`, i);
      if (f.ended && f.confirm) bar(tl, f.ended.t, f.confirm.t, top, h, "op check", `${k.ticket} 완료 보고 → 관측 확인 ${f.confirm.rule}`, i);
      tl.add("text", { x: tl.x(k.t) + 4, y: top + 12, class: "oplab" }, `${k.ticket} ${k.robot} ${k.priority}`);
    });
  }

  // --- audit view: the only place the executor's hidden state appears ----------------------------

  async function showAudit() {
    if (!S.ops) return;
    if (!S.audit) {
      if (S.mode === "export") { $("audit-summary").innerHTML = `<div class="muted">사후 검증 데이터가 없습니다.</div>`; return; }
      const name = S.ops.name;
      $("audit-summary").innerHTML = `<div class="muted">사후 검증 결과와 실제 상태를 불러오는 중…</div>`;
      let audit;
      try {
        audit = await getJSON("api/run/" + encodeURIComponent(name) + "/audit");
      } catch (err) {
        if (!S.ops || S.ops.name !== name) return;
        ["audit-expect", "findings", "faults", "audit-timeline"].forEach((id) => { $(id).innerHTML = ""; });
        delete S.timelines.audit;
        $("audit-summary").innerHTML = `<div class="muted">${esc(name)}: ${esc(reason(err))}</div>`;
        return;
      }
      if (!S.ops || S.ops.name !== name) return;  // another run was chosen while this one loaded
      S.audit = audit;
    }
    renderAudit();
  }

  function renderAudit() {
    const A = S.audit, report = A.audit;
    if (!report) {
      $("audit-summary").innerHTML = `<div class="muted">audit.json이 없습니다. python -m fleet audit runs/${esc(A.name)}로 사후 검증하세요.</div>`;
      $("audit-expect").innerHTML = ""; $("findings").innerHTML = "";
    } else {
      const errors = Object.values(report.counts).reduce((n, c) => n + c.ERROR, 0);
      const rows = Object.keys(A.labels.checks).filter((k) => report.counts[k]).map((k) => {
        const c = report.counts[k];
        return `<tr><td>${esc(A.labels.checks[k])}</td><td class="r-OK">${c.OK}</td><td class="r-ABSTAINED">${c.ABSTAINED || ""}</td><td class="r-ERROR">${c.ERROR || ""}</td></tr>`;
      }).join("");
      $("audit-summary").innerHTML = `<div class="verdict-big ${report.passed ? "pass" : "fail"}">사후 검증 ${report.passed ? "통과" : "실패"} <span class="muted">(틀린 항목 ${errors})</span></div>
        <table><tr><th>검사</th><th>맞음</th><th>정당한 모름</th><th>틀림</th></tr>${rows}</table>`;
      const text = (v) => (Array.isArray(v) ? (v.length ? v.join(", ") : "없음") : String(v));
      const expect = report.expectations.map((x) => `<tr><td class="${x.ok ? "ok" : "bad"}">${x.ok ? "✓" : "✗"}</td><td class="item">${esc(x.item)}</td>`
        + `<td>${esc(text(x.expected))}</td><td>${x.ok ? `<span class="muted">같음</span>` : esc(text(x.actual))}</td></tr>`).join("");
      $("audit-expect").innerHTML = `<div class="verdict-big ${report.expected === false ? "fail" : "pass"}">기대 결과 ${report.expected == null ? "없음" : report.expected ? "일치" : "다름"}</div>
        <div class="muted">시나리오 파일의 [expect]: 사후 검증기만 읽음</div><table><tr><th></th><th>항목</th><th>기대</th><th>실제</th></tr>${expect}</table>`;
      renderFindings();
    }
    const injected = (A.hidden ? A.hidden.injected : []).map((f) => `<tr><td><b>${esc(f.fault)}</b></td><td>${esc(f.robot)}</td><td>${esc(f.skill)}${f.args && Object.keys(f.args).length ? " " + esc(JSON.stringify(f.args)) : ""}</td><td>${esc(f.nth)}번째 (${esc(f.trigger)})</td>`
      + `<td>${esc([f.report && `응답 ${f.report}`, f.effect && `효과 ${f.effect}`, f.link_cut && `링크 ${f.link_cut.after_s}초 뒤 ${f.link_cut.down_s}초 단절 (${f.link_cut.path})`,
        f.occlusion && `가림 ${f.occlusion.subjects.join(",")} / ${f.occlusion.sensors.join(",")} (${f.occlusion.until})`].filter(Boolean).join(" · "))}</td></tr>`).join("");
    $("faults").innerHTML = injected ? `<table><tr><th>장애</th><th>로봇</th><th>스킬</th><th>대상 실행</th><th>내용</th></tr>${injected}</table>` : `<div class="muted">주입한 장애 없음 (정상 실행)</div>`;
    drawAuditTimeline();
  }

  function renderFindings() {
    const A = S.audit;
    if (!A || !A.audit) return;
    const all = $("finding-filter").value === "all";
    const rows = A.audit.findings.filter((f) => all || f.result !== "OK").map((f) => `<tr${f.t != null ? ` data-t="${f.t}"` : ""}>`
      + `<td class="r-${esc(f.result)}">${esc(A.labels.results[f.result])}</td><td>${f.t != null ? f1(f.t) : ""}</td><td>${esc(f.robot || "")}</td>`
      + `<td>${esc(A.labels.checks[f.check] || f.check)}</td><td>${esc(f.what)}<div class="muted">${esc(f.claim)} → 실제 ${esc(f.truth)}</div>`
      + `${f.why ? `<div class="muted">${esc(f.why)}</div>` : ""}</td></tr>`).join("");
    $("findings").innerHTML = rows ? `<table><tr><th>결과</th><th>t</th><th>로봇</th><th>검사</th><th>대상 · 주장 → 실제 · 이유</th></tr>${rows}</table>`
      : `<div class="muted">정당한 모름도 틀림도 없습니다. 모든 항목을 보려면 "전체"를 고르세요.</div>`;
  }

  const HIDDEN_H = 64;

  function drawAuditTimeline() {
    const X = S.X, H = S.audit.hidden || { links: [], occlusions: [], teleop: [], faults: [], effects: [], drops: [] };
    const host = $("audit-timeline");
    host.innerHTML = `<div class="legend"><span><i style="background:#da3633"></i>실제 링크 단절 (로봇 링크)</span>
      <span><i style="background:#f0883e"></i>실제 단절 (셀 네트워크)</span><span><i style="border:1px dashed #ffa198"></i>상위 시스템이 판단한 DOWN</span>
      <span><i style="background:#6e7681"></i>가림</span><span><i style="background:#bc8cff"></i>원격 조작</span>
      <span><i style="background:#2ea043;width:3px"></i>세계 변경</span><span style="color:#f778ba">✱ 장애 적용</span>
      <span style="color:#d29922">◆ 정당한 모름</span><span style="color:#f85149">◆ 틀림</span></div><div id="audit-svg"></div>`;
    const height = X.robots.length * HIDDEN_H + AXIS_H;
    const tl = makeTimeline($("audit-svg"), height, Math.max(X.end, H.end || 0));
    X.robots.forEach((r, k) => hiddenLane(tl, r, H, k * HIDDEN_H));
    gridAndAxis(tl, height - AXIS_H);
    playhead(tl, height - AXIS_H);
    S.timelines.audit = tl;
  }

  function hiddenLane(tl, robot, H, y) {
    lane(tl, y, HIDDEN_H, robot, DOMAIN[S.X.domains[robot]] || "");
    const mine = (list) => list.filter((x) => x.robot === robot);
    const findings = S.audit.audit ? S.audit.audit.findings.filter((f) => f.robot === robot && f.result !== "OK" && f.t != null) : [];
    findings.forEach((f) => {
      const x = tl.x(f.t), cls = f.result === "ERROR" ? "escalate" : "unknown";
      tl.titled("path", { d: `M${x},${y + 4} L${x + 5},${y + 9} L${x},${y + 14} L${x - 5},${y + 9} Z`, class: `mk c-${cls}` },
        `${f1(f.t)} 사후 검증 ${S.audit.labels.results[f.result]}: ${f.what} — ${f.claim} → 실제 ${f.truth}. ${f.why}`);
    });
    mine(H.links).forEach((l) => bar(tl, l.down, l.up, y + 17, 8, l.path === "cell" ? "h-cell" : "h-link",
      `실제 단절 (${l.path === "cell" ? "셀 네트워크" : "로봇 링크"}) ${f1(l.down)}–${l.up == null ? "끝" : f1(l.up)} s`));
    const links = S.X.R[robot].links;
    links.forEach((l, k) => {
      if (l.state !== "DOWN") return;
      const up = links.slice(k + 1).find((x) => x.state === "UP");
      bar(tl, l.t, up ? up.t : null, y + 27, 7, "h-seen", `상위 시스템이 판단한 DOWN ${f1(l.t)}–${up ? f1(up.t) : "끝"} s (마지막 하트비트 ${f1(l.last_rx)} s)`);
    });
    mine(H.occlusions).forEach((o) => bar(tl, o.start, o.end, y + 37, 8, "h-occ", `가림 ${o.subjects.join(", ")} (${o.sensors.join(", ")}) ${f1(o.start)}–${o.end == null ? "끝" : f1(o.end)} s ${o.why || ""}`));
    mine(H.teleop).forEach((o) => bar(tl, o.start, o.end, y + 37, 8, "h-teleop", `원격 조작 ${o.ticket} ${f1(o.start)}–${o.end == null ? "…" : f1(o.end)} s ${o.status || ""}: `
      + (o.changes || []).map((c) => `${c.subject}.${c.field} ${show(c.from)}→${show(c.to)}`).join(", ")));
    mine(H.effects).forEach((e) => tl.titled("rect", { x: tl.x(e.t) - 1, y: y + 49, width: 2.5, height: 9, class: "h-effect" },
      `${f1(e.t)} ${e.cmd_id}: ` + (e.changes.length ? e.changes.map((c) => `${c.subject}.${c.field} ${show(c.from)}→${show(c.to)}`).join(", ") : "변경 없음")));
    mine(H.faults).forEach((f) => glyph(tl, tl.x(f.t), y + 59, "✱", "c-fault",
      `${f1(f.t)} 장애 ${f.fault} (${f.cmd_id} ${f.skill}): 응답 ${f.report || "-"}, 효과 ${f.effect || "-"}`));
    mine(H.drops).forEach((d) => glyph(tl, tl.x(d.t), y + 59, "×", "h-drop", `${f1(d.t)} 유실 ${d.message} ${d.cmd_id || ""}: ${d.why}`));
  }

  function glyph(tl, x, y, char, cls, title) {
    const n = tl.add("text", { x, y, class: cls, "text-anchor": "middle", "font-size": 14 }, char);
    n.appendChild(node("title", {}, title));
    return n;
  }

  // --- tabs, command buttons, controls ------------------------------------------------------------

  function switchTab(tab) {
    S.tab = tab;
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.getAttribute("data-tab") === tab));
    document.body.classList.toggle("audit-mode", tab === "audit");
    $("view-tag").className = tab === "audit" ? "view-audit" : "view-ops";
    $("view-tag").textContent = tab === "audit" ? "사후 검증 화면 · 실행기의 실제 상태 포함"
      : "운영 화면 · 상위 시스템의 관측과 판단";
    if (!S.ops) return;
    $("ops").hidden = tab !== "ops";
    $("audit").hidden = tab !== "audit";
    if (tab === "ops" && (!S.timelines.ops || S.timelines.ops.width !== Math.max(640, $("timeline").clientWidth))) drawOpsTimeline();
    if (tab === "audit") showAudit().catch(fail);
  }

  function showJob(title, status, output) {
    $("job").hidden = false;
    $("job-title").textContent = title;
    $("job-status").textContent = status;
    $("job-output").textContent = output || "";
  }

  async function runJob(kind) {
    const request = { command: kind };
    if (kind === "run") {
      request.scenario = $("run-select").value;
      const entry = S.entries.find((e) => e.name === request.scenario);
      if (!entry || !entry.scenario) { showJob(JOB_TITLE.run, "실행할 수 없음", `${request.scenario}: 시나리오 파일이 없는 실행 기록입니다`); return; }
    }
    document.querySelectorAll(".jobs button").forEach((b) => { b.disabled = true; });
    showJob(JOB_TITLE[kind], "실행 중…", "");
    try {
      const response = await fetch("api/jobs", { method: "POST", body: JSON.stringify(request),
        headers: { "Content-Type": "application/json", "X-Fleet-Console": "1" } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) { showJob(JOB_TITLE[kind], "거부됨", data.error || String(response.status)); return; }
      showJob("$ " + data.command, `종료 코드 ${data.exit == null ? "없음 (시간 초과)" : data.exit} · ${data.seconds}초`, data.output);
      if (kind !== "test") {
        await loadEntries();
        const name = kind === "run" ? request.scenario : (S.ops ? S.ops.name : null);
        if (name) await openRun(name, kind === "run" ? null : S.t);
      }
    } catch (err) {
      showJob(JOB_TITLE[kind], "실패", String(err));
    } finally {
      document.querySelectorAll(".jobs button").forEach((b) => { b.disabled = false; });
    }
  }

  function onKey(e) {
    const tag = document.activeElement ? document.activeElement.tagName : "";
    if (tag === "SELECT" || (tag === "INPUT" && document.activeElement.type !== "range" && document.activeElement.type !== "checkbox")) return;
    if (e.key === " ") { e.preventDefault(); if (S.playing) pause(); else play(); }
    else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault(); pause();
      setTime(S.t + (e.key === "ArrowRight" ? 1 : -1) * (e.shiftKey ? 1 : 0.1));
    } else if (e.key === "Home") { pause(); setTime(0); }
    else if (e.key === "End") { pause(); setTime(S.end); }
  }

  function bindControls() {
    $("play").onclick = () => (S.playing ? pause() : play());
    $("speed").onchange = (e) => setSpeed(parseFloat(e.target.value));
    $("scrub").oninput = (e) => { pause(); setTime(+e.target.value / 10); };
    $("run-select").onchange = (e) => {
      history.replaceState(null, "", "?run=" + encodeURIComponent(e.target.value));
      openRun(e.target.value, null).catch(fail);
    };
    document.querySelectorAll(".tabs button").forEach((b) => { b.onclick = () => switchTab(b.getAttribute("data-tab")); });
    document.querySelectorAll(".jobs button").forEach((b) => { b.onclick = () => runJob(b.getAttribute("data-job")); });
    $("job-close").onclick = () => { $("job").hidden = true; };
    $("error").onclick = clearError;
    $("follow").onchange = (e) => { S.follow = e.target.checked; if (S.follow) followSelect(); };
    $("notable").onchange = (e) => $("log").classList.toggle("notable-only", e.target.checked);
    $("log-filters").onchange = (e) => $("log").classList.toggle("hide-" + css(e.target.getAttribute("data-robot")), !e.target.checked);
    $("log").onclick = (e) => { const row = e.target.closest(".row"); if (row) select(+row.getAttribute("data-i"), true); };
    $("cards").onclick = (e) => {
      const hit = e.target.closest("[data-i]");
      if (hit && hit.getAttribute("data-i") !== "") select(+hit.getAttribute("data-i"), true);
    };
    $("finding-filter").onchange = renderFindings;
    $("findings").onclick = (e) => { const row = e.target.closest("tr[data-t]"); if (row) { pause(); setTime(parseFloat(row.getAttribute("data-t"))); } };
    document.addEventListener("keydown", onKey);
    let resize = null;
    window.addEventListener("resize", () => {
      clearTimeout(resize);
      resize = setTimeout(() => {
        if (!S.ops) return;
        if (S.tab === "ops") drawOpsTimeline(); else if (S.audit) drawAuditTimeline();
      }, 200);
    });
  }

  init().catch(fail);
})();
