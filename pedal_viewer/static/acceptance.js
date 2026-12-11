"use strict";

const selectEl = document.getElementById("piano-select");
const openBtn = document.getElementById("open-piano");
const signBtn = document.getElementById("sign-sheet");
const statusEl = document.getElementById("status");

const sheetPanel = document.getElementById("sheet-panel");
const orderTag = document.getElementById("order-tag");
const summaryEl = document.getElementById("sheet-summary");
const certArea = document.getElementById("cert-area");

const playPanel = document.getElementById("play-panel");
const pedalLane = document.getElementById("pedal-lane");
const audioLane = document.getElementById("audio-lane");
const playhead = document.getElementById("playhead");
const playBtn = document.getElementById("play-pause");
const clockEl = document.getElementById("play-clock");

const anomPanel = document.getElementById("anom-panel");
const anomBody = document.querySelector("#anom-table tbody");
const replayBox = document.getElementById("replay-box");
const replayTitle = document.getElementById("replay-title");
const replayCanvas = document.getElementById("replay-canvas");
const replayBtn = document.getElementById("replay-play");
const replayStatus = document.getElementById("replay-status");

const releasesPanel = document.getElementById("releases-panel");
const releaseBody = document.querySelector("#release-table tbody");

const STATUS_LABEL = {
  ok: "合格",
  hysteresis: "真实制音迟滞",
  pickup_truncated: "拾音段提前切断",
  no_pickup: "无可配对实音",
  unfinished_release: "释放事件未收完",
};

let state = {
  pianoId: null,
  inspection: null,
  playback: null,
  playing: false,
  playStart: 0,
  playFrom: 0,
  raf: 0,
  audioCtx: null,
  lastTail: null,
};

function pct(value, max) {
  if (!max) return 0;
  return Math.max(0, Math.min(100, (value / max) * 100));
}

async function getJson(url, options) {
  const res = await fetch(url, options);
  const body = await res.json();
  if (!res.ok) {
    const err = new Error(body.error || `HTTP ${res.status}`);
    err.body = body;
    throw err;
  }
  return body;
}

async function loadCatalog() {
  const catalog = await getJson("/api/acceptance");
  selectEl.innerHTML = "";
  for (const piano of catalog.pianos) {
    const opt = document.createElement("option");
    opt.value = piano.piano_id;
    const tag = piano.special ? " ★" : "";
    opt.textContent = `${piano.piano_id}${tag}`;
    selectEl.appendChild(opt);
  }
  statusEl.textContent = `${catalog.pianos.length} 架琴待验收`;
}

async function openPiano() {
  const pianoId = selectEl.value;
  if (!pianoId) return;
  state.pianoId = pianoId;
  stopPlayback();
  statusEl.textContent = "分析中…";
  try {
    const [inspection, playback] = await Promise.all([
      getJson(`/api/acceptance/${encodeURIComponent(pianoId)}/inspection`),
      getJson(`/api/acceptance/${encodeURIComponent(pianoId)}/playback`),
    ]);
    state.inspection = inspection;
    state.playback = playback;
    renderSheet(inspection);
    renderPlayback(playback);
    renderAnomalies(inspection, playback);
    renderReleases(inspection);
    certArea.hidden = true;
    signBtn.disabled = !inspection.signable;
    signBtn.textContent = inspection.signable
      ? "签检验单" : "存在异常，暂不可签";
    statusEl.textContent = inspection.signable
      ? "已核对完毕，可以签单"
      : `已开单但需复检：${blockedLabel(inspection.blocked_reason)}`;
  } catch (err) {
    statusEl.textContent = `打开失败：${err.message}`;
  }
}

function blockedLabel(reason) {
  return {
    abnormal_strings: "存在异常弦",
    tape_incomplete: "琴带未收完",
    unfinished_release: "有释放事件卡在半路",
    no_releases: "未检测到踏板释放",
  }[reason] || reason || "";
}

function renderSheet(inspection) {
  sheetPanel.hidden = false;
  orderTag.textContent = `#${inspection.order_number}`;
  const badge = inspection.signable
    ? '<span class="badge ok">可签</span>'
    : '<span class="badge bad">需复检</span>';
  summaryEl.innerHTML = `
    <span>开单编号：<b>#${inspection.order_number}</b></span>
    <span>琴号：<b>${inspection.piano_id}</b></span>
    <span>状态：${badge}</span>
    <span>释放次数：<b>${inspection.releases.length}</b></span>
    <span>异常弦：<b>${inspection.anomaly_count}</b></span>
    <span>原始记录：<b>${inspection.record_count}</b> 条</span>
    <span>琴带完整：<b>${inspection.tape_complete ? "是" : "否"}</b></span>
    <span>释放收讫：<b>${inspection.unfinished_release ? "否" : "是"}</b></span>`;
}

