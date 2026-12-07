// Dashboard of the factory fire safety system (PLAN §8).
// It only displays messages and publishes control messages: no decision logic, thresholds or metrics.
// MQTT client: MQTT.js 5.x browser build, vendored as mqtt.min.js
// (downloaded from https://unpkg.com/mqtt@5/dist/mqtt.min.js).
"use strict";

const BROKER_URL = `ws://${location.hostname}:9001`;
const SRC = "dashboard";
const CHART_WINDOW_S = 300;
const EVENT_LOG_SIZE = 200;
const RENDER_PERIOD_MS = 500;
const CHART_METRICS = ["t_max", "o3", "co", "h2", "i_leak", "phase_asymmetry"];
const CHART_COLORS = ["#c0392b", "#8e44ad", "#2c3e50", "#16a085", "#d35400", "#2980b9"];
const SUBSCRIPTIONS = [
    "sim/clock",
    "block/+/status",
    "block/+/machine/+/status",
    "health/+/verdict",
    "trace/+",
    "factory/status",
    "factory/emergency",
    "factory/operator/request",
    "factory/brief/+",
];

const state = { clock: null, runId: "" };
resetRun();
let dirty = true;

function resetRun() {
    Object.assign(state, {
        zones: {},
        machines: {},
        history: {},
        verdicts: {},
        factory: null,
        emergency: null,
        request: null,
        brief: null,
        events: [],
        lastText: {},
    });
}

// MQTT
const client = mqtt.connect(BROKER_URL, {
    clientId: `dashboard-${Math.random().toString(16).slice(2, 10)}`,
    clean: true,
    reconnectPeriod: 2000,
});
client.on("connect", () => {
    setConnection(true);
    client.subscribe(SUBSCRIPTIONS, { qos: 0 });
});
client.on("close", () => setConnection(false));
client.on("message", (topic, raw) => {
    let payload;
    try {
        payload = JSON.parse(typeof raw === "string" ? raw : new TextDecoder().decode(raw));
    } catch {
        return;
    }
    onMessage(topic, payload);
});

function onMessage(topic, p) {
    const parts = topic.split("/");
    if (topic === "sim/clock") {
        if (p.run_id && p.run_id !== state.runId) {
            resetRun();
            state.runId = p.run_id;
        }
        state.clock = p;
    } else if (state.runId && p.run_id !== state.runId) {
        return; // late message of a previous run
    } else if (parts[0] === "block" && parts[2] === "machine") {
        const ref = `${parts[1]}.${parts[3]}`;
        state.machines[ref] = p;
        addHistory(ref, p);
    } else if (parts[0] === "block") {
        state.zones[parts[1]] = p;
    } else if (parts[0] === "health") {
        state.verdicts[parts[1]] = p;
    } else if (parts[0] === "trace") {
        addEvent(p);
    } else if (topic === "factory/status") {
        state.factory = p;
    } else if (topic === "factory/emergency") {
        state.emergency = p;
    } else if (topic === "factory/operator/request") {
        state.request = p;
    } else if (parts[0] === "factory" && parts[1] === "brief") {
        state.brief = p;
    }
    dirty = true;
}

function addHistory(ref, status) {
    const history = state.history[ref] || (state.history[ref] = []);
    history.push({ t: status.sim_time, features: status.features || {} });
    while (history.length && history[0].t < status.sim_time - CHART_WINDOW_S) {
        history.shift();
    }
}

function addEvent(trace) {
    const proposal = trace.proposal || {};
    const text = trace.error ? `decision error: ${trace.error}` : proposal.reason || proposal.origin_and_spread;
    if (!text || state.lastText[trace.src] === text) {
        return; // traces repeat the same decision periodically; show changes only
    }
    state.lastText[trace.src] = text;
    state.events.unshift({ t: trace.sim_time, src: trace.src, text, rejections: trace.guard_rejections || [] });
    state.events.length = Math.min(state.events.length, EVENT_LOG_SIZE);
}

