const S = {
  labs: [], lab: null, hcieOnly: false, stepId: null, progress: { done: [] },
  built: false, ai: false, aiCloud: true, aiPrivacy: "secrets",
  aiProvider: "", aiProviderLabel: "云端 AI", aiModel: "", aiBaseUrl: "", aiProviders: [],
  hintLevel: 0, history: [], lastOutput: "", poll: null, busy: false,
  exam: { items: [] }, calibrated: false, streaming: false, streamController: null,
  selectSeq: 0, statusSeq: 0, buildTimer: null, genTimer: null, genSeq: 0
};

const $ = (s) => document.querySelector(s);
const el = (t, c, txt) => { const e = document.createElement(t); if (c) e.className = c; if (txt != null) e.textContent = txt; return e; };
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function setTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem("theme", t);
  window.NetworkPanel.redraw();
}
setTheme(localStorage.getItem("theme") || "apple");

async function api(path, body) {
  return window.enspJSON(path, body);
}

function toast(t) {
  const n = $("#toast");
  n.textContent = t; n.classList.add("on");
  clearTimeout(n._t); n._t = setTimeout(() => n.classList.remove("on"), 2600);
}

function syncAiStatus(r) {
  if (!r) return;
  S.ai = !!r.ai;
  S.aiCloud = r.aiCloud !== false;
  S.aiPrivacy = r.aiPrivacy || "secrets";
  S.aiProvider = r.aiProvider || S.aiProvider;
  S.aiProviderLabel = r.aiProviderLabel || S.aiProviderLabel;
  S.aiModel = r.aiModel ?? S.aiModel;
  S.aiBaseUrl = r.aiBaseUrl ?? S.aiBaseUrl;
  S.aiProviders = Array.isArray(r.aiProviders) ? r.aiProviders : S.aiProviders;
  const active = S.aiCloud ? S.ai : true;
  $("#aiDot").className = "dot " + (active ? "on" : "off");
  const privacy = { secrets: "标准脱敏", strict: "严格脱敏", off: "原样发送" }[S.aiPrivacy] || "";
  $("#aiState").textContent = !S.aiCloud
    ? "本地规则模式"
    : (S.ai ? `${S.aiProviderLabel} · ${S.aiModel} · ${privacy}` : "选择服务商并填写 API Key");
  $("#aiState").title = $("#aiState").textContent;
  const line = $("#privacyLine");
  if (line) {
    line.textContent = !S.aiCloud
      ? "本地规则模式 · 设备配置不会发送到云端"
      : S.aiPrivacy === "strict"
        ? "严格脱敏 · IP 已替换，自动代做和生成实验暂停"
        : S.aiPrivacy === "off"
          ? `原样发送 · 配置中的地址和标识会发送到 ${S.aiProviderLabel}`
          : "标准脱敏 · 密码、密钥和团体名不会发送到云端";
  }
}

function notice(html) {
  const n = $("#notice");
  if (!html) { n.classList.add("hidden"); n.innerHTML = ""; return; }
  n.innerHTML = html; n.classList.remove("hidden");
}

let clockTimer = null;

function pad2(n) { return String(n).padStart(2, "0"); }

function elapsed() {
  const attempt = S.progress?.attempt;
  if (S.lab?.mode === "timed") {
    if (!attempt) return "";
    const seconds = attempt.grade?.elapsed ?? Math.floor(Math.min(Date.now() / 1000, attempt.deadline) - attempt.started);
    return `${pad2(Math.floor(seconds / 60))}:${pad2(seconds % 60)}`;
  }
  if (!S.labStart) return "";
  const s = Math.floor((Date.now() - S.labStart) / 1000);
  return `${pad2(Math.floor(s / 60))}:${pad2(s % 60)}`;
}

function syShort(s) {
  const t = String(s).replace(/（[^）]*）/g, "").replace(/\([^)]*\)/g, " ");
  const lv = (t.match(/HCIA|HCIP|HCIE/) || [""])[0];
  const num = (t.match(/\b\d+(\.\d+)?\b/) || [""])[0];
  return (lv + (num ? " " + num : "")) || String(s).slice(0, 12);
}

function renderMeta() {
  const box = $("#labMeta");
  if (!box || !S.lab) return;
  const done = (S.progress && S.progress.done) || [];
  const idx = S.lab.steps.findIndex((s) => s.id === S.stepId) + 1;
  box.innerHTML = "";
  (S.lab.tags || []).slice(0, 3).forEach((t) => box.appendChild(el("span", "chip hi", t)));
  if (S.lab.level) box.appendChild(el("span", "chip", S.lab.level));
  const step = currentStep();
  if (S.lab.level === "HCIE" && step) box.appendChild(el("span", "m", `本步 ${step.checks} 项检查`));
  (S.lab.syllabus || []).filter(s => syShort(s) !== S.lab.level).slice(0, 2).forEach((s) => {
    const c = el("span", "chip sy", syShort(s));
    c.title = s;
    box.appendChild(c);
  });
  box.appendChild(el("span", "m", `第 ${idx || "-"}/${S.lab.steps.length} 步 · 已完成 ${done.length}`));
  const e = elapsed();
  if (e && !isTimed()) box.appendChild(el("span", "m mono", "⏱ " + e));
}

function startClock() {
  if (clockTimer) clearInterval(clockTimer);
  clockTimer = setInterval(() => { renderMeta(); updateCountdown(); }, 1000);
  renderMeta();
}

function isTimed() { return S.lab?.mode === "timed"; }

const compactLayout = matchMedia("(max-width: 1000px)");
function placeExamSheet() {
  const container = compactLayout.matches ? $("#compactExam") : $(".ai");
  container.appendChild($("#examGuide"));
}
compactLayout.addEventListener("change", placeExamSheet);
placeExamSheet();

function updateCountdown() {
  const attempt = S.progress?.attempt;
  if (!isTimed() || !attempt || attempt.grade) return;
  const seconds = Math.max(0, Math.ceil(attempt.deadline - Date.now() / 1000));
  const clock = $("#examTime");
  clock.textContent = `${pad2(Math.floor(seconds / 3600))}:${pad2(Math.floor(seconds / 60) % 60)}:${pad2(seconds % 60)}`;
  clock.classList.toggle("urgent", seconds < 300);
  if (!seconds) {
    $("#btnCheck").disabled = true;
    if (!S.submitting && !S.autoSubmitted) {
      S.autoSubmitted = true;
      doGrade(true);
    }
  }
}

function renderTraining() {
  const lab = S.lab, timed = isTimed();
  const attempt = S.progress?.attempt, result = attempt?.grade;
  const fault = lab.mode === "troubleshoot" && lab.verify_baseline;
  document.body.classList.toggle("timed", timed);
  $("#training").classList.toggle("hidden", !lab.modes && !timed && !fault);
  $("#examGuide").classList.toggle("hidden", !timed);
  $("#modeSwitch").classList.toggle("hidden", !lab.modes);
  $("#modeSwitch").querySelectorAll("button").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.mode === lab.mode));
    button.onclick = () => {
      if (lab.modes && button.dataset.mode !== lab.mode) selectLab(lab.modes[button.dataset.mode]);
    };
  });
  $("#btnGrade").textContent = timed && result ? "查看成绩" : "交卷";
  $("#btnBuild").textContent = timed && result ? "重新搭建" : "一键搭建";
  $("#btnBuild").disabled = !!(S.preparing || (timed && attempt && !result));
  $("#btnReset").disabled = $("#btnBuild").disabled;
  $("#btnApply").disabled = !!(fault && !S.injected);
  $("#btnGrade").disabled = !!((timed && !attempt) || S.submitting || (fault && !S.injected));
  $("#btnCheck").disabled = !!((timed && (!attempt || result)) || (fault && !S.injected));
  $("#beginAttempt").classList.toggle("hidden", !timed || !!attempt);
  $("#setupFault").classList.toggle("hidden", !fault || S.injected);
  $("#setupFault").disabled = !!S.preparing;
  $("#setupFault").textContent = S.preparing ? "正在布置…" : "布置故障";
  $("#examTime").textContent = "";
  $("#examTime").classList.remove("urgent");
  if (!lab.modes && !timed && !fault) return;
  const note = $("#trainingNote");
  $("#trainingScore").textContent = `${lab.steps.length} 项任务 · ${lab.minutes} 分钟 · 100 分`;
  if (timed) {
    note.textContent = result ? `${result.expired ? '时间已到' : '已交卷'}，本次得分 ${result.score} 分。重新搭建可再考一次。` :
      !attempt ? "先一键搭建并启动设备。点击「开始考试」后计时，模拟考期间暂停提示、答案和代做。" :
      "请逐步检查。每步按限时内最后一次完成的检查计分，未检查的步骤得 0 分。切换页面后继续计时。";
    updateCountdown();
  } else if (fault) {
    note.textContent = S.preparing ? "正在下发基础配置并验证两条专线，连通后自动布置故障。请等待设备完成收敛。" :
      S.injected ? "三个故障已布置。按现象排查，完成后检查六台终端和原有业务。" :
      "请一键搭建并启动全部设备。控制台上线后自动布置三个故障，刷新页面后可点击「布置故障」继续。";
  } else {
    note.textContent = lab.intro;
  }
}

async function beginAttempt() {
  if (!isTimed() || S.progress.attempt || S.busy) return;
  const seq = S.selectSeq;
  $("#beginAttempt").disabled = true;
  const r = await api(`/api/lab/${S.lab.id}/begin`, {});
  $("#beginAttempt").disabled = false;
  if (seq !== S.selectSeq) return;
  if (!r.ok) return toast(r.error || "未能开始考试");
  S.progress = r.progress;
  renderTraining(); renderStepper(); renderMeta();
}