function renderPlayback(playback) {
  playPanel.hidden = false;
  const audio = playback.audio;
  const start = audio.start_frame;
  const end = audio.end_frame || start + 1;
  const span = end - start || 1;

  pedalLane.innerHTML = "";
  let prevDown = null;
  let downStart = null;
  for (const point of playback.pedal) {
    if (point.down && !prevDown) {
      downStart = point.frame;
    } else if (!point.down && prevDown && downStart !== null) {
      const seg = document.createElement("div");
      seg.className = "pedal-seg";
      seg.style.left = `${pct(downStart - start, span)}%`;
      seg.style.width = `${pct(point.frame - downStart, span)}%`;
      pedalLane.appendChild(seg);
      downStart = null;
    }
    const mark = document.createElement("div");
    mark.className = "pedal-mark";
    mark.style.left = `${pct(point.frame - start, span)}%`;
    mark.title = `CC64=${point.value} @ ${point.frame}`;
    pedalLane.appendChild(mark);
    prevDown = point.down;
  }

  audioLane.innerHTML = "";
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", "100%");
  svg.setAttribute("height", "44");
  svg.setAttribute("viewBox", `0 0 1000 44`);
  svg.setAttribute("preserveAspectRatio", "none");
  const anomalyLabels = new Set(
    (playback.anomalies || []).map((a) => a.label));
  for (const env of audio.envelopes) {
    const frames = env.frames;
    if (!frames.length) continue;
    const maxAmp = Math.max(...env.amplitudes, 1);
    let d = "";
    env.frames.forEach((frame, i) => {
      const x = pct(frame - start, span) * 10;
      const y = 44 - (env.amplitudes[i] / maxAmp) * 38 - 3;
      d += `${i === 0 ? "M" : "L"}${x.toFixed(2)},${y.toFixed(2)} `;
    });
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    const label = `ch${env.string[0] + 1}.${env.string[1]}.${env.string[2]}`;
    path.setAttribute("class",
      anomalyLabels.has(label) ? "env-path env-anomaly" : "env-path");
    svg.appendChild(path);
  }
  audioLane.appendChild(svg);
}

function renderAnomalies(inspection, playback) {
  const anomalies = inspection.anomalies || [];
  anomPanel.hidden = false;
  anomBody.innerHTML = "";
  const byKey = new Map();
  for (const a of playback.anomalies || []) {
    byKey.set(`${a.pedal_frame}:${a.string.join(":")}`, a);
  }
  if (!anomalies.length) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td colspan="6">未发现异常尾音，全部弦制音正常。</td>`;
    anomBody.appendChild(tr);
    replayBox.hidden = true;
    return;
  }
  for (const a of anomalies) {
    const tr = document.createElement("tr");
    tr.className = "replayable";
    const play = byKey.get(`${a.pedal_frame}:${a.string.join(":")}`);
    tr.innerHTML = `
      <td>ch${a.string[0] + 1}.${a.string[1]}.${a.string[2]}</td>
      <td>${a.pedal_frame}</td>
      <td class="reason-${a.status}">${STATUS_LABEL[a.status] || a.status}</td>
      <td>${a.last_ring_frame ?? "-"}</td>
      <td>${(play?.evidence || []).join(", ")}</td>
      <td>回听 ▶</td>`;
    tr.addEventListener("click", () => showReplay(a, play));
    anomBody.appendChild(tr);
  }
  replayBox.hidden = true;
}

async function showReplay(anomaly, play) {
  const string = anomaly.string;
  const url = `/api/acceptance/${encodeURIComponent(state.pianoId)}/tail` +
    `?pedal_frame=${anomaly.pedal_frame}` +
    `&channel=${string[0]}&key=${string[1]}&index=${string[2]}`;
  try {
    const tail = await getJson(url);
    state.lastTail = tail;
    replayBox.hidden = false;
    replayTitle.textContent =
      `ch${string[0] + 1}.${string[1]}.${string[2]} · 踏板帧 ${anomaly.pedal_frame}` +
      ` · ${STATUS_LABEL[anomaly.status] || anomaly.status}`;
    drawTail(tail);
    replayStatus.textContent =
      `${tail.samples.length} 个拾音样本 · ${tail.start_ms}–${tail.end_ms} ms`;
  } catch (err) {
    replayStatus.textContent = `回听失败：${err.message}`;
  }
}

function drawTail(tail) {
  const ctx = replayCanvas.getContext("2d");
  const W = replayCanvas.width, H = replayCanvas.height;
  ctx.clearRect(0, 0, W, H);
  const start = tail.start_frame, end = tail.end_frame;
  const span = Math.max(1, end - start);
  const maxAmp = Math.max(1, ...tail.samples.map((s) => s.amplitude));
  ctx.strokeStyle = "#26a69a";
  ctx.lineWidth = 2;
  ctx.beginPath();
  tail.samples.forEach((s, i) => {
    const x = ((s.frame - start) / span) * (W - 10) + 5;
    const y = H - (s.amplitude / maxAmp) * (H - 16) - 8;
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();
  // Pedal tail marker
  const px = ((tail.pedal_frame - start) / span) * (W - 10) + 5;
  ctx.strokeStyle = "#ef5350";
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(px, 4);
  ctx.lineTo(px, H - 4);
  ctx.stroke();
  ctx.setLineDash([]);
}

function renderReleases(inspection) {
  releasesPanel.hidden = false;
  releaseBody.innerHTML = "";
  for (const release of inspection.releases) {
    for (const d of release.damped) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${release.pedal_frame}</td>
        <td>ch${release.channel + 1}</td>
        <td>${d.string[1]}.${d.string[2]}</td>
        <td>${d.lift_frame}</td>
        <td>${d.damping_interval ? d.damping_interval[1] : "-"}</td>
        <td>${d.damping_frames ?? "-"}</td>
        <td class="reason-${d.status}">${STATUS_LABEL[d.status] || d.status}</td>`;
      releaseBody.appendChild(tr);
    }
  }
}

