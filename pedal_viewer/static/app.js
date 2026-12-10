"use strict";

const timelineEl = document.getElementById("timeline");
const pedalBandsEl = document.getElementById("pedal-bands");
const stopOrderEl = document.getElementById("stop-order");
const tableBodyEl = document.querySelector("#note-table tbody");
const statusEl = document.getElementById("status");
const tooltipEl = document.getElementById("tooltip");

let currentData = null;

function pct(frame, endFrame) {
  if (!endFrame) return 0;
  return (frame / endFrame) * 100;
}

function reasonLabel(reason) {
  return {
    lift: "抬手即止",
    pedal_up: "踏板抬起止音",
    restrike: "同键重击截断",
    end_of_take: "乐曲结束",
  }[reason] || reason;
}

function groupBy(items, keyFn) {
  const map = new Map();
  for (const item of items) {
    const key = keyFn(item);
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(item);
  }
  return map;
}

function renderPedal(data) {
  pedalBandsEl.innerHTML = "";
  const byChannel = groupBy(data.pedal, (p) => p.channel);
  const endFrame = data.end_frame;
  for (const [channel, points] of [...byChannel.entries()].sort()) {
    const band = document.createElement("div");
    band.className = "band";
    const label = document.createElement("div");
    label.className = "band-label";
    label.textContent = `通道 ${channel + 1}`;
    const track = document.createElement("div");
    track.className = "band-track";

    let down = false;
    let segStart = 0;
    const flush = (end, cls) => {
      const seg = document.createElement("div");
      seg.className = `band-seg ${cls}`;
      seg.style.left = `${pct(segStart, endFrame)}%`;
      seg.style.width = `${Math.max(0, pct(end, endFrame) - pct(segStart, endFrame))}%`;
      track.appendChild(seg);
    };
    for (const point of points) {
      if (point.down && !down) {
        down = true;
        segStart = point.frame;
      } else if (!point.down && down) {
        down = false;
        flush(point.frame, "down");
      }
    }
    if (down) flush(endFrame, "down");

    band.append(label, track);
    pedalBandsEl.appendChild(band);
  }
}

function renderTimeline(data) {
  timelineEl.innerHTML = "";
  const endFrame = data.end_frame;

  const axis = document.createElement("div");
  axis.className = "axis";
  const tickCount = 10;
  for (let i = 0; i <= tickCount; i++) {
    const frame = Math.round((endFrame * i) / tickCount);
    const tick = document.createElement("div");
    tick.className = "axis-tick";
    tick.style.left = `${pct(frame, endFrame)}%`;
    tick.textContent = `${frame}`;
    axis.appendChild(tick);
  }
  timelineEl.appendChild(axis);

  const lanes = groupBy(data.notes, (n) => `${n.channel}:${n.key}`);
  const sortedKeys = [...lanes.keys()].sort((a, b) => {
    const [ca, ka] = a.split(":").map(Number);
    const [cb, kb] = b.split(":").map(Number);
    return ca - cb || ka - kb;
  });

  for (const laneKey of sortedKeys) {
    const [channel, key] = laneKey.split(":").map(Number);
    const lane = document.createElement("div");
    lane.className = "lane";
    const label = document.createElement("div");
    label.className = "lane-label";
    label.textContent = `ch${channel + 1} · ${key}`;
    const track = document.createElement("div");
    track.className = "lane-track";

    for (const note of lanes.get(laneKey)) {
      const bar = document.createElement("div");
      bar.className = "note-bar";
      bar.style.left = `${pct(note.start_frame, endFrame)}%`;
      const right = note.stop_frame ?? endFrame;
      bar.style.width = `${Math.max(0.4, pct(right, endFrame) - pct(note.start_frame, endFrame))}%`;
      attachTooltip(bar, note);
      track.appendChild(bar);

      if (note.lift_frame !== null && note.lift_frame !== note.stop_frame) {
        const lift = document.createElement("div");
        lift.className = "mark lift";
        lift.style.left = `${pct(note.lift_frame, endFrame)}%`;
        attachTooltip(lift, note, "手指抬起");
        track.appendChild(lift);
      }
      if (note.stop_frame !== null) {
        const stop = document.createElement("div");
        stop.className = "mark stop";
        stop.style.left = `${pct(note.stop_frame, endFrame)}%`;
        attachTooltip(stop, note, "实际止音");
        track.appendChild(stop);
      }
    }

    lane.append(label, track);
    timelineEl.appendChild(lane);
  }
}

