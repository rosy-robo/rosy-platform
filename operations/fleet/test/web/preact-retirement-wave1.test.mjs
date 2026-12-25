import test from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";

register("./resolve-console-assets.mjs", import.meta.url);
if (typeof globalThis.navigator === "undefined") {
  Object.defineProperty(globalThis, "navigator", { value: { userAgent: "node" }, configurable: true });
}
if (typeof globalThis.CustomEvent === "undefined") {
  globalThis.CustomEvent = class CustomEvent extends (globalThis.Event || Object) {
    constructor(type, init = {}) { super(type, init); this.detail = init?.detail ?? null; }
  };
}

const { batteryMeterState, createBatteryMeter, patchBatteryMeter, createCockpitHud } =
  await import("/console/assets/cockpit-telemetry.js");
const { rosterPower, createRosterSummary } =
  await import("/console/assets/roster-presentation.js");
const { runReason, createCellJobPanel } =
  await import("/console/assets/cell-job-panel.js");
const { activeCellWorkRows, createCellContextPanel } =
  await import("/console/assets/cell-context-panel.js");
const { renderIncidentClearBody } =
  await import("/console/assets/arm-incident-clear.js");
const { createRobot3dHost, createTelemetryChartHost, renderPanelKvList } =
  await import("/console/assets/cockpit-hosts.js");
const { createCellCockpitStage, normalizeWorkcellObservations } =
  await import("/console/assets/cell-cockpit-stage.js");
const { createRosterWorkspace } =
  await import("/console/assets/roster-workspace.js");
const { applyUnitScope } =
  await import("/console/assets/unit-scope.js");
const { createSelection } =
  await import("/console/assets/selection.js");