async function signSheet() {
  if (!state.pianoId) return;
  signBtn.disabled = true;
  statusEl.textContent = "签单中…";
  try {
    const res = await getJson(
      `/api/acceptance/${encodeURIComponent(state.pianoId)}/sign`,
      { method: "POST" });
    const cert = res.certificate;
    certArea.hidden = false;
    certArea.innerHTML = `
      <h3>已签检验单 #${cert.order_number}</h3>
      <div>制音间隔 ${cert.intervals.length} 条，取证原始记录
        ${cert.evidence_records.length} 条。</div>
      <ul>${cert.intervals.slice(0, 8).map((iv) =>
        `<li>ch${iv.string[0] + 1}.${iv.string[1]}.${iv.string[2]}
           踏板帧 ${iv.pedal_frame} → 尾音末帧 ${iv.last_ring_frame}
           （${iv.frames} 帧）</li>`).join("")}</ul>`;
    statusEl.textContent = `检验单 #${cert.order_number} 已签`;
  } catch (err) {
    statusEl.textContent = `拒签：${err.message}`;
    signBtn.disabled = false;
  }
}

// -- playback ---------------------------------------------------------------

function audioSpan() {
  const audio = state.playback?.audio;
  if (!audio) return null;
  return { start: audio.start_frame, end: audio.end_frame, rate: state.playback.sample_rate };
}

function startPlayback() {
  const span = audioSpan();
  if (!span) return;
  state.playing = true;
  state.playFrom = state.playFrom || span.start;
  state.playStart = performance.now() -
    ((state.playFrom - span.start) / span.rate) * 1000;
  playBtn.textContent = "暂停";
  playhead.style.display = "block";
  state.raf = requestAnimationFrame(tick);
}

function stopPlayback() {
  state.playing = false;
  cancelAnimationFrame(state.raf);
  playBtn.textContent = "播放";
  playhead.style.display = "none";
  state.playFrom = null;
}

function tick() {
  if (!state.playing) return;
  const span = audioSpan();
  if (!span) return;
  const elapsed = (performance.now() - state.playStart) / 1000;
  let frame = span.start + elapsed * span.rate;
  if (frame >= span.end) {
    frame = span.end;
    playhead.style.left = "100%";
    clockEl.textContent = `${(frame / span.rate).toFixed(2)} s`;
    stopPlayback();
    return;
  }
  playhead.style.left = `${pct(frame - span.start, span.end - span.start)}%`;
  clockEl.textContent = `${(frame / span.rate).toFixed(2)} s`;
  state.raf = requestAnimationFrame(tick);
}

function togglePlayback() {
  if (state.playing) {
    const span = audioSpan();
    const elapsed = (performance.now() - state.playStart) / 1000;
    state.playFrom = span.start + elapsed * span.rate;
    stopPlayback();
  } else {
    startPlayback();
  }
}

// Replay an anomalous tail through WebAudio as an amplitude-modulated tone.
function replayTail() {
  const tail = state.lastTail;
  if (!tail || !tail.samples.length) return;
  const ctx = state.audioCtx || (state.audioCtx =
    new (window.AudioContext || window.webkitAudioContext)());
  const seconds = (tail.end_frame - tail.start_frame) / tail.sample_rate;
  const duration = Math.max(0.1, Math.min(seconds, 3));
  const maxAmp = Math.max(1, ...tail.samples.map((s) => s.amplitude));
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = "sine";
  osc.frequency.value = 220;
  const now = ctx.currentTime;
  gain.gain.setValueAtTime(maxAmp ? tail.samples[0].amplitude / maxAmp : 0, now);
  tail.samples.forEach((s) => {
    const t = now + ((s.frame - tail.start_frame) / tail.sample_rate);
    if (t <= now + duration) {
      gain.gain.linearRampToValueAtTime(
        Math.max(0.0001, s.amplitude / maxAmp), t);
    }
  });
  gain.gain.linearRampToValueAtTime(0.0001, now + duration);
  osc.connect(gain).connect(ctx.destination);
  osc.start(now);
  osc.stop(now + duration);
  replayStatus.textContent = `回放中… ${duration.toFixed(2)} s`;
}

openBtn.addEventListener("click", openPiano);
selectEl.addEventListener("change", openPiano);
signBtn.addEventListener("click", signSheet);
playBtn.addEventListener("click", togglePlayback);
replayBtn.addEventListener("click", replayTail);

loadCatalog();