async function prepareFault() {
  if (S.preparing || S.injected || S.lab?.mode !== "troubleshoot") return;
  const seq = S.selectSeq;
  if (S.lab.verify_baseline) {
    const st = await refreshStatus();
    if (seq !== S.selectSeq || S.preparing || S.injected) return;
    if (!st?.built || st.up !== st.total) return toast("请先搭建并启动所有设备");
  }
  S.preparing = true;
  renderTraining();
  const r = await api(`/api/lab/${S.lab.id}/inject`, {});
  if (seq !== S.selectSeq) return;
  S.preparing = false;
  S.injected = !!r.ok;
  renderTraining();
  if (!r.ok && S.lab.verify_baseline) {
    const failed = (r.report || []).filter(item => !item.ok && !item.pass).map(item => item.dev);
    $("#trainingNote").textContent = [r.error, [...new Set(failed)].join("、"), "可点击「布置故障」重试。"].filter(Boolean).join(" ");
  }
  toast(r.ok ? "环境已布置好，按现象开始排查" : (r.error || "故障注入没成功"));
}

function currentStep() {  if (!S.lab) return null;
  return S.lab.steps.find((s) => s.id === S.stepId) || null;
}

function isCurrentStep(labId, stepId, selectSeq) {
  return !!S.lab && S.lab.id === labId && S.stepId === stepId &&
    (selectSeq == null || S.selectSeq === selectSeq);
}

async function boot() {
  const r = await api("/api/labs");
  S.labs = r.labs || []; S.calibrated = !!r.calibrated;
  syncAiStatus(r);
  const params = new URLSearchParams(location.search);
  S.hcieOnly = params.get("track") === "hcie" && S.labs.some(l => l.level === "HCIE");
  if (S.hcieOnly) toggleLabs(false);
  renderLabs();
  loadExam();
  loadKbSide();
  const wanted = params.get("lab") || localStorage.getItem("lab");
  const choices = visibleLabs();
  const supported = choices.some(l => l.id === wanted || Object.values(l.modes || {}).includes(wanted));
  if (choices.length) selectLab(supported ? wanted : choices[0].id);
  loadEnvironment(true);
}

async function loadKbSide() {
  const r = await api("/api/kb");
  if (!r.ok) return;
  S.kbCats = r.cats || [];
  const c = $("#kbCount");
  if (c) c.textContent = (r.items || []).length;
  renderKbSide();
}

function toggleSec(secSel, boxSel, key, force) {
  const sec = $(secSel), list = $(boxSel);
  if (!sec || !list) return;
  const closed = force !== undefined ? force : !sec.classList.contains("closed");
  sec.classList.toggle("closed", closed);
  list.classList.toggle("hidden", closed);
  localStorage.setItem(key, closed ? "1" : "");
}

function toggleLabs(force) {
  toggleSec("#secLabs", "#labList", "labsClosed", force);
}

function visibleLabs() {
  return S.hcieOnly ? S.labs.filter(l => l.level === "HCIE") : S.labs;
}

function filterLabs(hcieOnly) {
  S.hcieOnly = hcieOnly;
  const url = new URL(location.href);
  if (hcieOnly) url.searchParams.set("track", "hcie");
  else url.searchParams.delete("track");
  url.searchParams.delete("lab");
  history.replaceState(null, "", url);
  renderLabs();
  if (hcieOnly && S.lab?.level !== "HCIE" && visibleLabs().length) selectLab(visibleLabs()[0].id);
}

function renderLabs() {
  const box = $("#labList");
  box.innerHTML = "";
  box.classList.toggle("hcie-list", S.hcieOnly);
  const labs = visibleLabs();
  $("#labsAll").setAttribute("aria-pressed", String(!S.hcieOnly));
  $("#labsHcie").setAttribute("aria-pressed", String(S.hcieOnly));
  const cnt = $("#labCount");
  if (cnt) cnt.textContent = labs.length;
  labs.forEach((l) => {
    const selected = (S.lab?.modes?.practice || S.lab?.id) === l.id;
    const d = el("div", "lab" + (selected ? " on" : ""));
    const pick = el("button", "lab-pick");
    pick.setAttribute("aria-pressed", String(selected));
    pick.title = l.subtitle;
    pick.onclick = () => selectLab(l.id);
    const b = el("b", null, l.title);
    if (l.source === "ai") b.appendChild(el("span", "tag", "AI"));
    if (l.source === "user") b.appendChild(el("span", "tag", "自定义"));
    if (l.sandbox) b.appendChild(el("span", "tag", "沙箱"));
    pick.appendChild(b);
    pick.appendChild(el("span", "lab-summary", l.subtitle));
    const m = el("div", "meta");
    if (!S.hcieOnly) m.appendChild(el("i", "lv " + l.level, l.level));
    m.appendChild(el("span", null, l.steps + " 步"));
    m.appendChild(el("span", null, "约 " + l.minutes + " 分钟"));
    if (l.verified) m.appendChild(el("span", "tag ok", "已试跑"));
    pick.appendChild(m);
    d.appendChild(pick);
    if (l.source === "ai" || l.source === "user" || l.sandbox) {
      const x = el("button", "del", "×");
      x.title = "删掉这个实验";
      x.setAttribute("aria-label", "删除" + l.title);
      x.onclick = (e) => delLab(l.id, e);
      d.appendChild(x);
    }
    box.appendChild(d);
  });
  const cur = box.querySelector(".lab.on");
  if (cur) cur.scrollIntoView({ block: "nearest" });
}

async function refreshLabs() {
  const r = await api("/api/labs");
  if (!r.ok) return toast(r.error || "实验列表加载失败");
  S.labs = r.labs || [];
  syncAiStatus(r);
  renderLabs();
}

async function delLab(id, ev) {
  ev.stopPropagation();
  if (!confirm("删掉这个实验？生成的拓扑和进度会一起清掉。")) return;
  const r = await api("/api/lab/" + id + "/delete", {});
  if (!r.ok) return toast(r.error || "删除失败");
  const wasCurrent = S.lab && S.lab.id === id;
  if (wasCurrent) {
    S.lab = null;
    S.selectSeq += 1;
    S.statusSeq += 1;
    if (S.buildTimer) { clearTimeout(S.buildTimer); S.buildTimer = null; }
  }
  await refreshLabs();
  if (wasCurrent) {
    if (S.labs.length) await selectLab((visibleLabs()[0] || S.labs[0]).id);
    else {
      $("#stepCard").classList.add("hidden");
      $("#empty").classList.remove("hidden");
      $("#labTitle").textContent = "选一个实验开始";
      $("#labSub").textContent = "左边挑一个，然后点右上角「一键搭建」";
      window.NetworkPanel.open(null);
      renderLabs();
    }
  }
  toast("已删除");
}

async function selectLab(id) {
  if (S.streaming) stopStream();
  stopPoll();
  if (S.buildTimer) { clearTimeout(S.buildTimer); S.buildTimer = null; }
  const seq = ++S.selectSeq;
  const r = await api("/api/lab/" + id);
  if (seq !== S.selectSeq) return;
  if (!r.ok) return toast(r.error || "加载失败");
  S.lab = r.lab;
  S.submitting = S.autoSubmitted = S.preparing = false;
  if (S.lab.level !== "HCIE") S.hcieOnly = false;
  S.progress = r.progress || { done: [] };
  S.built = false;
  const first = S.lab.steps.find((s) => !S.progress.done.includes(s.id)) || S.lab.steps[0];
  S.stepId = first.id;
  S.hintLevel = 0;
  S.lastOutput = "";
  S.history = [];
  S.injected = false;
  window.NetworkPanel.open(S.lab);
  S.labStart = Date.now();
  startClock();
  notice(null);
  $("#labTitle").textContent = S.lab.title;
  $("#labSub").textContent = S.lab.subtitle;
  localStorage.setItem("lab", id);
  const url = new URL(location.href);
  if (!S.hcieOnly && url.searchParams.get("track") === "hcie") url.searchParams.delete("track");
  if (S.hcieOnly || url.searchParams.has("lab")) url.searchParams.set("lab", id);
  if (url.href !== location.href) history.replaceState(null, "", url);
  $("#empty").classList.add("hidden");
  $("#stepCard").classList.remove("hidden");
  const sandbox = !!S.lab.sandbox || S.lab.mode === "sandbox";
  $("#stepCard").classList.toggle("sandbox-card", sandbox);
  $("#btnGrade").classList.toggle("hidden", sandbox);
  renderLabs(); renderTraining(); showStep(S.stepId);
  if (sandbox) {
    notice("自由拓扑沙箱不计分。先一键搭建，启动设备后用「Web 终端」配置，或用「快照」保存状态。");
  }
  refreshStatus();
}