function attachTooltip(el, note, prefix) {
  el.addEventListener("mouseenter", (event) => {
    tooltipEl.hidden = false;
    tooltipEl.innerHTML = `
      <div><b>${prefix ? prefix + " · " : ""}音符 #${note.id}</b>
        (ch${note.channel + 1}, key ${note.key})</div>
      <div>按下: tick ${note.start_tick} / 帧 ${note.start_frame}</div>
      <div>抬起: tick ${note.lift_tick ?? "-"} / 帧 ${note.lift_frame ?? "-"}</div>
      <div>止音: tick ${note.stop_tick ?? "-"} / 帧 ${note.stop_frame ?? "-"}</div>
      <div>原因: ${reasonLabel(note.stop_reason)}</div>`;
    moveTooltip(event);
  });
  el.addEventListener("mousemove", moveTooltip);
  el.addEventListener("mouseleave", () => { tooltipEl.hidden = true; });
}

function moveTooltip(event) {
  tooltipEl.style.left = `${event.clientX + 14}px`;
  tooltipEl.style.top = `${event.clientY + 14}px`;
}

function renderStopOrder(data) {
  stopOrderEl.innerHTML = "";
  const notesById = new Map(data.notes.map((n) => [n.id, n]));
  for (const id of data.stop_order) {
    const note = notesById.get(id);
    const li = document.createElement("li");
    li.innerHTML = `<b>#${id}</b> ch${note.channel + 1} key ${note.key}
      @ tick ${note.stop_tick} / 帧 ${note.stop_frame}
      <span class="reason-${note.stop_reason}">${reasonLabel(note.stop_reason)}</span>`;
    stopOrderEl.appendChild(li);
  }
}

function renderTable(data) {
  tableBodyEl.innerHTML = "";
  for (const note of data.notes) {
    const tr = document.createElement("tr");
    const gap = note.stop_tick !== null && note.lift_tick !== null
      ? note.stop_tick - note.lift_tick : "";
    tr.innerHTML = `
      <td>${note.id}</td>
      <td>${note.channel + 1}</td>
      <td>${note.key}</td>
      <td>${note.velocity}</td>
      <td>${note.start_tick}</td>
      <td>${note.lift_tick ?? "-"} / ${note.lift_frame ?? "-"}</td>
      <td>${note.stop_tick ?? "-"} / ${note.stop_frame ?? "-"}</td>
      <td class="reason-${note.stop_reason}">${reasonLabel(note.stop_reason)}</td>
      <td>${gap}</td>`;
    tableBodyEl.appendChild(tr);
  }
}

function renderAll(data) {
  currentData = data;
  renderPedal(data);
  renderTimeline(data);
  renderStopOrder(data);
  renderTable(data);
}

async function load() {
  const sampleRate = document.getElementById("sample-rate").value;
  const chunk = document.getElementById("chunk-size").value;
  statusEl.textContent = "加载中…";
  const url = `/api/rehearsal?sample_rate=${encodeURIComponent(sampleRate)}`;
  const res = await fetch(url);
  if (!res.ok) {
    statusEl.textContent = `加载失败: ${res.status}`;
    return;
  }
  const base = await res.json();
  let data = base;
  if (chunk !== "0") {
    const midiRes = await fetch("/api/rehearsal/midi");
    if (midiRes.ok) {
      const midiBytes = await midiRes.arrayBuffer();
      const analyzeRes = await fetch(
        `/api/analyze?chunk=${encodeURIComponent(chunk)}&sample_rate=${sampleRate}`,
        { method: "POST", body: midiBytes });
      if (!analyzeRes.ok) {
        statusEl.textContent = `流式解析失败: ${analyzeRes.status}`;
        return;
      }
      data = await analyzeRes.json();
    }
  }
  renderAll(data);
  statusEl.textContent =
    `${data.notes.length} 个音符 · ${data.pedal.length} 条踏板记录 · ` +
    `${chunk === "0" ? "整段读取" : "分块喂入 (" + chunk + ")"}`;
}

document.getElementById("reload").addEventListener("click", load);
document.getElementById("sample-rate").addEventListener("change", load);
document.getElementById("chunk-size").addEventListener("change", load);
load();