// Publishing (payloads match the Pydantic models of firesafety.common.messages)
function uuid() {
    if (window.crypto && crypto.randomUUID) {
        return crypto.randomUUID();
    }
    const b = crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

function publish(topic, fields) {
    const envelope = {
        msg_id: uuid(),
        ts: new Date().toISOString(),
        sim_time: state.clock ? state.clock.sim_time : 0,
        run_id: state.clock ? state.clock.run_id : "",
        src: SRC,
        schema_ver: "1",
    };
    client.publish(topic, JSON.stringify({ ...envelope, ...fields }), { qos: 1, retain: false });
}

function $(selector) {
    return document.querySelector(selector);
}

$("#btn-start").addEventListener("click", () => {
    const scenario = $("#scenario").value.trim();
    if (!scenario) {
        return;
    }
    const seed = parseInt($("#seed").value, 10) || 1;
    const speed = parseFloat($("#speed").value) || 1;
    publish("sim/control", { action: "load", scenario_id: scenario, seed, speed });
    publish("sim/control", { action: "start" });
});
$("#btn-speed").addEventListener("click", () => {
    publish("sim/control", { action: "set_speed", speed: parseFloat($("#speed").value) || 1 });
});
$("#btn-stop").addEventListener("click", () => publish("sim/control", { action: "stop" }));
$("#btn-veto").addEventListener("click", () => {
    if (state.request) {
        publish("operator/veto", { request_id: state.request.request_id });
    }
});
$("#blocks").addEventListener("click", (event) => {
    const block = event.target.dataset && event.target.dataset.reset;
    if (block) {
        publish("operator/reset", { target: block });
    }
});
$("#chart-machine").addEventListener("change", () => {
    dirty = true;
});

// Rendering
function esc(value) {
    return String(value ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

function num(value, digits = 1) {
    return typeof value === "number" ? value.toFixed(digits) : "-";
}

function badge(value) {
    return value ? `<span class="badge v-${esc(value)}">${esc(value)}</span>` : "-";
}

function table(selector, header, rows) {
    const head = `<tr>${header.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>`;
    const body = rows.map((cells) => `<tr>${cells.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
    $(selector).innerHTML = head + body;
}

function setConnection(ok) {
    const el = $("#connection");
    el.textContent = ok ? `connected to ${BROKER_URL}` : "disconnected";
    el.className = ok ? "status-ok" : "status-bad";
}

function renderClock() {
    const c = state.clock;
    if (!c) {
        return;
    }
    $("#clock").textContent =
        `${c.scenario_id || "no scenario"} | run ${c.run_id || "-"} | ${c.state} | t = ${num(c.sim_time, 0)} s | speed ${c.speed}`;
}

function renderFactory() {
    const f = state.factory;
    const e = state.emergency;
    if (!f && !e) {
        return;
    }
    const utilities = e ? Object.entries(e.utilities).map(([b, u]) => `${esc(b)}: ${badge(u)}`).join(" ") : "-";
    $("#factory").innerHTML = [
        `State: ${badge(f && f.system_state)}`,
        `Incident: ${esc((e && e.incident_id) || "-")}`,
        `Evacuation: ${badge(e && e.evacuation_mode)} ${esc(e && e.evacuate_blocks.length ? e.evacuate_blocks.join(", ") : "")}`,
        `Utilities: ${utilities}`,
        `Fire brigade called: ${e && e.psp_called ? "yes" : "no"}`,
    ].join("<br>");
}

function renderBanner() {
    const r = state.request;
    const banner = $("#a4-banner");
    if (!r) {
        banner.className = "banner hidden";
        return;
    }
    const now = state.clock ? state.clock.sim_time : 0;
    const pending = r.state === "pending";
    const left = pending ? ` (in ${num(Math.max(0, r.deadline_sim_time - now), 0)} s)` : "";
    $("#a4-text").textContent =
        `A4 full evacuation ${r.state}: ${r.reason}. Deadline t = ${num(r.deadline_sim_time, 0)} s${left}`;
    $("#btn-veto").disabled = !pending;
    banner.className = `banner banner-${r.state}`;
}

function renderBlocks() {
    const rows = Object.keys(state.zones).sort().map((b) => {
        const z = state.zones[b];
        const origin = z.fire_origin ? `${esc(z.fire_origin.machine_id)} (${num(z.fire_origin.confidence, 2)})` : "-";
        const actions = (z.actions || []).map((a) => `${esc(a.cmd)} ${esc(a.target)}: ${esc(a.result || "pending")}`);
        return [
            esc(b),
            badge(z.system_state),
            num(z.state_since, 0),
            badge(z.zone_risk),
            esc(z.incident_id || "-"),
            z.fire_detected ? `yes, ${origin}` : "no",
            esc(z.hvac_mode),
            esc(z.occupancy),
            esc((z.man_down_ids || []).join(", ") || "-"),
            actions.join("<br>") || "-",
            esc(z.reason),
            `<button data-reset="${esc(b)}">Reset</button>`,
        ];
    });
    table(
        "#blocks",
        ["Block", "State", "Since", "Zone risk", "Incident", "Fire", "HVAC", "People", "Man down", "Actions", "Reason", ""],
        rows,
    );
}

function renderMachines() {
    const refs = Object.keys(state.machines).sort();
    const rows = refs.map((ref) => {
        const m = state.machines[ref];
        return [
            esc(ref),
            badge(m.risk_level),
            esc(m.risk_score),
            esc(m.fire_class_hint || "-"),
            badge(m.isolation_state),
            `${esc(m.derate_percent)} %`,
            badge(m.suppression_state),
            esc(m.discharges_left),
            esc((m.machine_sources || []).join(", ") || "-"),
            esc((m.degraded_inputs || []).join(", ") || "-"),
            esc(m.reason),
        ];
    });
    table(
        "#machines",
        ["Machine", "Level", "Score", "Fire class", "Power", "Derate", "Suppression", "Discharges", "Sources",
            "Degraded inputs", "Reason"],
        rows,
    );
    const select = $("#chart-machine");
    if (select.options.length !== refs.length) {
        const selected = select.value;
        select.innerHTML = refs.map((ref) => `<option>${esc(ref)}</option>`).join("");
        select.value = refs.includes(selected) ? selected : refs[0] || "";
    }
}

function renderVerdicts() {
    const rows = Object.keys(state.verdicts).sort().map((node) => {
        const v = state.verdicts[node];
        return [esc(node), badge(v.verdict), num(v.quality, 2), esc(v.reason)];
    });
    table("#verdicts", ["Node", "Verdict", "Quality", "Reason"], rows);
}

function renderEvents() {
    $("#events").innerHTML = state.events.map((e) => {
        const rejected = e.rejections.length ? `<div class="rejected">rejected: ${esc(e.rejections.join("; "))}</div>` : "";
        return `<li><span class="time">t = ${num(e.t, 0)} s</span> <b>${esc(e.src)}</b>: ${esc(e.text)}${rejected}</li>`;
    }).join("");
}

function renderBrief() {
    const b = state.brief;
    if (!b) {
        $("#brief").textContent = "no brief";
        return;
    }
    const summary = (b.suppression_summary || [])
        .map((s) => `${s.machine} ${s.agent}: ${s.discharges_used} used, ${s.discharges_left} left`);
    $("#brief").innerHTML = [
        `<p class="brief-text">${esc(b.origin_and_spread)}</p>`,
        `Origin: ${esc(b.origin.block)} ${esc(b.origin.machine || "")} ${esc(b.origin.fire_class || "")}`,
        `Affected blocks: ${esc(b.affected_blocks.join(", ") || "-")}`,
        `Missing persons: ${esc(b.missing_persons_count)}; man down: ${esc(b.man_down_ids.join(", ") || "-")}`,
        `Energized: ${esc(b.energized_circuits.join(", ") || "-")}`,
        `Hazmat: ${esc(b.hazmat_inventory.join(", ") || "-")}`,
        `Suppression: ${esc(summary.join("; ") || "-")}`,
    ].join("<br>");
}

function renderChart() {
    const canvas = $("#chart");
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const history = state.history[$("#chart-machine").value] || [];
    const left = 70;
    const plotWidth = canvas.width - left - 10;
    const panelHeight = canvas.height / CHART_METRICS.length;
    const tEnd = history.length ? history[history.length - 1].t : CHART_WINDOW_S;
    const tStart = tEnd - CHART_WINDOW_S;
    ctx.font = "12px sans-serif";
    CHART_METRICS.forEach((name, i) => {
        const top = i * panelHeight;
        const points = history
            .filter((s) => typeof s.features[name] === "number")
            .map((s) => [s.t, s.features[name]]);
        ctx.strokeStyle = "#ddd";
        ctx.strokeRect(left, top + 4, plotWidth, panelHeight - 8);
        ctx.fillStyle = "#333";
        const last = points.length ? ` ${num(points[points.length - 1][1], 2)}` : "";
        ctx.fillText(`${name}${last}`, 4, top + 18);
        if (points.length < 2) {
            return;
        }
        const values = points.map((p) => p[1]);
        let min = Math.min(...values);
        let max = Math.max(...values);
        if (max - min < 1e-9) {
            min -= 1;
            max += 1;
        }
        ctx.fillStyle = "#777";
        ctx.fillText(num(max, 1), 4, top + 34);
        ctx.fillText(num(min, 1), 4, top + panelHeight - 8);
        ctx.beginPath();
        points.forEach(([t, v], k) => {
            const x = left + ((t - tStart) / CHART_WINDOW_S) * plotWidth;
            const y = top + 6 + (1 - (v - min) / (max - min)) * (panelHeight - 12);
            if (k === 0) {
                ctx.moveTo(x, y);
            } else {
                ctx.lineTo(x, y);
            }
        });
        ctx.strokeStyle = CHART_COLORS[i % CHART_COLORS.length];
        ctx.lineWidth = 1.5;
        ctx.stroke();
    });
}

setInterval(() => {
    if (!dirty) {
        return;
    }
    dirty = false;
    renderClock();
    renderFactory();
    renderBanner();
    renderBlocks();
    renderMachines();
    renderVerdicts();
    renderEvents();
    renderBrief();
    renderChart();
}, RENDER_PERIOD_MS);