function createFakeDom() {
  class FakeNode {
    constructor(tag) {
      this.tagName = String(tag).toUpperCase();
      this.localName = String(tag).toLowerCase();
      this.nodeType = 1;
      this.className = "";
      this.childNodes = [];
      this.attrs = {};
      this.dataset = {};
      this.listeners = {};
      this.parentNode = null;
      this.hidden = false;
      this.disabled = false;
      this.checked = false;
      this.open = false;
      this.value = "";
      this.tabIndex = 0;
      this.id = "";
      this.classList = {
        add: (...names) => {
          const cur = new Set(this.className.split(/\s+/).filter(Boolean));
          for (const n of names) cur.add(n);
          this.className = [...cur].join(" ");
        },
        remove: (...names) => {
          const drop = new Set(names);
          this.className = this.className.split(/\s+/).filter((n) => n && !drop.has(n)).join(" ");
        },
        contains: (name) => this.className.split(/\s+/).includes(name),
        toggle: (name, force) => {
          const on = force === undefined ? !this.classList.contains(name) : Boolean(force);
          if (on) this.classList.add(name);
          else this.classList.remove(name);
          return on;
        },
      };
    }
    get children() { return this.childNodes.filter((c) => c && c.nodeType === 1); }
    get childElementCount() { return this.children.length; }
    get firstChild() { return this.childNodes[0] || null; }
    get firstElementChild() { return this.children[0] || null; }
    get textContent() { return this.childNodes.map((c) => (c.nodeType === 3 ? c.data : c.textContent)).join(""); }
    set textContent(v) {
      for (const c of this.childNodes) if (c.nodeType === 1) c.parentNode = null;
      this.childNodes = v === "" || v == null ? [] : [{ nodeType: 3, data: String(v) }];
    }
    _insert(child, before = null) {
      if (child == null) return null;
      const node = typeof child === "string" || typeof child === "number"
        ? { nodeType: 3, data: String(child) }
        : child;
      if (node.parentNode) node.parentNode.removeChild(node);
      if (node.nodeType === 1) node.parentNode = this;
      const idx = before ? this.childNodes.indexOf(before) : -1;
      if (idx >= 0) this.childNodes.splice(idx, 0, node);
      else this.childNodes.push(node);
      return node;
    }
    append(...nodes) { for (const n of nodes) this._insert(n); }
    prepend(...nodes) { for (let i = nodes.length - 1; i >= 0; i -= 1) this._insert(nodes[i], this.childNodes[0] || null); }
    insertBefore(n, before) { return this._insert(n, before || null); }
    removeChild(n) {
      const idx = this.childNodes.indexOf(n);
      if (idx >= 0) { this.childNodes.splice(idx, 1); if (n.nodeType === 1) n.parentNode = null; }
      return n;
    }
    replaceChildren(...nodes) {
      for (const c of this.childNodes) if (c.nodeType === 1) c.parentNode = null;
      this.childNodes = [];
      this.append(...nodes);
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }
    hasAttribute(k) { return Object.hasOwn(this.attrs, k); }
    removeAttribute(k) { delete this.attrs[k]; }
    toggleAttribute(k, force) {
      const on = force === undefined ? !this.hasAttribute(k) : Boolean(force);
      if (on) this.setAttribute(k, "");
      else this.removeAttribute(k);
      return on;
    }
    remove() { this.parentNode?.removeChild(this); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    querySelectorAll(sel) {
      const s = sel.replace(/^:scope\s*>\s*/, "");
      const directOnly = sel.startsWith(":scope >");
      const out = [];
      for (const c of this.children) {
        let hit = false;
        if (s.startsWith(".")) hit = c.classList.contains(s.slice(1));
        else {
          const m = s.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
          if (m) hit = m[2] === undefined ? c.hasAttribute(m[1]) : c.getAttribute(m[1]) === m[2];
        }
        if (hit) out.push(c);
        if (!directOnly) out.push(...c.querySelectorAll(s));
      }
      return out;
    }
    focus() {}
    scrollIntoView() {}
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
    dispatch(type, event = {}) {
      for (const fn of this.listeners[type] || []) fn({ target: this, currentTarget: this, stopPropagation() {}, ...event });
    }
  }
  const byId = new Map();
  const pathbar = new FakeNode("div");
  pathbar.className = "ui-pathbar";
  const docEl = new FakeNode("html");
  const slots = new Map();
  const doc = {
    documentElement: docEl,
    hidden: false,
    createElement: (tag) => new FakeNode(tag),
    createElementNS: (_ns, tag) => new FakeNode(tag),
    querySelector: (sel) => {
      if (sel === ".fleet-workspace > .ui-pathbar") return pathbar;
      const m = sel.match(/^\[data-decision-slot="([^"]+)"\]$/);
      if (m) return slots.get(m[1]) || null;
      return null;
    },
    addEventListener() {},
    removeEventListener() {},
    activeElement: null,
  };
  const findAll = (root, pred, out = []) => {
    if (!root || root.nodeType !== 1) return out;
    if (pred(root)) out.push(root);
    for (const c of root.children) findAll(c, pred, out);
    return out;
  };
  return { FakeNode, doc, pathbar, byId, slots, findAll };
}

function installDom(t) {
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevCss = globalThis.CSS;
  const prevRaf = globalThis.requestAnimationFrame;
  const prevCaf = globalThis.cancelAnimationFrame;
  const prevDpr = globalThis.devicePixelRatio;
  const prevMm = globalThis.matchMedia;
  const dom = createFakeDom();
  const mm = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
  globalThis.document = dom.doc;
  globalThis.window = {
    matchMedia: mm,
    devicePixelRatio: 1,
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  globalThis.CSS = { escape: (s) => String(s) };
  globalThis.requestAnimationFrame = () => 1;
  globalThis.cancelAnimationFrame = () => {};
  globalThis.devicePixelRatio = 1;
  globalThis.matchMedia = mm;
  t.after(() => {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.CSS = prevCss;
    globalThis.requestAnimationFrame = prevRaf;
    globalThis.cancelAnimationFrame = prevCaf;
    globalThis.devicePixelRatio = prevDpr;
    globalThis.matchMedia = prevMm;
  });
  return dom;
}

test("batteryMeterState, createBatteryMeter, patchBatteryMeter, and createCockpitHud work via pure DOM", (t) => {
  const { FakeNode, pathbar, findAll } = installDom(t);
  assert.deepEqual(batteryMeterState({ percent: 42, charging: true, online: true }), {
    tone: "good",
    charging: true,
    meter: "42%",
  });

  const meter = createBatteryMeter({ percent: 12, charging: false, online: true });
  assert.equal(meter.className, "batt-meter");
  assert.equal(meter.dataset.tone, "crit");
  assert.equal(meter.dataset.battCharging, "false");
  assert.equal(meter.firstElementChild.getAttribute("data-meter"), "12%");

  patchBatteryMeter(meter, { percent: 85, charging: true, online: true });
  assert.equal(meter.dataset.tone, "good");
  assert.equal(meter.dataset.battCharging, "true");
  assert.equal(meter.firstElementChild.getAttribute("data-meter"), "85%");

  const nodes = { "critical-list": new FakeNode("ul"), "warning-list": new FakeNode("ul") };
  const hud = createCockpitHud({ el: (id) => nodes[id] || (nodes[id] = pathbar.children.find((c) => c.id === id) || null) });
  hud.update({
    robots: [{
      robot_id: "r1",
      online: true,
      power_health_age_s: 0.2,
      power_health: { battery: { evidence: "fresh", percent: 25, sample_age_s: 0.2, stale_after_s: 5 } },
      state: { safety: { estop: false } },
    }],
    anchors: [],
    receivedAtMs: Date.now(),
    stateLoaded: true,
    stateUnavailable: false,
  });
  const hudEl = pathbar.children.find((c) => c.id === "cockpit-hud");
  assert.ok(hudEl);
  const battCell = findAll(hudEl, (n) => n.dataset.hudKey === "battery")[0];
  assert.ok(battCell);
  assert.equal(findAll(battCell, (n) => n.className === "batt-meter").length, 1);
  assert.match(battCell.textContent, /25%/);
});

test("rosterPower and createRosterSummary build pure-DOM summary cards with battery meter and details toggle", (t) => {
  const { FakeNode, findAll } = installDom(t);
  const expandedMoreIds = new Set();
  const robot = {
    robot_id: "rosy_01",
    online: true,
    state_age_s: 0.1,
    power_health_age_s: 0.1,
    power_health: {
      battery: {
        evidence: "fresh",
        percent: 65,
        sample_age_s: 0.1,
        stale_after_s: 5,
        charging_state: "confirmed",
        charging_evidence_age_s: 0.1,
      },
    },
    state: { safety: { estop: false }, navigation: "IDLE" },
  };
  const view = { colors: ["#111"], receivedAtMs: Date.now(), stateUnavailable: false, robotNames: { rosy_01: "로지 1호" } };
  const power = rosterPower(view, robot, Date.now());
  assert.equal(power.percent, 65);
  assert.equal(power.chargingConfirmed, true);

  const summary = createRosterSummary({
    view,
    attentionItems: () => [{ severity: "warn", text: ": 앞쪽 확인" }, { severity: "warn", text: ": 추가 근거" }],
    motorHealth: { summary: () => new FakeNode("span") },
    expandedMoreIds,
  });
  const card = summary(robot, 0);
  assert.equal(card.dataset.robotId, "rosy_01");
  const battTag = findAll(card, (n) => n.getAttribute("data-fact") === "battery")[0];
  assert.ok(battTag);
  assert.match(battTag.textContent, /65%/);
  const battMeter = findAll(battTag, (n) => n.className === "batt-meter")[0];
  assert.equal(battMeter.dataset.battCharging, "true");

  const details = findAll(card, (n) => n.tagName === "DETAILS")[0];
  assert.ok(details);
  details.open = true;
  details.dispatch("toggle");
  assert.equal(expandedMoreIds.has("rosy_01"), true);
});

test("runReason and createCellJobPanel render pure-DOM controls and preserve form inputs across refreshes", async (t) => {
  const { findAll } = installDom(t);
  assert.match(runReason({ arm: "arm_a", mode: "act", model: "", maxChunks: 1, dryRun: true, proposer: "op2" }), /모델/);

  const calls = [];
  const call = async (path, opts = {}) => {
    calls.push([opts.method || "GET", path]);
    if (path.endsWith("/options")) return { arms: ["arm_a", "arm_b"], models: [{ id: "m1", label: "Model 1" }] };
    if (path.endsWith("/readiness")) return { arms: { arm_a: { folded: true }, arm_b: { folded: false } } };
    return { id: "j9" };
  };
  const panel = createCellJobPanel({ call });
  await panel.refresh();
  const root1 = panel.view();
  assert.equal(root1.getAttribute("data-cell-jobs"), "");
  const proposerInput = findAll(root1, (n) => n.getAttribute("aria-label") === "제안자")[0];
  const runBtn = findAll(root1, (n) => n.getAttribute("data-job") === "cell_policy_drive")[0];
  assert.equal(runBtn.disabled, true);
  assert.match(runBtn.getAttribute("reason"), /제안자/);

  proposerInput.value = "proposer-b";
  proposerInput.dispatch("input");
  const modelSelect = findAll(root1, (n) => n.getAttribute("aria-label") === "모델")[0];
  modelSelect.value = "m1";
  modelSelect.dispatch("change");

  const root2 = panel.view();
  assert.equal(root2, root1);
  assert.equal(runBtn.disabled, false);
  const safeHomeBtn = findAll(root2, (n) => n.getAttribute("data-job") === "safe_home")[0];
  assert.ok(safeHomeBtn);
  assert.equal(safeHomeBtn.disabled, false);
  safeHomeBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(calls.at(-1), ["POST", "/api/fleet/cells/cell_ab/jobs/safe_home"]);
});

test("activeCellWorkRows, renderIncidentClearBody, and createCellContextPanel render and submit in pure DOM", async (t) => {
  const { FakeNode, findAll } = installDom(t);
  const filtered = activeCellWorkRows([
    { source: "cell_job", source_id: "j1", status: "PROPOSED", visible_state: "approval_pending" },
    { source: "mission", source_id: "m1", status: "COMPLETED", visible_state: "ended" },
    { source: "trip", source_id: "t1", status: "RUNNING", visible_state: "in_progress" },
  ]);
  assert.deepEqual(filtered.map((r) => r.source_id), ["j1"]);

  const host = new FakeNode("section");
  const clearedCalls = [];
  const admitted = [];
  const view = {
    workcellObs: {
      arms: [{
        id: "arm_a",
        sourceId: "arm_a_follower",
        label: "팔 A",
        openIncidents: [{ incident_id: "inc1", state: "open", decision: { hold: true, reason: "a person checks the arm (jaws)" } }],
        homeRecoveries: [],
      }],
    },
  };
  const call = async (path, opts = {}) => {
    if (path === "/api/fleet/work") {
      return { rows: [{ source: "mission", source_id: "m_prop", device_id: "cell_ab", status: "PROPOSED", visible_state: "approval_pending" }] };
    }
    if (path === "/api/fleet/dispatch-control") return { paused: false, generation: 4 };
    if (path.endsWith("/admit")) { admitted.push(path); return {}; }
    if (path.endsWith("/options")) return { arms: ["arm_a"], models: [] };
    if (path.endsWith("/readiness")) return { arms: { arm_a: { folded: true } } };
    return {};
  };
  const ctx = createCellContextPanel({
    scope: { onDispose() {}, capture: () => ({ signal: undefined }) },
    call,
    view,
    auth: { locked: false },
    host,
    isStageActive: () => true,
    isOperator: () => true,
    onClearIncident: async (arm, incident, payload) => {
      clearedCalls.push([arm.sourceId, incident.incident_id, payload]);
      return { holdCleared: false };
    },
  });
  await ctx.refresh(undefined, { force: true });
  assert.equal(host.hidden, false);
  const expandBtn = findAll(host, (n) => n.tagName === "UI-BUTTON" && n.hasAttribute("aria-expanded"))[0];
  assert.equal(expandBtn.getAttribute("aria-expanded"), "false");
  expandBtn.dispatch("click");
  assert.equal(expandBtn.getAttribute("aria-expanded"), "true");

  const clearBox = findAll(host, (n) => n.hasAttribute("data-arm-incident-clear"))[0];
  assert.ok(clearBox);
  const check = findAll(clearBox, (n) => n.tagName === "INPUT" && n.type === "checkbox")[0];
  const confirmBtn = findAll(clearBox, (n) => n.tagName === "UI-BUTTON")[0];
  assert.equal(confirmBtn.disabled, true);
  check.checked = true;
  check.dispatch("change");
  assert.equal(confirmBtn.disabled, false);
  confirmBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(clearedCalls.length, 1);
  assert.equal(clearedCalls[0][1], "inc1");

  const admitBtn = findAll(host, (n) => n.tagName === "UI-BUTTON" && n.textContent.includes("실행 승인"))[0];
  assert.ok(admitBtn);
  admitBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(admitted, ["/api/fleet/missions/m_prop/admit"]);

  // Direct check on renderIncidentClearBody next_step mode
  const stepHost = new FakeNode("div");
  renderIncidentClearBody(stepHost, {
    arm: { id: "arm_a", sourceId: "arm_a_follower" },
    incident: { incident_id: "i2", event_kind: "home_recovery", decision: { hold: true } },
    clearReason: "",
    onClearIncident: async () => ({}),
  });
  assert.equal(findAll(stepHost, (n) => n.hasAttribute("data-arm-incident-step")).length, 1);
});

test("collapsing and re-expanding an arm incident resets confirmation checkbox and stale state", async (t) => {
  const { FakeNode, findAll } = installDom(t);
  const host = new FakeNode("section");
  const view = {
    workcellObs: {
      arms: [{
        id: "arm_a",
        sourceId: "arm_a_follower",
        label: "팔 A",
        openIncidents: [{ incident_id: "inc1", state: "open", decision: { hold: true, reason: "a person checks the arm (jaws)" } }],
        homeRecoveries: [],
      }],
    },
  };
  const call = async (path) => {
    if (path === "/api/fleet/work") return { rows: [] };
    if (path.endsWith("/options")) return { arms: ["arm_a"], models: [] };
    if (path.endsWith("/readiness")) return { arms: { arm_a: { folded: true } } };
    return {};
  };
  const ctx = createCellContextPanel({
    scope: { onDispose() {}, capture: () => ({ signal: undefined }) },
    call,
    view,
    auth: { locked: false },
    host,
    isStageActive: () => true,
    isOperator: () => true,
    onClearIncident: async () => ({ holdCleared: false }),
  });
  await ctx.refresh(undefined, { force: true });

  const expandBtn = findAll(host, (n) => n.tagName === "UI-BUTTON" && n.hasAttribute("aria-expanded"))[0];
  expandBtn.dispatch("click");

  const firstBox = findAll(host, (n) => n.hasAttribute("data-arm-incident-clear"))[0];
  const firstCheck = findAll(firstBox, (n) => n.tagName === "INPUT" && n.type === "checkbox")[0];
  const firstNote = findAll(firstBox, (n) => n.tagName === "INPUT" && n.type === "text")[0];
  const firstConfirm = findAll(firstBox, (n) => n.tagName === "UI-BUTTON")[0];
  firstCheck.checked = true;
  firstCheck.dispatch("change");
  firstNote.value = "stale operator note";
  firstNote.dispatch("input");
  assert.equal(firstConfirm.disabled, false);

  // Collapse
  expandBtn.dispatch("click");
  assert.equal(expandBtn.getAttribute("aria-expanded"), "false");
  assert.equal(findAll(host, (n) => n.hasAttribute("data-arm-incident-clear")).length, 0);

  // Re-expand: checkbox must be unchecked and stale note cleared
  expandBtn.dispatch("click");
  assert.equal(expandBtn.getAttribute("aria-expanded"), "true");
  const nextBox = findAll(host, (n) => n.hasAttribute("data-arm-incident-clear"))[0];
  const nextCheck = findAll(nextBox, (n) => n.tagName === "INPUT" && n.type === "checkbox")[0];
  const nextNote = findAll(nextBox, (n) => n.tagName === "INPUT" && n.type === "text")[0];
  const nextConfirm = findAll(nextBox, (n) => n.tagName === "UI-BUTTON")[0];
  assert.equal(nextCheck.checked, false);
  assert.equal(nextNote.value, "현장 확인: 집게 이상 없음");
  assert.equal(nextConfirm.disabled, true);
});

test("roster summary preserves <summary> node across polls and reconcileChildren handles null parent", async (t) => {
  const { FakeNode, findAll } = installDom(t);
  const { reconcileChildren } = await import("/common/control-dom.js");
  assert.doesNotThrow(() => reconcileChildren(null, []));

  const expandedMoreIds = new Set();
  const robot = {
    robot_id: "rosy_01",
    online: true,
    state_age_s: 0.1,
    power_health_age_s: 0.1,
    power_health: { battery: { evidence: "fresh", percent: 65, sample_age_s: 0.1, stale_after_s: 5 } },
    state: { safety: { estop: false }, navigation: "IDLE" },
  };
  const view = { colors: ["#111"], receivedAtMs: Date.now(), stateUnavailable: false };
  let extra = ": 두번째";
  const summary = createRosterSummary({
    view,
    attentionItems: () => [{ severity: "warn", text: ": 첫번째" }, { severity: "warn", text: extra }],
    motorHealth: { summary: () => new FakeNode("span") },
    expandedMoreIds,
  });
  const card = summary(robot, 0);
  const detailsNode = findAll(card, (n) => n.tagName === "DETAILS")[0];
  const summaryNode = findAll(detailsNode, (n) => n.tagName === "SUMMARY")[0];
  detailsNode.open = true;
  detailsNode.dispatch("toggle");

  extra = ": 바뀐 두번째";
  summary(robot, 0);
  assert.equal(findAll(detailsNode, (n) => n.tagName === "SUMMARY")[0], summaryNode);
  assert.equal(detailsNode.open, true);
});

test("collapsing arm incident while clear request is in flight keeps busy lock on reopen", async (t) => {
  const { FakeNode, findAll } = installDom(t);
  let resolvePost;
  let postCount = 0;
  const host = new FakeNode("section");
  const view = {
    workcellObs: {
      arms: [{
        id: "arm_b",
        sourceId: "arm_b_follower",
        label: "팔 B",
        openIncidents: [{ incident_id: "inc-inflight", state: "open", decision: { hold: true, reason: "a person checks the arm (jaws)" } }],
        homeRecoveries: [],
      }],
    },
  };
  const call = async (path) => {
    if (path === "/api/fleet/work") return { rows: [] };
    if (path.endsWith("/options")) return { arms: ["arm_b"], models: [] };
    if (path.endsWith("/readiness")) return { arms: { arm_b: { folded: true } } };
    return {};
  };
  const ctx = createCellContextPanel({
    scope: { onDispose() {}, capture: () => ({ signal: undefined }) },
    call,
    view,
    auth: { locked: false },
    host,
    isStageActive: () => true,
    isOperator: () => true,
    onClearIncident: () => {
      postCount += 1;
      return new Promise((r) => { resolvePost = r; });
    },
  });
  await ctx.refresh(undefined, { force: true });

  const expandBtn = findAll(host, (n) => n.tagName === "UI-BUTTON" && n.hasAttribute("aria-expanded"))[0];
  expandBtn.dispatch("click");
  const box = findAll(host, (n) => n.hasAttribute("data-arm-incident-clear"))[0];
  const check = findAll(box, (n) => n.tagName === "INPUT" && n.type === "checkbox")[0];
  const confirm = findAll(box, (n) => n.tagName === "UI-BUTTON")[0];
  check.checked = true;
  check.dispatch("change");
  confirm.dispatch("click");
  assert.equal(postCount, 1);
  assert.equal(confirm.disabled, true);

  // Collapse and reopen while request is still in flight
  expandBtn.dispatch("click");
  expandBtn.dispatch("click");
  const reopenedBox = findAll(host, (n) => n.hasAttribute("data-arm-incident-clear"))[0];
  const reopenedCheck = findAll(reopenedBox, (n) => n.tagName === "INPUT" && n.type === "checkbox")[0];
  const reopenedConfirm = findAll(reopenedBox, (n) => n.tagName === "UI-BUTTON")[0];
  assert.equal(reopenedCheck.disabled, true);
  assert.equal(reopenedConfirm.disabled, true);
  reopenedConfirm.dispatch("click");
  assert.equal(postCount, 1);

  resolvePost({ holdCleared: true });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(reopenedConfirm.disabled, true);
});

test("createRobot3dHost, createTelemetryChartHost, and renderPanelKvList manage pure-DOM lifecycles", async (t) => {
  const { FakeNode, findAll } = installDom(t);

  const host3d = createRobot3dHost();
  assert.equal(host3d.root.className, "robot-panel-twin");
  host3d.update({
    kind: "mobile",
    robotId: "rosy_01",
    name: "로지 1",
    pose: { x: 1.0, y: 2.0, yaw: 0.5 },
  });
  const firstFigure = host3d.root.firstElementChild;
  assert.ok(firstFigure && firstFigure.className === "robot-view");
  // Same identity + jitter-rounded pose does not recreate the figure
  host3d.update({
    kind: "mobile",
    robotId: "rosy_01",
    name: "로지 1",
    pose: { x: 1.001, y: 2.001, yaw: 0.501 },
  });
  assert.equal(host3d.root.firstElementChild, firstFigure);
  // Changing robotId replaces the view cleanly
  host3d.update({ kind: "arm", robotId: "arm_a", name: "팔 A" });
  assert.notEqual(host3d.root.firstElementChild, firstFigure);
  await new Promise((r) => setTimeout(r, 10));
  host3d.dispose();
  assert.equal(host3d.root.childElementCount, 0);

  const traceHost = createTelemetryChartHost();
  traceHost.update({ active: true, id: "batt:rosy_01", title: "POWER · BATT", readout: "80%", value: null, unit: "%" });
  assert.equal(findAll(traceHost.root, (n) => n.className === "telemetry-chart").length, 1);
  traceHost.clear();
  traceHost.dispose();
  assert.equal(traceHost.root.childElementCount, 0);

  const kvBox = new FakeNode("div");
  const dl = renderPanelKvList(kvBox, [["셀", "cell_ab"], ["서보", null]]);
  assert.equal(dl.tagName, "DL");
  assert.equal(dl.children.map((c) => c.textContent).join("|"), "셀|cell_ab|서보|정보 없음");
  renderPanelKvList(kvBox, null);
  assert.equal(kvBox.childElementCount, 0);
});

test("createCellCockpitStage renders alert slots via renderIncidentClearBody and disposes cleanly", (t) => {
  const { FakeNode, doc, slots, findAll } = installDom(t);
  const disposes = [];
  applyUnitScope({ role: "cell", drive: false, arms: true, children: false }, doc.documentElement);
  t.after(() => {
    for (const fn of disposes) fn?.();
    applyUnitScope(null, doc.documentElement);
  });

  const obs = normalizeWorkcellObservations({
    workcells: [{
      arms: [{
        arm_id: "arm_a",
        source_id: "arm_a_follower",
        label: "팔 A",
        fresh: true,
        positions: { joint1: 0 },
        incidents: [{ incident_id: "inc-stage", state: "open", decision: { hold: true, reason: "a person checks the arm (jaws)" } }],
      }],
      cameras: [{ source_id: "omx_overhead", role: "overhead", label: "셀 상단", fresh: true }],
    }],
  }, 1000);

  const slot = new FakeNode("div");
  slots.set("arm_a_follower|arm-incident-inc-stage", slot);

  const stage = createCellCockpitStage({
    scope: {
      onDispose: (fn) => { if (fn) disposes.push(fn); },
      listen() {},
      capture: () => ({ signal: undefined, check() {} }),
    },
    call: async () => ({}),
    view: { workcellObs: obs, controlUnit: { unit_id: "CELL-AB" } },
    auth: { locked: false },
    selection: createSelection(),
    isOperator: () => true,
  });
  stage.render();
  stage.renderAlertSlots();

  assert.equal(findAll(stage.element, (n) => n.classList.contains("cell-stage-alert")).length, 1);
  assert.equal(findAll(slot, (n) => n.hasAttribute("data-arm-incident-clear")).length, 1);
  assert.match(findAll(slot, (n) => n.className === "stuck-resolver")[0].textContent, /jaws/);
  for (const fn of disposes.splice(0)) fn?.();
});

test("createRosterWorkspace drives pure-DOM dock, panel, 3D host, telemetry, and KV lists", async (t) => {
  const { FakeNode, findAll } = installDom(t);
  const stageEl = new FakeNode("div");
  const workspaceCards = new Map();
  const disposes = [];
  const selection = createSelection();
  const view = {
    robots: [{
      robot_id: "rosy_01",
      online: true,
      state_age_s: 0.2,
      power_health_age_s: 0.2,
      power_health: { battery: { evidence: "fresh", percent: 75, sample_age_s: 0.2, stale_after_s: 5 } },
      state: { safety: { estop: false }, pose: { x: 1.2, y: 0.4, yaw: 0 } },
    }],
    anchors: [{ target_id: "arm_a", cell_status: "READY", online: true }],
    receivedAtMs: Date.now(),
    stateUnavailable: false,
    robotNames: { rosy_01: "로지 1호" },
  };

  let ws;
  ws = createRosterWorkspace({
    scope: {
      onDispose: (fn) => { if (fn) disposes.push(fn); },
      guard: (fn) => fn,
      listen() {},
      capture: () => ({ signal: undefined, current: () => true, check() {} }),
    },
    el: (id) => (id === "robot-stage" ? stageEl : null),
    view,
    auth: { locked: false },
    selection,
    call: async () => ({}),
    render() { ws?.sync(); },
    roster: {
      attentionItems: () => [],
      openCard() {},
      card: (r) => workspaceCards.get(r.robot_id) || workspaceCards.set(r.robot_id, new FakeNode("article")).get(r.robot_id),
      place: (box, kids) => box.replaceChildren(...kids),
    },
    manualControl: { root: new FakeNode("div"), stop() {} },
    log() {},
    isOperator: () => true,
  });

  ws.sync();
  assert.equal(findAll(stageEl, (n) => n.id === "robot-dock").length, 1);
  assert.equal(findAll(stageEl, (n) => n.id === "robot-panel").length, 1);

  ws.open("arm_a");
  const panel = findAll(stageEl, (n) => n.id === "robot-panel")[0];
  assert.equal(panel.hidden, false);
  assert.equal(findAll(panel, (n) => n.className === "robot-panel-twin").length, 1);
  assert.ok(findAll(panel, (n) => n.className === "robot-panel-kv").length >= 2);

  ws.open("rosy_01");
  assert.ok(findAll(panel, (n) => n.className === "omx-inspector-tabs").length >= 1);
  const camGroup = findAll(panel, (n) => n.className === "omx-inspector-tabs")[0];
  const roiBtn = findAll(camGroup, (n) => n.tagName === "UI-BUTTON").find((b) => b.textContent.includes("ROI"));
  assert.ok(roiBtn);
  assert.equal(roiBtn.getAttribute("aria-pressed"), "false");
  roiBtn.dispatch("click");
  assert.equal(roiBtn.getAttribute("aria-pressed"), "true");
  assert.equal(findAll(panel, (n) => n.className === "omx-inspector-tabs")[0], camGroup);
  assert.equal(findAll(camGroup, (n) => n.tagName === "UI-BUTTON").find((b) => b.textContent.includes("ROI")), roiBtn);

  for (const fn of disposes) fn?.();
  await new Promise((r) => setTimeout(r, 20));
});

test("createCellCockpitStage skips queued microtask after dispose and prunes resolved alert slots", async (t) => {
  const { FakeNode, doc, slots, findAll } = installDom(t);
  Object.defineProperty(FakeNode.prototype, "isConnected", {
    configurable: true,
    get() { let n = this; while (n.parentNode) n = n.parentNode; return n === doc.documentElement; },
  });
  t.after(() => { delete FakeNode.prototype.isConnected; });
  const disposes = [];
  applyUnitScope({ role: "cell", drive: false, arms: true, children: false }, doc.documentElement);
  t.after(() => {
    for (const fn of disposes) fn?.();
    applyUnitScope(null, doc.documentElement);
  });

  const obsWithInc = normalizeWorkcellObservations({
    workcells: [{
      arms: [{
        arm_id: "arm_a",
        source_id: "arm_a_follower",
        label: "팔 A",
        fresh: true,
        incidents: [{ incident_id: "inc-1", state: "open", decision: { hold: true, reason: "a person checks the arm (jaws)" } }],
      }],
      cameras: [{ source_id: "omx_overhead", role: "overhead", label: "셀 상단", fresh: true }],
    }],
  }, 1000);
  const slot = new FakeNode("div");
  slots.set("arm_a_follower|arm-incident-inc-1", slot);

  let changedCount = 0;
  const view = { workcellObs: obsWithInc, controlUnit: { unit_id: "CELL-AB" } };
  const stage = createCellCockpitStage({
    scope: {
      onDispose: (fn) => { if (fn) disposes.push(fn); },
      listen() {},
      capture: () => ({ signal: undefined, check() {} }),
    },
    call: async () => ({ sources: [] }),
    view,
    auth: { locked: false },
    selection: createSelection(),
    isOperator: () => true,
    onChanged: () => { changedCount += 1; },
  });
  doc.documentElement.append(stage.element);
  stage.render();
  stage.renderAlertSlots();
  assert.equal(findAll(slot, (n) => n.hasAttribute("data-arm-incident-clear")).length, 1);

  // Resolve incident and ensure stale alert slot body is cleared and pruned
  view.workcellObs = normalizeWorkcellObservations({ workcells: [{ arms: [], cameras: [{ source_id: "omx_overhead", role: "overhead", label: "셀 상단", fresh: true }] }] }, 2000);
  stage.renderAlertSlots();
  assert.equal(findAll(slot, (n) => n.hasAttribute("data-arm-incident-clear")).length, 0);

  // Pause live feed so camStates records "paused", drop & re-add camera so bind() queues microtask during render, then dispose before microtask runs
  const liveBtn = findAll(stage.element, (n) => n.tagName === "UI-BUTTON" && n.hasAttribute("aria-pressed"))[0];
  liveBtn.dispatch("click");
  view.workcellObs = normalizeWorkcellObservations({ workcells: [{ arms: [], cameras: [] }] }, 3000);
  stage.render();
  liveBtn.dispatch("click");
  view.workcellObs = normalizeWorkcellObservations({
    workcells: [{ arms: [], cameras: [{ source_id: "omx_overhead", role: "overhead", label: "셀 상단", fresh: true }] }],
  }, 4000);
  stage.render();
  const countBeforeDispose = changedCount;
  for (const fn of disposes.splice(0)) fn?.();
  await Promise.resolve();
  assert.equal(changedCount, countBeforeDispose);
  assert.equal(stage.element.childElementCount, 0);
});