function renderStepper() {
  const box = $("#stepper");
  const sheet = $("#examSheet");
  sheet.replaceChildren();
  box.innerHTML = "";
  if (!S.lab) return;
  S.lab.steps.forEach((s, i) => {
    const d = el("button", "st");
    const done = S.progress.done.includes(s.id);
    if (done) d.classList.add("done");
    if (s.id === S.stepId) {
      d.classList.add("on");
      d.setAttribute("aria-current", "step");
    }
    d.appendChild(el("i", null, done ? "" : String(i + 1).padStart(2, "0")));
    d.appendChild(el("b", null, s.title));
    if (s.points) d.appendChild(el("small", null, s.points + " 分"));
    d.onclick = () => showStep(s.id);
    box.appendChild(d);
    if (isTimed()) {
      const checked = S.progress.attempt?.results[s.id];
      const card = el("button", checked ? (checked.ok ? "passed" : "failed") : "");
      card.append(el("span", null, pad2(i + 1)), el("span", null, s.title),
        el("small", null, checked ? (checked.ok ? "通过" : "未通过") : "未检查"));
      if (s.id === S.stepId) card.setAttribute("aria-current", "step");
      card.onclick = () => {
        $("#compactExam").open = false;
        showStep(s.id);
        $("#stepCard").scrollIntoView({block: "nearest"});
      };
      sheet.appendChild(card);
    }
  });
  if (isTimed()) {
    const checked = Object.keys(S.progress.attempt?.results || {}).length;
    $("#compactExam summary").textContent = `模拟考答题卡 · 已检查 ${checked}/${S.lab.steps.length}`;
    $("#examSummary").textContent = `已检查 ${checked}/${S.lab.steps.length} · 通过 ${S.progress.done.length} · 未检查 ${S.lab.steps.length - checked}`;
  }
  const p = S.lab.steps.length ? S.progress.done.length / S.lab.steps.length : 0;
  $("#bar").style.width = Math.round(p * 100) + "%";
}

function showStep(id) {
  S.stepId = id; S.hintLevel = 0;
  const s = currentStep();
  if (!s) return;
  const idx = S.lab.steps.findIndex((x) => x.id === id);
  $("#stepNo").textContent = String(idx + 1).padStart(2, "0");
  $("#stepTitle").textContent = s.title;
  window.NetworkPanel.step(s);
  $("#stepBrief").textContent = s.brief;
  $("#stepWhy").textContent = s.why || "";
  $("#hintBox").classList.add("hidden");
  $("#output").classList.add("hidden");
  $("#output").innerHTML = "";
  $("#btnHint").textContent = "给我提示";
  const sym = $("#symptom");
  if (sym) {
    sym.classList.toggle("checkpoint", !!s.transient);
    if (s.transient && !S.progress.done.includes(s.id)) {
      sym.textContent = "请在进入下一步前点击「检查这一步」。交卷时会读取本次搭建的通过记录。";
      sym.classList.remove("hidden");
    } else if (S.lab.mode === "troubleshoot" && S.lab.symptom) {
      sym.textContent = S.lab.symptom;
      sym.classList.remove("hidden");
    } else {
      sym.classList.add("hidden");
    }
  }
  renderStepper();
  renderMeta();
}

function renderDevices(st) {
  window.NetworkPanel.status(st);
}

window.NetworkPanel.refresh = refreshStatus;
// The four-second status interval is background observation, not a modal
// operation. Monitoring may share it; configuration actions still block it.
window.NetworkPanel.busy = () => S.busy;

async function refreshStatus() {
  if (!S.lab) return null;
  const labId = S.lab.id;
  const seq = ++S.statusSeq;
  const st = await api("/api/lab/" + labId + "/status");
  if (seq !== S.statusSeq || !S.lab || S.lab.id !== labId) return null;
  if (!st.ok) {
    renderDevices(st);
    return null;
  }
  S.built = !!st.built;
  if (S.lab.mode === "troubleshoot" && S.injected !== !!st.injected) {
    S.injected = !!st.injected;
    renderTraining();
  }
  renderDevices(st);
  if (st.built && st.total && st.up === st.total) notice(null);
  return st;
}

function startPoll() {
  stopPoll();
  const labId = S.lab && S.lab.id;
  if (!labId) return;
  let tick = 0;
  S.poll = setInterval(async () => {
    if (!S.lab || S.lab.id !== labId) return stopPoll();
    tick++;
    const st = await refreshStatus();
    if (!st || !S.lab || S.lab.id !== labId) {
      if (tick > 60) stopPoll();
      return;
    }
    if (st.total && st.up === st.total) {
      stopPoll();
      if (S.lab.mode === "troubleshoot" && !S.injected) {
        prepareFault();
      } else {
        toast("设备都起来了，开始第一步吧");
      }
    }
    if (tick > 60) stopPoll();
  }, 4000);
}

function stopPoll() { if (S.poll) { clearInterval(S.poll); S.poll = null; } }

async function doBuild() {
  if (!S.lab || S.busy || S.preparing) return;
  const labId = S.lab.id;
  const selectSeq = S.selectSeq;
  S.busy = true; $("#btnBuild").disabled = true;
  toast("正在生成拓扑…");
  const r = await api("/api/lab/" + labId + "/build", {});
  S.busy = false; $("#btnBuild").disabled = false;
  if (!r.ok) return toast(r.error || "生成失败");
  if (!S.lab || S.lab.id !== labId || S.selectSeq !== selectSeq) {
    refreshLabs();
    return toast("拓扑已搭建，但当前已切换实验");
  }
  if (r.lab) {
    S.lab = r.lab;
    window.NetworkPanel.open(S.lab);
    if (r.progress) S.progress = r.progress;
    const ids = new Set(S.lab.steps.map((s) => s.id));
    S.progress.done = (S.progress.done || []).filter((id) => ids.has(id));
    const first = S.lab.steps.find((s) => !S.progress.done.includes(s.id)) || S.lab.steps[0];
    S.stepId = first.id;
    S.hintLevel = 0;
    S.lastOutput = "";
    S.history = [];
    S.injected = false;
    S.autoSubmitted = false;
    renderTraining();
    $("#labTitle").textContent = S.lab.title;
    $("#labSub").textContent = S.lab.subtitle;
    renderStepper();
    showStep(S.stepId);
    renderMeta();
  }
  const busyHint = (r.busy_ports || []).length
    ? `<br>注意：${r.busy_ports.join("、")} 这些端口还被上一次的设备占着，这次的 console 口已经帮你顺延到 ${r.busy_ports[r.busy_ports.length - 1] + 1} 开始。`
    : "";
  if (r.opened) {
    if (S.calibrated) {
      notice("拓扑已经生成，正在自动去点「启动」。如果设备没起来，回 eNSP 手动点一下，再点下面的「校准启动按钮」重新记一次位置。" + busyHint);
    } else {
      notice("拓扑已经生成，eNSP 正在打开。在 eNSP 里点工具栏的 <b>启动</b>（或全选设备后右键启动），设备起来后上面的灯会变绿。<br>嫌每次都要点，就先用一次「校准启动按钮」，之后自动点。" + busyHint);
    }
  } else {
    const p = String(r.topo).replace(/</g, "&lt;");
    notice(`拓扑已生成：<code>${p}</code><br>eNSP 没有自动打开，用 eNSP 的 <b>文件 → 打开</b> 选它就行。右键这个 .topo 关联一次 eNSP，以后就能自动打开了。` + busyHint);
  }
  ++S.statusSeq;
  renderDevices({ built: true, built_at: r.built_at, devices: r.devices, up: 0, total: r.devices.filter(d => d.port).length });
  if (r.opened && S.calibrated) {
    if (S.buildTimer) clearTimeout(S.buildTimer);
    S.buildTimer = setTimeout(() => {
      S.buildTimer = null;
      api(`/api/lab/${labId}/start`, { click: true, wait: false }).then((s) => {
        if (!s.ok) toast(s.error || "自动点启动没成功，手动点一下");
      });
    }, 3500);
  }
  startPoll();
}

function renderCheck(r) {
  const box = $("#output");
  window.NetworkPanel.checks(r.results || []);
  box.innerHTML = "";
  box.classList.remove("hidden");
  (r.results || []).forEach((x) => {
    const row = el("div", "res " + (x.pass ? "pass" : "fail"));
    row.appendChild(el("i", "ic", x.pass ? "✓" : "✗"));
    const body = el("div");
    const t = el("div");
    t.appendChild(el("b", null, x.dev));
    t.appendChild(el("code", null, x.cmd));
    body.appendChild(t);
    if (x.message) body.appendChild(el("div", "why", x.message));
    if (x.output) body.appendChild(el("pre", "raw", x.output));
    row.appendChild(body);
    box.appendChild(row);
  });
  if (r.error) box.appendChild(el("div", "why", r.error));
  S.lastOutput = (r.results || []).map((x) => `【${x.dev}】${x.cmd}\n${x.output || x.message || ""}`).join("\n\n");
}

function renderDiff(d, prepend) {
  if (!d || !d.ok) return;
  const wrap = el("div", "diff-box");
  (d.reports || []).forEach((rep) => {
    if (!rep.ok) {
      wrap.appendChild(el("div", "diff-dev", rep.dev + "：" + (rep.error || "读不到")));
      return;
    }
    wrap.appendChild(el("div", "diff-dev", `${rep.dev}　对上 ${rep.hit}/${rep.total} 条`));
    if (!rep.missing.length && !rep.extra.length) {
      wrap.appendChild(el("div", "diff-ok", "和标准配置一致"));
    }
    (rep.missing || []).slice(0, 8).forEach((m) => wrap.appendChild(el("div", "diff-miss", "缺　" + m)));
    if ((rep.missing || []).length > 8) {
      wrap.appendChild(el("div", "diff-miss", `……还有 ${rep.missing.length - 8} 条`));
    }
    (rep.extra || []).slice(0, 5).forEach((m) => wrap.appendChild(el("div", "diff-extra", "多　" + m)));
  });
  const box = $("#output");
  box.classList.remove("hidden");
  if (prepend) box.insertBefore(wrap, box.firstChild);
  else box.appendChild(wrap);
}

