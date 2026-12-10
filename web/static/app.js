/* Busbar protection console — vanilla JS frontend. */
"use strict";

const $ = (id) => document.getElementById(id);
const SLOT_COUNT = 8;

let state = null;
let busy = false;
const banners = [];

async function api(path, options = {}) {
  const opts = Object.assign({ headers: {} }, options);
  if (opts.body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  let data = null;
  try { data = await resp.json(); } catch (_) { /* non-json */ }
  if (!resp.ok || (data && data.ok === false)) {
    const msg = (data && data.error) ? data.error : `HTTP ${resp.status}`;
    const err = new Error(msg);
    err.data = data;
    throw err;
  }
  return data;
}

function fmt(x, digits = 4) {
  if (x === null || x === undefined || Number.isNaN(x)) return "—";
  return Number(x).toFixed(digits);
}
function fmtTime(t) {
  if (!t) return "";
  const d = new Date(t * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function pushBanner(kind, html, ttlMs = 9000) {
  const id = "b" + Math.random().toString(36).slice(2, 9);
  banners.push({ id, kind, html });
  renderBanners();
  if (ttlMs) setTimeout(() => dismissBanner(id), ttlMs);
  return id;
}
function dismissBanner(id) {
  const i = banners.findIndex((b) => b.id === id);
  if (i >= 0) banners.splice(i, 1);
  renderBanners();
}
function renderBanners() {
  const area = $("banner-area");
  area.innerHTML = banners.map((b) =>
    `<div class="banner ${b.kind}"><div>${b.html}</div>
       <button class="close-x" onclick="dismissBanner('${b.id}')" aria-label="关闭">×</button></div>`
  ).join("");
}

/* ---------------- cavity / slots ---------------- */
function renderSlots() {
  const g = $("slots-g");
  const slots = state ? state.slots : [0, 0, 0, 0, 0, 0, 0, 0];
  let html = "";
  for (let k = 0; k < SLOT_COUNT; k++) {
    // k=0 is the bottom band y∈[0,1/8]; SVG y grows downward.
    const y = 360 - (k + 1) * 40;
    const on = slots[k] === 1;
    html += `<rect class="slot-rect ${on ? "on" : "off"}" x="120" y="${y}" width="40" height="40"
               data-k="${k}" rx="3" ry="3">
               <title>${k} 号槽 y∈[${(k / 8).toFixed(3)},${((k + 1) / 8).toFixed(3)}] — 点击${on ? "抽出" : "装板"}</title>
             </rect>
             <text class="slot-label" x="140" y="${y + 25}" text-anchor="middle">${k}</text>`;
  }
  g.innerHTML = html;
  g.querySelectorAll(".slot-rect").forEach((r) => {
    r.addEventListener("click", () => toggleSlot(Number(r.dataset.k)));
  });
}

async function toggleSlot(k) {
  if (busy || !state) return;
  const next = state.slots.slice();
  next[k] = next[k] ? 0 : 1;
  busy = true;
  try {
    const out = await api("/api/slots", { method: "PUT", body: { slots: next } });
    applyState(out.state);
    const tripped = out.tripped || [];
    if (tripped.length) {
      const names = tripped.map((t) => `#${t.feeder.id}（ω=${t.feeder.omega}, I=${t.feeder.I}）`).join("、");
      pushBanner("trip", `装槽变更后细格超限，已按合闸逆序跳开：<b>${names}</b>，直至达标。`);
    } else {
      pushBanner("info", `已下发 ${k} 号槽${next[k] ? "装板" : "抽板"}；当前细格结果已重新核算。`, 5000);
    }
  } catch (e) {
    pushBanner("reject", `装槽被拒收：${e.message}`);
    await refresh();
  } finally {
    busy = false;
  }
}

/* ---------------- feeders ---------------- */
function renderFeeders() {
  const tb = $("feeder-rows");
  const fs = state ? state.feeders : [];
  $("feeder-empty").style.display = fs.length ? "none" : "block";
  tb.innerHTML = fs.map((f) => `
    <tr>
      <td class="mono">#${f.id}</td>
      <td class="mono">${f.seq}</td>
      <td class="mono">${fmt(f.omega, 2)}</td>
      <td class="mono">${fmt(f.I, 3)}</td>
      <td><button class="btn danger sm" onclick="openFeeder(${f.id})">分闸</button></td>
    </tr>`).join("");
}

async function closeFeeder() {
  if (busy) return;
  const omegaRaw = $("f-omega").value.trim();
  const iRaw = $("f-I").value.trim();
  const omega = Number(omegaRaw), I = Number(iRaw);
  // Client-side nicety; server is the validator of record.
  let bad = false;
  if (omegaRaw === "" || !Number.isFinite(omega) || omega <= 0 || omega > 50) {
    $("f-omega").classList.add("invalid"); bad = true;
  } else $("f-omega").classList.remove("invalid");
  if (iRaw === "" || !Number.isFinite(I) || I <= 0) {
    $("f-I").classList.add("invalid"); bad = true;
  } else $("f-I").classList.remove("invalid");
  if (bad) { pushBanner("reject", "非法输入：ω 必须在 (0,50]，I 必须 &gt; 0。"); return; }
  if (state && state.feeders.length >= state.max_feeders) {
    pushBanner("reject", `已达最多 ${state.max_feeders} 路馈线，无法再合闸。`); return;
  }
  busy = true;
  try {
    const out = await api("/api/close", { method: "POST", body: { omega, I } });
    applyState(out.state);
    if (out.accepted) {
      pushBanner("info", `合闸成功：#${out.feeder.id}（ω=${omega}, I=${I}）。细格 P=${fmt(out.state.metrics["64"].p_total)}，B=${fmt(out.state.metrics["64"].b_point)}。`);
      $("f-I").value = "";
    } else {
      const v = out.violations || {};
      const parts = [];
      if (v.heat) parts.push(`热耗投影 ${fmt(v.heat.value)} &gt; 限值 ${fmt(v.heat.limit)}`);
      if (v.field) parts.push(`场幅投影 ${fmt(v.field.value)} &gt; 限值 ${fmt(v.field.limit)}`);
      const m64 = out.metrics && out.metrics["64"];
      pushBanner("reject",
        `合闸 <b>拒合</b>（ω=${omega}, I=${I}，同频电流合并后）：${parts.join("；")}。` +
        (m64 ? ` 投影细格 P=${fmt(m64.p_total)}, B=${fmt(m64.b_point)}。` : "") +
        ` 状态保持不变。`, 12000);
    }
  } catch (e) {
    pushBanner("reject", `合闸被拒收：${e.message}`);
    await refresh();
  } finally {
    busy = false;
  }
}

async function openFeeder(id) {
  if (busy) return;
  busy = true;
  try {
    const out = await api("/api/open", { method: "POST", body: { id } });
    applyState(out.state);
    pushBanner("info", `已分闸 #${out.opened.id}（ω=${out.opened.omega}, I=${out.opened.I}）。`, 5000);
  } catch (e) {
    pushBanner("reject", `分闸失败：${e.message}`);
  } finally {
    busy = false;
  }
}

async function applyLimits() {
  if (busy) return;
  const p = Number($("p-limit").value), b = Number($("b-limit").value);
  let bad = false;
  if (!Number.isFinite(p) || p <= 0) { $("p-limit").classList.add("invalid"); bad = true; } else $("p-limit").classList.remove("invalid");
  if (!Number.isFinite(b) || b <= 0) { $("b-limit").classList.add("invalid"); bad = true; } else $("b-limit").classList.remove("invalid");
  if (bad) { pushBanner("reject", "非法限值：热耗与场幅限值都必须为正数。"); return; }
  busy = true;
  try {
    const out = await api("/api/limits", { method: "PUT", body: { p_limit: p, b_limit: b } });
    applyState(out.state);
    const tripped = out.tripped || [];
    if (tripped.length) {
      const names = tripped.map((t) => `#${t.feeder.id}（ω=${t.feeder.omega}）`).join("、");
      pushBanner("trip", `限值下调后细格超限，已按合闸逆序跳开：<b>${names}</b>，直至达标。`);
    } else {
      pushBanner("info", `限值已更新为 P_max=${p}, B_max=${b}，当前状态满足要求。`, 5000);
    }
  } catch (e) {
    pushBanner("reject", `限值被拒收：${e.message}`);
  } finally {
    busy = false;
  }
}

async function resetAll() {
  if (!confirm("确认复位？将清空装槽、馈线并恢复默认限值 0.16 / 0.65。")) return;
  busy = true;
  try {
    const out = await api("/api/reset", { method: "POST" });
    applyState(out.state);
    $("p-limit").value = state.p_limit;
    $("b-limit").value = state.b_limit;
    pushBanner("info", "已复位到初始状态。");
  } catch (e) {
    pushBanner("reject", `复位失败：${e.message}`);
  } finally {
    busy = false;
  }
}

/* ---------------- results ---------------- */
function renderMetrics() {
  if (!state || !state.metrics) return;
  const pLim = state.p_limit, bLim = state.b_limit;
  for (const g of [32, 64]) {
    const m = state.metrics[String(g)];
    if (!m) continue;
    $("p" + g).textContent = fmt(m.p_total);
    $("b" + g).textContent = fmt(m.b_point);
    $("p" + g + "-lim").textContent = ` / 限 ${fmt(pLim, 3)}`;
    $("b" + g + "-lim").textContent = ` / 限 ${fmt(bLim, 3)}`;
    const pp = Math.min(100, 100 * m.p_total / Math.max(pLim, 1e-12));
    const bp = Math.min(100, 100 * m.b_point / Math.max(bLim, 1e-12));
    $("p" + g + "-bar").style.width = pp + "%";
    $("b" + g + "-bar").style.width = bp + "%";
    const pOver = m.p_total > pLim, bOver = m.b_point > bLim;
    const badge = $("badge" + g);
    if (pOver || bOver) {
      const why = [pOver ? "热耗超限" : null, bOver ? "场幅超限" : null].filter(Boolean).join("、");
      badge.innerHTML = `<span class="badge bad">超限 · ${why}</span>`;
    } else {
      badge.innerHTML = `<span class="badge ok">达标</span>`;
    }
  }
  const fine = state.metrics["64"];
  if (fine && fine.per && fine.per.length) {
    $("per-freq").innerHTML = "细格分频率：" + fine.per.map((f) =>
      `ω=${fmt(f.omega, 2)} I_ω=${fmt(f.I, 3)}：P_ω=${fmt(f.P)}，|u|@(0.5,0.5)=${fmt(f.u_abs)}`
    ).join("　｜　");
  } else {
    $("per-freq").textContent = "当前无合闸馈线，P=0、B=0。";
  }
  $("updated-at").textContent = "更新 " + fmtTime(Date.now() / 1000);
}

/* ---------------- log ---------------- */
const EVENT_META = {
  close: { cls: "close", label: "合闸" },
  close_rejected: { cls: "reject", label: "拒合" },
  manual_open: { cls: "open", label: "分闸" },
  auto_trip: { cls: "trip", label: "保护跳开" },
  slots_changed: { cls: "cfg", label: "装槽变更" },
  limits_changed: { cls: "cfg", label: "限值变更" },
  reset: { cls: "cfg", label: "复位" },
  protection_exhausted: { cls: "trip", label: "跳空仍超限" },
  state_corrupt: { cls: "reject", label: "状态异常" },
};
function describeEvent(e) {
  const f = e.feeder;
  const fstr = f ? `#${f.id} ω=${f.omega} I=${f.I}` : "";
  switch (e.kind) {
    case "close": return `合闸成功 ${fstr}；细格 P=${fmt(e.metrics_fine && e.metrics_fine.p_total)} B=${fmt(e.metrics_fine && e.metrics_fine.b_point)}`;
    case "close_rejected": {
      const v = e.violations || {};
      const why = [v.heat ? `热耗 ${fmt(v.heat.value)}>${fmt(v.heat.limit)}` : null,
                   v.field ? `场幅 ${fmt(v.field.value)}>${fmt(v.field.limit)}` : null].filter(Boolean).join("，");
      return `拒合 ${fstr}：${why}（状态未变）`;
    }
    case "manual_open": return `手动分闸 ${fstr}`;
    case "auto_trip": {
      const v = e.violations || {};
      const why = [v.heat ? "热耗超限" : null, v.field ? "场幅超限" : null].filter(Boolean).join("、");
      return `逆序跳开 ${fstr}（${e.reason === "slots_changed" ? "装槽变更" : "限值变更"}触发；${why}；跳前 P=${fmt(e.metrics_before && e.metrics_before.p_total)} B=${fmt(e.metrics_before && e.metrics_before.b_point)}）`;
    }
    case "slots_changed": return `装槽 ${JSON.stringify(e.from)} → ${JSON.stringify(e.to)}`;
    case "limits_changed": return `限值 ${JSON.stringify(e.from)} → ${JSON.stringify(e.to)}`;
    case "reset": return "控制台已复位";
    case "protection_exhausted": return "全部馈线跳开后细格仍超限：" + JSON.stringify(e.violations);
    default: return JSON.stringify(e).slice(0, 200);
  }
}
function renderLog() {
  const list = $("log-list");
  const evs = state ? state.events : [];
  if (!evs.length) { list.innerHTML = `<div class="log-empty">暂无记录</div>`; return; }
  list.innerHTML = evs.map((e) => {
    const meta = EVENT_META[e.kind] || { cls: "cfg", label: e.kind };
    return `<div class="log-item">
      <span class="t">${fmtTime(e.t)}</span>
      <span class="k ${meta.cls}">${meta.label}</span>
      <span class="d">${describeEvent(e)}</span></div>`;
  }).join("");
}

function applyState(s) {
  state = s;
  renderSlots();
  renderFeeders();
  renderMetrics();
  renderLog();
  // Do not overwrite limit fields while the user is editing them.
  const active = document.activeElement;
  if (active !== $("p-limit")) $("p-limit").value = state.p_limit;
  if (active !== $("b-limit")) $("b-limit").value = state.b_limit;
  $("state-pill").textContent = `状态已持久化 · ${state.feeders.length} 路合闸`;
}

async function refresh() {
  try {
    const s = await api("/api/state");
    applyState(s);
  } catch (e) {
    $("lib-dot").className = "dot bad";
    $("lib-text").textContent = "状态加载失败：" + e.message;
  }
}

async function checkHealth() {
  try {
    const h = await api("/api/health");
    $("lib-dot").className = "dot ok";
    $("lib-text").textContent = `C++ 求解库 ${h.version} · ${h.library.split("/").pop()}`;
  } catch (e) {
    $("lib-dot").className = "dot bad";
    $("lib-text").textContent = "求解库/服务不可用：" + e.message;
  }
}

$("close-btn").addEventListener("click", closeFeeder);
$("apply-limits").addEventListener("click", applyLimits);
$("reset-btn").addEventListener("click", resetAll);
$("f-I").addEventListener("keydown", (e) => { if (e.key === "Enter") closeFeeder(); });
$("f-omega").addEventListener("keydown", (e) => { if (e.key === "Enter") $("f-I").focus(); });
$("p-limit").addEventListener("keydown", (e) => { if (e.key === "Enter") applyLimits(); });
$("b-limit").addEventListener("keydown", (e) => { if (e.key === "Enter") applyLimits(); });

checkHealth().then(refresh);
setInterval(() => { if (!busy) refresh(); }, 20000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