async function doDiff() {
  const s = currentStep();
  if (!s || S.busy) return;
  const labId = S.lab.id;
  const stepId = s.id;
  const selectSeq = S.selectSeq;
  const r = await api(`/api/lab/${labId}/step/${stepId}/diff`, {});
  if (!isCurrentStep(labId, stepId, selectSeq)) return;
  const box = $("#output");
  box.classList.remove("hidden");
  box.innerHTML = "";
  if (!r.ok) {
    box.appendChild(el("div", "why", r.error || "比对失败"));
    return;
  }
  renderDiff(r);
}

async function doCheck() {
  const s = currentStep(); if (!s || S.busy || $("#btnCheck").disabled) return;
  const labId = S.lab.id;
  const stepId = s.id;
  const selectSeq = S.selectSeq;
  S.busy = true; $("#btnCheck").disabled = true;
  const r = await api(`/api/lab/${labId}/step/${stepId}/check`, {});
  S.busy = false; $("#btnCheck").disabled = false;
  if (S.selectSeq === selectSeq && r.progress && !S.progress.attempt?.grade) {
    S.progress = r.progress;
    renderStepper(); renderMeta();
  }
  if (isTimed() || S.lab?.verify_baseline) renderTraining();
  if (!isCurrentStep(labId, stepId, selectSeq)) return;
  if (r.error) { window.NetworkPanel.checks([]); toast(r.error); return; }
  renderCheck(r);
  if (!r.ok && !isTimed() && S.lab.mode !== "troubleshoot") {
    api(`/api/lab/${labId}/step/${stepId}/diff`, {}).then((d) => {
      if (isCurrentStep(labId, stepId, selectSeq)) renderDiff(d, true);
    }).catch(() => {});
  }
  if (r.ok) {
    if (!S.progress.done.includes(s.id)) S.progress.done.push(s.id);
    if (s.transient) $("#symptom").classList.add("hidden");
    renderStepper();
    renderMeta();
    const next = S.lab.steps.find((x) => !S.progress.done.includes(x.id));
    const bar = el("div", "next-bar");
    const left = el("div");
    left.appendChild(el("div", "ok-line", "这一步的检查点全部通过"));
    if (next) left.appendChild(el("div", "next-hint", "下一步：" + next.title));
    bar.appendChild(left);
    if (next) {
      const b = el("button", "btn primary", "进入下一步 →");
      b.onclick = () => showStep(next.id);
      bar.appendChild(b);
    } else {
      const b = el("button", "btn primary", "做完了，去交卷");
      b.onclick = () => doGrade();
      bar.appendChild(b);
    }
    $("#output").appendChild(bar);
    toast("这一步过了，点右边的按钮进下一步");
  }
}

async function doHint() {
  const s = currentStep(); if (!s) return;
  const labId = S.lab.id;
  const stepId = s.id;
  const selectSeq = S.selectSeq;
  const total = typeof s.hintTotal === "number" ? s.hintTotal : 3;
  if (!total) return toast("这一步没有提示");
  if (S.hintLevel >= total) return;
  S.hintLevel = Math.min(3, S.hintLevel + 1);
  const r = await api(`/api/lab/${labId}/step/${stepId}/hint`, { level: S.hintLevel });
  if (!isCurrentStep(labId, stepId, selectSeq)) return;
  const box = $("#hintBox");
  box.classList.remove("hidden");
  box.innerHTML = "";
  if (!r.hint) {
    box.appendChild(document.createTextNode(r.note || "这一步没有更多提示了。"));
    return;
  }
  box.appendChild(el("span", "lv", ["提示 1 · 方向", "提示 2 · 思路", "提示 3 · 完整命令"][r.level - 1] || "提示"));
  box.appendChild(document.createTextNode(r.hint));
  if (r.level >= (r.total || total)) $("#btnHint").textContent = "没有更多提示";
}

async function doDiagnose() {
  const s = currentStep();
  if (!s || S.busy) return;
  const labId = S.lab.id;
  const stepId = s.id;
  const selectSeq = S.selectSeq;
  const btn = $("#btnDiag");
  const old = btn.textContent;
  S.busy = true; btn.disabled = true; btn.textContent = "正在读设备配置…";
  const r = await api(`/api/lab/${labId}/step/${stepId}/diagnose`, {});
  S.busy = false; btn.disabled = false; btn.textContent = old;
  if (!isCurrentStep(labId, stepId, selectSeq)) return;
  const box = $("#output");
  box.classList.remove("hidden");
  box.innerHTML = "";
  if (!r.ok) {
    box.appendChild(el("div", "why", r.error || "诊断失败"));
    return;
  }
  box.appendChild(el("div", "why", "读到了 " + (r.read || []).join("、") + " 的当前配置"));
  box.appendChild(el("div", "diag", r.content));
}

async function doAnswer() {
  const s = currentStep(); if (!s) return;
  const labId = S.lab.id;
  const stepId = s.id;
  const selectSeq = S.selectSeq;
  const r = await api(`/api/lab/${labId}/step/${stepId}/answer`, {});
  if (!isCurrentStep(labId, stepId, selectSeq)) return;
  const box = $("#output");
  box.classList.remove("hidden");
  box.innerHTML = "";
  const head = el("div", "why", "答案在这，建议先自己敲一遍再看。抄进去也点「检查」，检查是通过配置回读判断的，不是看你抄没抄。");
  box.appendChild(head);
  Object.entries(r.answer || {}).forEach(([dev, cmds]) => {
    const row = el("div", "ans-block");
    const hd = el("div", "ans-head");
    hd.appendChild(el("b", null, dev));
    const cp = el("button", "mini", "复制");
    cp.onclick = async () => {
      try {
        await navigator.clipboard.writeText(cmds.join("\n"));
        toast(dev + " 的命令已复制，粘到设备窗口里就行");
      } catch (e) {
        toast("复制失败，手动选中吧");
      }
    };
    hd.appendChild(cp);
    row.appendChild(hd);
    row.appendChild(el("pre", "ans", cmds.join("\n")));
    box.appendChild(row);
  });
}

async function exportReport() {
  if (!S.lab) return;
  const done = (S.progress && S.progress.done) || [];
  let topo = "";
  try {
    const response = await window.enspFetch(`/api/lab/${S.lab.id}/mermaid`);
    if (response.ok) topo = await response.text();
  } catch (e) {}
  const lines = [
    `# ${S.lab.title}`,
    "",
    S.lab.subtitle || "",
    "",
    `- 难度：${S.lab.level || "-"}`,
    `- 知识点：${(S.lab.tags || []).join(" / ") || "-"}`,
    `- 进度：${done.length}/${S.lab.steps.length} 步`,
    `- 用时：${elapsed() || "-"}`,
    `- 导出时间：${new Date().toLocaleString("zh-CN")}`,
    "",
    "## 拓扑",
    "",
    "```mermaid",
    topo.trim(),
    "```",
    "",
    "## 步骤",
    "",
  ];
  S.lab.steps.forEach((s, i) => {
    lines.push(`### ${i + 1}. ${s.title} ${done.includes(s.id) ? "（已完成）" : ""}`);
    lines.push("");
    lines.push(s.brief || "");
    if (s.why) { lines.push(""); lines.push(`> ${s.why}`); }
    lines.push("");
  });
  const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${S.lab.title}-实验报告.md`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  toast("实验报告已下载");
}

async function doApply() {  const s = currentStep(); if (!s || S.busy) return;
  if (!confirm("让 AI 看着设备当前状态来配这一步（没配 Key 时按标准配置刷入）。\n注意：用了代做，这一步交卷将计 0 分。确定？")) return;
  const labId = S.lab.id;
  const stepId = s.id;
  const selectSeq = S.selectSeq;
  S.busy = true; $("#btnApply").disabled = true;
  const r = await api(`/api/lab/${labId}/step/${stepId}/apply`, { mode: "ai" });
  S.busy = false; $("#btnApply").disabled = false;
  if (!isCurrentStep(labId, stepId, selectSeq)) return;
  if (r.error) return toast(r.error);
  const box = $("#output");
  box.classList.remove("hidden");
  box.innerHTML = "";
  box.appendChild(el("div", "why", r.read_only ? "已执行本步的查询和连通性测试。" :
    r.ai ? "AI 已根据设备当前状态生成并执行命令。" : "已按标准配置下发命令。"));
  (r.report || []).forEach((x) => {
    const row = el("div", "res " + (x.ok ? "pass" : "fail"));
    row.appendChild(el("i", "ic", x.ok ? "✓" : "✗"));
    const bd = el("div");
    bd.appendChild(el("b", null, x.dev));
    (x.cmds || []).slice(0, 12).forEach((c) => bd.appendChild(el("code", null, c)));
    if (x.message) bd.appendChild(el("div", "why", x.message));
    row.appendChild(bd);
    box.appendChild(row);
  });
  if (r.diff) renderDiff(r.diff);
  const bad = (r.report || []).filter((x) => !x.ok);
  if (bad.length) toast(bad.map((b) => b.dev + "：" + b.message).join("；").slice(0, 120));
  else toast(r.read_only ? "查询完成，正在检查" : "已经刷进去了，正在检查");
  setTimeout(() => {
    if (isCurrentStep(labId, stepId, selectSeq)) doCheck();
  }, 1800);
}

function pushMsg(role, text) {
  const box = $("#chat");
  const m = el("div", "msg " + role, text);
  box.appendChild(m);
  box.scrollTop = box.scrollHeight;
  return m;
}

function stopStream() {
  if (S.streamController) S.streamController.abort();
}

async function send(text) {
  if (S.streaming || isTimed()) return;
  const q = (text || $("#input").value || "").trim();
  if (!q) return;
  if (S.aiCloud && !S.ai) {
    const ok = await setupKey();
    if (!ok || (S.aiCloud && !S.ai)) return;
  }
  $("#input").value = "";
  pushMsg("me", q);
  const wait = pushMsg("bot", "");
  wait.classList.add("streaming");
  const btn = $("#btnSend");
  S.streaming = true;
  S.streamController = new AbortController();
  btn.textContent = "停止";
  let content = "";
  let streamError = "";
  try {
    const response = await window.enspFetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        lab_id: S.lab ? S.lab.id : "",
        step_id: S.stepId,
        question: q,
        last_output: S.lastOutput,
        history: S.history.slice(-6)
      }),
      signal: S.streamController.signal
    });
    const kind = response.headers.get("Content-Type") || "";
    if (kind.includes("application/json")) {
      const data = await response.json();
      if (!data.ok) throw new Error(data.error || "调用失败");
      content = data.content || "";
      wait.textContent = content;
    } else {
      if (!response.ok || !response.body) throw new Error(`请求失败（HTTP ${response.status}）`);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      const consume = (block) => {
        let event = "message";
        const data = [];
        block.split("\n").forEach((line) => {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) data.push(line.slice(5).trim());
        });
        if (!data.length) return;
        let payload = {};
        try { payload = JSON.parse(data.join("\n")); } catch (e) { return; }
        if (event === "delta" && payload.text) {
          content += payload.text;
          wait.textContent = content;
          $("#chat").scrollTop = $("#chat").scrollHeight;
        } else if (event === "error") {
          streamError = payload.error || "流式调用失败";
        }
      };
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          consume(block);
        }
      }
      if (buffer.trim()) consume(buffer);
      if (streamError) throw new Error(streamError);
      if (!content) throw new Error("服务没有返回内容");
    }
    S.history.push({ role: "user", content: q }, { role: "assistant", content });
  } catch (e) {
    if (e.name === "AbortError") {
      content += content ? "\n\n[已停止]" : "已停止";
      wait.textContent = content;
    } else {
      wait.className = "msg err";
      wait.textContent = e.message || "调用失败";
    }
  } finally {
    S.streaming = false;
    S.streamController = null;
    btn.textContent = "发送";
    wait.classList.remove("streaming");
    $("#chat").scrollTop = $("#chat").scrollHeight;
  }
}

let pendingLabId = null;

function openGen() {
  S.genSeq += 1;
  if (S.genTimer) { clearInterval(S.genTimer); S.genTimer = null; }
  $("#genModal").classList.remove("hidden");
  $("#genForm").classList.remove("hidden");
  $("#genLoading").classList.add("hidden");
  $("#genResult").classList.add("hidden");
  $("#genRun").classList.add("hidden");
  $("#genError").classList.add("hidden");
  $("#runError").classList.add("hidden");
  setTimeout(() => $("#genBrief").focus(), 50);
}

function closeGen() {
  S.genSeq += 1;
  $("#genModal").classList.add("hidden");
  if (S.genTimer) { clearInterval(S.genTimer); S.genTimer = null; }
  if (runTimer) { clearInterval(runTimer); runTimer = null; }
}

const pathFields = [
  ["ensp_path", "#enspPath", "#enspStatus", "包含 eNSP_Client.exe 的文件夹"],
  ["vbox_path", "#vboxPath", "#vboxStatus", "VBoxManage.exe 的完整路径"]
];
let environmentSeq = 0;

function environmentError(message) {
  $("#envError").textContent = message || "";
  $("#envError").classList.toggle("hidden", !message);
}

async function loadEnvironment(onBoot = false) {
  const seq = ++environmentSeq;
  const modal = $("#environmentModal");
  const result = await api("/api/environment");
  if (seq !== environmentSeq) return;
  const found = result.detected || {};
  const missing = !result.ok || pathFields.some(([key]) => !found[key]);
  $("#btnEnvironment").classList.toggle("needs-path", missing);
  if (onBoot && (!missing || !result.configPath || document.querySelector(".modal:not(.hidden),dialog[open]"))) return;
  $("#configPath").textContent = result.configPath || "暂时无法读取配置文件位置";
  $("#envFolder").disabled = !result.configPath;
  $("#envSave").disabled = !result.ok;
  for (const [key, selector, status, hint] of pathFields) {
    const input = $(selector);
    input.value = result[key] || "";
    input.placeholder = found[key] || hint;
    input.disabled = !result.ok;
    $(status).className = "path-status " + (found[key] ? "found" : "missing");
    $(status).textContent = !result.ok ? "" : !found[key] ? "未找到" : input.value ? "已找到" : "自动识别";
    input.oninput = () => {
      $(status).className = "path-status";
      $(status).textContent = input.value.trim() ? "保存时验证" : "自动查找";
      environmentError("");
    };
  }
  environmentError(result.error);
  if (!modal.open) modal.showModal();
  if (result.ok) $(found.ensp_path && !found.vbox_path ? "#vboxPath" : "#enspPath").focus();
}

async function saveEnvironment(event) {
  event.preventDefault();
  const seq = ++environmentSeq;
  const payload = Object.fromEntries(pathFields.map(([key, selector]) => [key, $(selector).value.trim()]));
  $("#envSave").disabled = true;
  const result = await api("/api/config", payload);
  if (seq !== environmentSeq) return;
  $("#envSave").disabled = false;
  if (!result.ok) return environmentError(result.error || "保存失败");
  $("#environmentModal").close();
  $("#btnEnvironment").classList.toggle("needs-path", !result.pathsReady);
  toast(result.pathsReady ? "安装路径已保存" : "已保存，仍有程序未找到，可稍后补充路径");
}

let aiSettingsResolve = null;

function updateAiSettingsNote() {
  const cloud = $("#aiCloud").checked;
  const privacy = $("#aiPrivacy").value;
  let note = "Key 按服务商分开保存在本机 config.json。已保存过的 Key 可以留空复用。";
  if (!cloud) note = "当前为本地规则模式：只做配置差异和知识库检索，不发送任何设备配置。";
  else if (privacy === "strict") note = "严格模式会替换 IP；为避免把映射地址写进设备，自动代做和生成实验会停用。";
  else if (privacy === "off") note = "原样发送会包含设备当前配置中的真实地址和业务标识，请只在受控环境使用。";
  $("#aiNote").textContent = note;
  $("#aiError").classList.add("hidden");
}

function resetAiKey() {
  const id = $("#aiProvider").value;
  const same = id === S.aiProvider && (id !== "custom" || $("#aiBaseUrl").value.trim() === S.aiBaseUrl);
  $("#aiKey").value = "";
  $("#aiKeyHint").textContent = same && S.ai ? "已配置，留空保留" : "按服务商和接口分别保存";
  $("#aiKey").placeholder = same && S.ai ? "如需更换，请填写新 Key" : "粘贴所选服务商的 API Key";
  $("#aiError").classList.add("hidden");
}

function renderAiProviderSelection() {
  const id = $("#aiProvider").value;
  const info = S.aiProviders.find((item) => item.id === id);
  if (!info) return;
  $("#aiCustomFields").classList.toggle("hidden", id !== "custom");
  $("#aiBaseUrl").value = id === "custom" && S.aiProvider === id ? S.aiBaseUrl : "";
  $("#aiModel").value = info.id === S.aiProvider ? S.aiModel : info.model;
  $("#aiModel").placeholder = info.model || "填写服务商提供的模型名称";
  resetAiKey();
  updateAiSettingsNote();
}

function openAiSettings() {
  if (!S.aiProviders.length) return toast("暂时无法读取服务商列表，请刷新页面。");
  if ($("#aiModal").open) return;
  const selector = $("#aiProvider");
  selector.replaceChildren(...S.aiProviders.map((provider) => new Option(provider.label, provider.id)));
  selector.value = S.aiProvider;
  $("#aiPrivacy").value = S.aiPrivacy || "secrets";
  $("#aiCloud").checked = S.aiCloud !== false;
  renderAiProviderSelection();
  $("#aiModal").showModal();
  selector.focus();
  return new Promise((resolve) => { aiSettingsResolve = resolve; });
}

function closeAiSettings(saved) {
  $("#aiModal").close();
  $("#aiKey").value = "";
  if (aiSettingsResolve) {
    const resolve = aiSettingsResolve;
    aiSettingsResolve = null;
    resolve(!!saved);
  }
}

async function setupKey() {
  return openAiSettings();
}

async function saveAiSettings(event) {
  event.preventDefault();
  const pending = aiSettingsResolve;
  const key = ($("#aiKey").value || "").trim();
  const cloud = $("#aiCloud").checked;
  const payload = {
    provider: $("#aiProvider").value,
    model: $("#aiModel").value.trim(),
    privacy: $("#aiPrivacy").value,
    cloud_enabled: cloud
  };
  if (payload.provider === "custom") {
    payload.base_url = $("#aiBaseUrl").value.trim();
    if (!cloud && !key && (!payload.base_url || !payload.model)) {
      delete payload.provider;
      delete payload.model;
      delete payload.base_url;
    }
  }
  if (key) payload.api_key = key;
  const btn = $("#aiSave");
  btn.disabled = true;
  const r = await api("/api/config", payload);
  btn.disabled = false;
  if (pending !== aiSettingsResolve) return;
  if (!r.ok) {
    $("#aiError").textContent = r.error || "保存失败";
    $("#aiError").classList.remove("hidden");
    return;
  }
  syncAiStatus(r);
  closeAiSettings(true);
  toast(cloud ? "助教设置已保存" : "已切换到本地规则模式");
}

async function doGenerate() {
  if (!S.ai || !S.aiCloud) {
    const saved = await setupKey();
    if (!saved || !S.ai || !S.aiCloud) return;
  }
  const seq = S.genSeq;
  const brief = ($("#genBrief").value || "").trim();
  if (brief.length < 4) return toast("再多说两句，说清要练什么");
  $("#genForm").classList.add("hidden");
  $("#genError").classList.add("hidden");
  $("#genResult").classList.add("hidden");
  $("#genRun").classList.add("hidden");
  $("#genLoading").classList.remove("hidden");
  const stages = ["读你的需求…", "挑设备、算接口…", "拆步骤、写检查点…", "校验拓扑和命令…"];
  let i = 0;
  $("#genStep").textContent = stages[0];
  if (S.genTimer) clearInterval(S.genTimer);
  S.genTimer = setInterval(() => {
    i = (i + 1) % stages.length;
    $("#genStep").textContent = stages[i];
  }, 4000);
  const r = await api("/api/lab/generate", { brief });
  if (S.genTimer) { clearInterval(S.genTimer); S.genTimer = null; }
  if (seq !== S.genSeq || $("#genModal").classList.contains("hidden")) return;
  $("#genLoading").classList.add("hidden");
  if (!r.ok) {
    $("#genForm").classList.remove("hidden");
    $("#genError").classList.remove("hidden");
    $("#genError").textContent = r.error || "生成失败，换个说法再试";
    return;
  }
  pendingLabId = r.id;
  renderGenResult(r.lab);
}

function renderGenResult(lab) {
  const box = $("#genResult");
  box.innerHTML = "";
  box.appendChild(el("div", "gr-title", lab.title));
  box.appendChild(el("div", "gr-sub", `${lab.subtitle} · ${lab.level} · ${lab.steps.length} 步`));

  box.appendChild(el("div", "gr-sec", "设备"));
  const dv = el("div", "gr-devs");
  (lab.devices || []).forEach((d) => {
    const s = el("span", "gr-dev");
    s.innerHTML = `<b>${esc(d.name)}</b> ${esc(d.model)}`;
    dv.appendChild(s);
  });
  box.appendChild(dv);

  box.appendChild(el("div", "gr-sec", "步骤"));
  (lab.steps || []).forEach((s, i) => {
    const row = el("div", "gr-step");
    row.appendChild(el("i", null, String(i + 1)));
    const c = el("div");
    c.appendChild(el("span", null, s.title));
    c.appendChild(el("small", null, s.brief));
    row.appendChild(c);
    box.appendChild(row);
  });

  const acts = el("div", "modal-actions");
  const again = el("button", "btn ghost", "换个说法");
  again.onclick = () => { box.classList.add("hidden"); $("#genForm").classList.remove("hidden"); };
  const run = el("button", "btn", "先试跑一遍");
  run.onclick = doAutoplay;
  const go = el("button", "btn primary", "开始做这个");
  go.onclick = async () => {
    closeGen();
    await refreshLabs();
    selectLab(pendingLabId);
  };
  acts.appendChild(again);
  acts.appendChild(run);
  acts.appendChild(go);
  box.appendChild(acts);
  box.classList.remove("hidden");
}

let runTimer = null;

async function doAutoplay() {
  const labId = pendingLabId;
  if (!labId) return toast("先生成实验");
  const seq = S.genSeq;
  $("#genResult").classList.add("hidden");
  $("#genError").classList.add("hidden");
  $("#genRun").classList.remove("hidden");
  $("#runError").classList.add("hidden");
  $("#runGo").classList.add("hidden");
  $("#runLog").innerHTML = "";
  $("#runStage").textContent = "正在生成拓扑并打开 eNSP…";
  $("#runCount").textContent = "";
  $("#runGo").onclick = async () => {
    closeGen();
    await refreshLabs();
    if (labId) selectLab(labId);
  };
  const started = await api(`/api/lab/${labId}/autoplay`, {});
  if (seq !== S.genSeq || $("#genModal").classList.contains("hidden")) return;
  if (!started.ok) {
    $("#runError").classList.remove("hidden");
    $("#runError").textContent = started.error || "试跑启动失败";
    return;
  }
  await pollRun(seq, labId);
  if (seq !== S.genSeq || $("#genModal").classList.contains("hidden")) return;
  if (runTimer) clearInterval(runTimer);
  runTimer = setInterval(() => pollRun(seq, labId), 2000);
}

async function pollRun(seq, labId) {
  if (seq !== S.genSeq || $("#genModal").classList.contains("hidden")) {
    if (runTimer) { clearInterval(runTimer); runTimer = null; }
    return;
  }
  const r = await api(`/api/lab/${labId}/autoplay/status`, {});
  if (seq !== S.genSeq || $("#genModal").classList.contains("hidden")) {
    if (runTimer) { clearInterval(runTimer); runTimer = null; }
    return;
  }
  if (!r.ok || r.state === "idle") return;
  const stageText = { running: "准备中", wait: "等设备启动", run: "正在逐步试跑", done: "试跑完成", failed: "试跑失败" };
  $("#runStage").textContent = stageText[r.state] || r.state;
  if (r.total) $("#runCount").textContent = `${r.ready || 0}/${r.total} 台在线`;
  const box = $("#runLog");
  box.innerHTML = "";
  (r.log || []).forEach((l) => box.appendChild(el("div", null, l)));
  box.scrollTop = box.scrollHeight;
  if (r.state === "done" || r.state === "failed") {
    if (runTimer) { clearInterval(runTimer); runTimer = null; }
    if (r.state === "failed") {
      $("#runError").classList.remove("hidden");
      $("#runError").textContent = r.error || "试跑没通过";
    } else {
      $("#runGo").classList.remove("hidden");
      refreshLabs();
    }
  }
}

async function loadExam() {
  const ex = await api("/api/exam");
  S.exam = ex;
  renderExam(ex);
}

function renderExam(ex) {
  const box = $("#examBox");
  box.innerHTML = "";
  if (!ex.items || !ex.items.length) {
    const b = el("button", "gen-btn", "组一份试卷");
    b.onclick = openExamModal;
    box.appendChild(b);
    return;
  }
  ex.items.forEach((it) => {
    const row = el("div", "exam-row");
    row.appendChild(el("span", null, it.title));
    row.appendChild(el("b", it.score == null ? "na" : "", it.score == null ? "未做" : it.score + " 分"));
    row.onclick = () => selectLab(it.id);
    box.appendChild(row);
  });
  const tot = el("div", "exam-total");
  tot.innerHTML = `总分 <b>${ex.score}</b> / ${ex.full} · 完成 ${ex.done}/${ex.count}`;
  box.appendChild(tot);
  const b = el("button", "mini", "重新组卷");
  b.style.marginTop = "8px";
  b.onclick = openExamModal;
  box.appendChild(b);
}

async function openExamModal() {
  const ex = await api("/api/exam");
  const cur = new Set((ex.items || []).map((i) => i.id));
  const box = $("#examPick");
  box.innerHTML = "";
  S.labs.forEach((l) => {
    const lb = el("label");
    const cb = el("input");
    cb.type = "checkbox";
    cb.value = l.id;
    cb.checked = cur.has(l.id);
    const d = el("div");
    d.appendChild(el("b", null, l.title));
    d.appendChild(el("small", null, `${l.subtitle} · ${l.steps} 步`));
    lb.appendChild(cb);
    lb.appendChild(d);
    box.appendChild(lb);
  });
  $("#examModal").classList.remove("hidden");
}

async function saveExam() {
  const ids = Array.from(document.querySelectorAll("#examPick input:checked")).map((x) => x.value);
  const ex = await api("/api/exam", { lab_ids: ids });
  S.exam = ex;
  renderExam(ex);
  $("#examModal").classList.add("hidden");
  toast(ids.length ? `试卷收好了，共 ${ids.length} 题` : "试卷清空了");
}

async function doGrade(automatic = false) {
  if (!S.lab || S.submitting) return;
  if (isTimed() && S.progress.attempt?.grade) return showGrade(S.progress.attempt.grade);
  const observation = S.lab.steps.some(step => step.transient) ? '中间状态以本次搭建的分步检查记录为准。' : '';
  const prompt = isTimed() ? "交卷后不能修改成绩。每步按限时内最后一次完成的检查计分，未检查的步骤得 0 分。确认交卷？" :
    `交卷将重新检查设备的最终状态并计算成绩。${observation}继续？`;
  if (!automatic && !confirm(prompt)) return;
  const labId = S.lab.id, seq = S.selectSeq;
  S.submitting = true;
  $("#btnGrade").disabled = true;
  toast("正在判分…");
  const r = await api(`/api/lab/${labId}/grade`, {});
  if (S.lab?.id !== labId || S.selectSeq !== seq) return;
  S.submitting = false;
  $("#btnGrade").disabled = false;
  if (!r.ok) return toast(r.error || "判分失败");
  if (r.timed) {
    S.progress.attempt.grade = r;
    renderTraining();
  }
  showGrade(r);
  loadExam();
}

function showGrade(r) {
  $("#gradeTitle").textContent = S.lab.title + " · 成绩单";
  $("#gradeSub").textContent = new Date(r.at * 1000).toLocaleString("zh-CN") + " 判分 · 用时 " + (elapsed() || "-") + " · 已记入历史和考证路线进度";
  const body = $("#gradeBody");
  body.innerHTML = "";
  const head = el("div", "g-score");
  head.appendChild(el("div", "n" + (r.score < 60 ? " bad" : ""), String(r.score)));
  head.appendChild(el("div", "u", "/ 100"));
  head.appendChild(el("div", "lv", ({ A: "优秀", B: "良好", C: "及格", D: "不及格" }[r.grade] || "") + " · " + r.grade));
  body.appendChild(head);

  r.rows.forEach((row, i) => {
    const d = el("div", "g-row");
    d.appendChild(el("div", "idx", String(i + 1)));
    const t = el("div", "t");
    t.appendChild(document.createTextNode(row.title + (row.penalty ? `（${row.penalty_reason || "辅助"}，扣 ${row.penalty}%）` : "")));
    (row.fails || []).forEach((f) => t.appendChild(el("small", null, "没过：" + f)));
    d.appendChild(t);
    d.appendChild(el("div", "s" + (row.score ? "" : " zero"), row.score + " / " + row.full));
    body.appendChild(d);
  });

  const acts = $("#gradeActs");
  acts.innerHTML = "";
  const back = el("button", "btn ghost", r.timed ? "返回答题卡" : "回去接着做");
  back.onclick = () => $("#gradeModal").classList.add("hidden");
  acts.appendChild(back);
  const exp = el("button", "btn ghost", "导出成绩单");
  exp.onclick = () => exportGrade(r);
  acts.appendChild(exp);
  const retry = el("button", "btn ghost", "清除扣分记录重测");
  retry.onclick = async () => {
    if (!confirm("清掉这个实验的提示/答案/代做记录，然后重新交卷按干净记录算分？")) return;
    await api(`/api/lab/${S.lab.id}/reset-spent`, {});
    $("#gradeModal").classList.add("hidden");
    doGrade();
  };
  if (!r.timed) acts.appendChild(retry);
  const course = el("button", "btn", "看考证路线进度");
  course.onclick = openCourse;
  acts.appendChild(course);
  const nextItem = ((S.exam && S.exam.items) || []).find((i) => i.score == null && i.id !== S.lab.id);
  if (nextItem) {
    const next = el("button", "btn primary", "下一题：" + nextItem.title);
    next.onclick = () => {
      $("#gradeModal").classList.add("hidden");
      selectLab(nextItem.id);
    };
    acts.appendChild(next);
  }
  $("#gradeModal").classList.remove("hidden");
}

function exportGrade(r) {
  const L = ["网络实验陪练 · 成绩单", "",
    "实验：" + S.lab.title,
    "得分：" + r.score + "/100（" + r.grade + "）",
    "判分时间：" + new Date(r.at * 1000).toLocaleString("zh-CN"),
    "用时：" + (elapsed() || "-"), "",
    "| # | 步骤 | 得分 | 满分 | 扣分 | 结果 |",
    "|---|---|---|---|---|---|"];
  r.rows.forEach((row, i) => {
    L.push(`| ${i + 1} | ${row.title} | ${row.score} | ${row.full} | ${row.penalty}% | ${row.pass ? "过" : "没过"} |`);
    (row.fails || []).forEach((f) => L.push("| | └ " + f + " | | | | |"));
  });
  const blob = new Blob([L.join("\n")], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "成绩单-" + S.lab.id + ".md";
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

let kbCat = "";
let kbTimer = null;
let kbLoaded = false;

function mdToHtml(md) {
  const e = (s) => s.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
  let t = e(String(md || ""));
  t = t.replace(/^#{1,3}\s+(.+)$/gm, "<h3>$1</h3>");
  t = t.replace(/^#{4,5}\s+(.+)$/gm, "<h4>$1</h4>");
  t = t.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
  const isSep = (s) => /^\|[\s:\-|]+\|?$/.test(s.trim());
  const cells = (s) => s.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((x) => x.trim());
  const blocks = t.split(/\n{2,}/).map((blk) => {
    const lines = blk.split("\n").filter((x) => x.trim());
    if (!lines.length) return "";
    if (lines.length >= 2 && /^\|/.test(lines[0]) && isSep(lines[1])) {
      const head = cells(lines[0]);
      const rows = lines.slice(2).filter((x) => /^\|/.test(x)).map(cells);
      let h = "<table><thead><tr>" + head.map((c) => "<th>" + c + "</th>").join("") + "</tr></thead><tbody>";
      h += rows.map((r) => "<tr>" + r.map((c) => "<td>" + c + "</td>").join("") + "</tr>").join("");
      return h + "</tbody></table>";
    }
    if (lines.every((x) => /^[-*]\s+/.test(x))) {
      return "<ul>" + lines.map((x) => "<li>" + x.replace(/^[-*]\s+/, "") + "</li>").join("") + "</ul>";
    }
    if (/^<h[34]>/.test(lines[0])) return lines.join("");
    return "<p>" + lines.join("<br>") + "</p>";
  });
  return blocks.join("");
}

function kbRenderCats(cats) {
  const box = $("#kbCats");
  box.innerHTML = "";
  [""].concat(cats).forEach((c) => {
    const b = el("button", c === kbCat ? "on" : "", c || "全部");
    b.onclick = () => { kbCat = c; loadKB(); };
    box.appendChild(b);
  });
}

async function loadKB() {
  const q = ($("#kbQ").value || "").trim();
  const r = await api(`/api/kb?q=${encodeURIComponent(q)}&cat=${encodeURIComponent(kbCat)}`);
  if (!r.ok) return toast(r.error || "知识库没加载出来");
  if (r.cats) { S.kbCats = r.cats; kbRenderCats(r.cats); }
  renderKbSide();
  const box = $("#kbList");
  if (!box) return;
  box.innerHTML = "";
  if (!r.items.length) {
    box.appendChild(el("div", "kb-empty", "没搜到，换个词试试"));
    return;
  }
  const detail = $("#kbDetail");
  r.items.forEach((it, i) => {
    const d = el("div", "kb-item");
    const b = document.createElement("b");
    b.appendChild(document.createTextNode(it.title || ""));
    b.appendChild(el("span", "kb-lv " + (it.level || ""), it.level || ""));
    d.appendChild(b);
    d.appendChild(el("span", null, it.one || ""));
    d.onclick = () => openKBItem(it.id, d);
    box.appendChild(d);
    if (i === 0 && detail && !detail.dataset.loaded) openKBItem(it.id, d);
  });
}

async function openKBItem(id, node) {
  document.querySelectorAll(".kb-item.on").forEach((x) => x.classList.remove("on"));
  if (node) node.classList.add("on");
  const d = await api("/api/kb/" + id);
  if (!d || d.ok === false) return;
  const box = $("#kbDetail");
  box.dataset.loaded = "1";
  box.innerHTML = "";
  const h = el("h2", "kb-h1");
  h.appendChild(document.createTextNode(d.title || ""));
  h.appendChild(el("span", "kb-lv " + (d.level || ""), d.level || ""));
  if (d.cat) h.appendChild(el("span", "kb-lv", d.cat));
  if (d.syllabus) h.appendChild(el("span", "kb-lv", d.syllabus));
  box.appendChild(h);
  if (d.one) box.appendChild(el("div", "kb-one", d.one));
  if (d.analogy) box.appendChild(el("div", "kb-analogy", d.analogy));
  const md = el("div", "kb-md");
  md.innerHTML = mdToHtml(d.body);
  box.appendChild(md);

  if ((d.cmds || []).length) {
    const s = el("div", "kb-sec");
    s.appendChild(el("h5", null, "常用命令"));
    const w = el("div", "kb-cmds");
    d.cmds.forEach((c) => w.appendChild(el("code", null, c)));
    s.appendChild(w);
    box.appendChild(s);
  }
  if ((d.pits || []).length) {
    const s = el("div", "kb-sec");
    s.appendChild(el("h5", null, "容易踩的坑"));
    d.pits.forEach((p) => {
      const row = el("div", "kb-pit");
      row.appendChild(el("i", null, "·"));
      row.appendChild(el("span", null, p));
      s.appendChild(row);
    });
    box.appendChild(s);
  }
  if ((d.qa || []).length) {
    const s = el("div", "kb-sec");
    s.appendChild(el("h5", null, "常问"));
    d.qa.forEach((q) => {
      const row = el("div", "kb-qa");
      row.appendChild(el("b", null, q.q || ""));
      row.appendChild(el("span", null, q.a || ""));
      s.appendChild(row);
    });
    box.appendChild(s);
  }
  box.scrollTop = 0;
}

function openKB(cat) {
  const url = cat ? `/kb?cat=${encodeURIComponent(cat)}` : "/kb";
  window.open(url, "ensp-kb");
}

function renderKbSide() {
  const box = $("#kbCatsSide");
  if (!box) return;
  box.innerHTML = "";
  const all = el("button", kbCat === "" ? "on" : "", "全部");
  all.onclick = () => openKB("");
  box.appendChild(all);
  (S.kbCats || []).forEach((c) => {
    const b = el("button", c === kbCat ? "on" : "", c);
    b.onclick = () => openKB(c);
    box.appendChild(b);
  });
}

const on = (sel, fn) => { const e = $(sel); if (e) e.onclick = fn; };
const onKey = (sel, fn) => { const e = $(sel); if (e) e.addEventListener("keydown", fn); };

on("#btnTheme", () => setTheme(document.documentElement.dataset.theme === "apple" ? "huawei" : "apple"));
on("#btnFloat", async () => {
  const r = await api("/api/float", {});
  toast(r.ok ? (r.reused ? "小窗已经在屏幕上了" : "小窗钉在最前了") : (r.error || "打不开小窗"));
});

on("#btnBuild", doBuild);
on("#btnEnvironment", () => loadEnvironment());
on("#envClose", () => $("#environmentModal").close());
on("#envCancel", () => $("#environmentModal").close());
$("#environmentForm").onsubmit = saveEnvironment;
on("#envFolder", async () => {
  const r = await api("/api/config/open-folder", {});
  if (!r.ok) environmentError(r.error);
});
on("#btnGrade", () => doGrade());
on("#beginAttempt", beginAttempt);
on("#setupFault", prepareFault);
on("#examClose", () => $("#examModal").classList.add("hidden"));
on("#examSave", saveExam);
on("#gradeClose", () => $("#gradeModal").classList.add("hidden"));
on("#btnGen", openGen);
on("#btnTopology", () => window.Studio.openTopology(S.lab));
on("#networkRefresh", async () => {
  const btn = $("#networkRefresh");
  btn.disabled = true;
  try { await refreshStatus(); } finally { btn.disabled = false; }
});
on("#btnTerminal", () => window.Studio.openTerminal(S.lab));
on("#btnSnapshots", () => window.Studio.openSnapshots(S.lab));
on("#btnSandboxExport", () => window.Studio.exportSandbox(S.lab));
on("#btnSandboxImport", () => window.Studio.chooseSandboxImport());
on("#aiHead", () => openAiSettings());
on("#aiCompact", () => openAiSettings());
on("#aiClose", () => closeAiSettings(false));
on("#aiCancel", () => closeAiSettings(false));
$("#aiForm").onsubmit = saveAiSettings;
$("#aiModal").oncancel = (e) => { e.preventDefault(); closeAiSettings(false); };
$("#aiProvider").onchange = renderAiProviderSelection;
$("#aiBaseUrl").oninput = resetAiKey;
$("#aiPrivacy").onchange = updateAiSettingsNote;
$("#aiCloud").onchange = updateAiSettingsNote;
on("#genClose", closeGen);
on("#genGo", doGenerate);
onKey("#genBrief", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doGenerate(); }
});
document.querySelectorAll(".chips button").forEach((b) => {
  b.onclick = () => { const t = $("#genBrief"); if (t) { t.value = b.dataset.b; t.focus(); } };
});
const gm = $("#genModal");
if (gm) gm.addEventListener("click", (e) => { if (e.target.id === "genModal") closeGen(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !document.querySelector("dialog[open]")) closeGen();
});

document.addEventListener("keydown", (e) => {
  if (document.querySelector("dialog[open], .modal:not(.hidden), .map-expanded")) return;
  if (!(e.ctrlKey || e.metaKey)) return;
  if (isTimed() && ["h", "d"].includes(e.key.toLowerCase())) return;
  const tag = (e.target && e.target.tagName) || "";
  if (tag === "TEXTAREA" || tag === "INPUT") return;
  const k = (e.key || "").toLowerCase();
  if (k === "enter") { e.preventDefault(); doCheck(); }
  else if (k === "h") { e.preventDefault(); doHint(); }
  else if (k === "d") { e.preventDefault(); doDiagnose(); }
  else if (k === "k") { e.preventDefault(); openKB(); }
});
on("#runBack", closeGen);
window.addEventListener("studio:labs-changed", async (event) => {
  await refreshLabs();
  const id = event.detail && event.detail.select;
  if (id && S.labs.some((lab) => lab.id === id)) await selectLab(id);
});

on("#btnDiscover", async () => {
  if (!S.lab) return;
  toast("正在扫 2000-2100 的 console 端口…");
  const r = await api(`/api/lab/${S.lab.id}/discover`, {});
  if (!r.ok) return toast(r.error || "识别失败");
  await refreshStatus();
  if (!r.found || !r.found.length) return toast("一个 console 都没扫到，设备还没开？");
  toast(r.changed && r.changed.length ? "已对齐：" + r.changed.join("，") : "扫到的设备名对不上，端口没动");
});

on("#btnMermaid", async () => {
  if (!S.lab) return;
  const res = await window.enspFetch(`/api/lab/${S.lab.id}/mermaid`);
  if (!res.ok) return toast(`读取拓扑图失败（HTTP ${res.status}）`);
  const text = await res.text();
  const box = $("#output");
  box.classList.remove("hidden");
  box.innerHTML = "";
  box.appendChild(el("div", "why", "拓扑图源码（Mermaid）。贴进 Typora、Notion、语雀或 draw.io 就能出图，写实验报告和教案用得上。"));
  box.appendChild(el("pre", "ans", text));
});

let calibTimer = null;
let lastCalibMsg = "";

async function pollCalib() {
  const r = await api("/api/calibrate/status", {});
  if (!r.ok) return;
  if (r.msg && r.msg !== lastCalibMsg) {
    lastCalibMsg = r.msg;
    toast(r.msg);
  }
  if (r.state === "testing" && r.offset) {
    $("#btnCalib").textContent = "正在看设备起没起…";
  }
  if (r.state === "done") {
    clearInterval(calibTimer); calibTimer = null;
    S.calibrated = true;
    $("#btnCalib").textContent = "校准启动按钮";
    toast(`校准好了，刚试了一次：${r.ready}/${r.total} 台设备起来了`);
    refreshStatus();
    startPoll();
  }
  if (r.state === "failed") {
    clearInterval(calibTimer); calibTimer = null;
    $("#btnCalib").textContent = "校准启动按钮";
    toast(r.msg || "校准没成功");
  }
}

on("#btnCalib", async () => {
  if (!confirm("点确定之后：\n\n1. 你自己从任务栏把 eNSP 点出来\n2. 在里面点一下工具栏的绿色三角（这一下会真的启动设备）\n3. 我记下这个位置，顺便看设备起没起\n\n不用急着点，有 90 秒。确定开始。")) return;
  $("#btnCalib").textContent = "等你在 eNSP 里点一下…";
  lastCalibMsg = "";
  const r = await api("/api/calibrate/arm", {});
  if (!r.ok) {
    $("#btnCalib").textContent = "校准启动按钮";
    return toast(r.error || "启动校准失败");
  }
  if (calibTimer) clearInterval(calibTimer);
  calibTimer = setInterval(pollCalib, 1200);
});

on("#btnSave", async () => {
  if (!S.lab) return;
  if (!confirm("把每台设备的运行配置写进 flash（相当于关 eNSP 前做一次 save）。继续？")) return;
  toast("正在逐台保存…");
  const r = await api(`/api/lab/${S.lab.id}/save`, {});
  if (r.error) return toast(r.error);
  const bad = (r.report || []).filter((x) => !x.ok);
  toast(bad.length ? "有设备没存上：" + bad.map((b) => b.dev).join("、") : "全部保存成功");
});
on("#btnKB", () => openKB());
function openCourse() {
  const expert = S.hcieOnly || S.lab?.level === "HCIE";
  window.open(expert ? "/course?track=hcie" : "/course", "ensp-course");
}
on("#btnCourse", openCourse);
on("#labsAll", () => filterLabs(false));
on("#labsHcie", () => filterLabs(true));
on("#btnHelp", () => window.open("/help", "ensp-help"));
on("#kbClose", () => $("#kbModal").classList.add("hidden"));
on("#secLabs", () => toggleLabs());
on("#secKb", () => toggleSec("#secKb", "#kbCatsSide", "kbClosed"));

on("#kbNewGo", async () => {
  const t = ($("#kbNewTitle").value || "").trim();
  if (t.length < 2) return toast("先写个知识点名字");
  const btn = $("#kbNewGo");
  const old = btn.textContent;
  btn.disabled = true; btn.textContent = "生成中…";
  const r = await api("/api/kb/add", {
    title: t,
    level: $("#kbNewLevel").value,
    cat: $("#kbNewCat").value,
  });
  btn.disabled = false; btn.textContent = old;
  if (!r.ok) return toast(r.error || "入库失败");
  toast("已入库：" + r.title);
  $("#kbNewTitle").value = "";
  kbCat = "";
  document.querySelectorAll(".kb-item.on").forEach((x) => x.classList.remove("on"));
  $("#kbDetail").dataset.loaded = "";
  await loadKB();
  openKBItem(r.id);
});

const kbq = $("#kbQ");
if (kbq) {
  kbq.addEventListener("input", () => {
    clearTimeout(kbTimer);
    kbTimer = setTimeout(loadKB, 250);
  });
}

on("#btnReport", exportReport);
on("#btnCheck", doCheck);
on("#btnHint", doHint);
on("#btnDiag", doDiagnose);
on("#btnDiff", doDiff);
on("#btnAnswer", doAnswer);
on("#btnApply", doApply);
on("#btnSend", () => {
  if (S.streaming) stopStream();
  else send();
});
onKey("#input", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
});
document.querySelectorAll(".quick button").forEach((b) => {
  b.onclick = () => send(b.dataset.q);
});
on("#btnReset", async () => {
  if (!S.lab) return;
  if (!confirm("清掉这个实验的进度和已生成的拓扑？设备需要在 eNSP 里自己关。")) return;
  await api("/api/lab/" + S.lab.id + "/reset", { progress: true });
  S.progress = { done: [] };
  toast("已重置");
  selectLab(S.lab.id);
});

if (localStorage.getItem("labsClosed")) toggleLabs(true);
if (localStorage.getItem("kbClosed")) toggleSec("#secKb", "#kbCatsSide", "kbClosed", true);

boot();
