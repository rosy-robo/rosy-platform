/**
 * Pure-DOM host helpers around imperative Three.js C15 3D view, uPlot telemetry trace,
 * and panel key/value definition lists (D-220, D-766).
 */
import { EVIDENCE_LABEL } from "/common/core_ui_logic.js";
import { node } from "/common/control-dom.js";
import { createRobotView } from "/console/assets/robot-3d.js";
import { createTelemetryTrace } from "/console/assets/cockpit-telemetry.js";

/** Round mobile pose and arm joint angles so unchanged poll jitter never triggers redundant Three.js draws. */
function roundPose(pose) {
  if (!pose || !Number.isFinite(pose.x) || !Number.isFinite(pose.y)) return "";
  const yaw = Number.isFinite(pose.yaw) ? pose.yaw.toFixed(2) : "";
  return `${pose.x.toFixed(2)},${pose.y.toFixed(2)},${yaw}`;
}

function roundJoints(joints) {
  if (!joints || typeof joints !== "object") return "";
  return Object.keys(joints).sort()
    .map((key) => `${key}:${typeof joints[key] === "number" && Number.isFinite(joints[key]) ? joints[key].toFixed(3) : ""}`)
    .join(",");
}

function buildRobotStateSig({ profile, name, selected, pose, joints, skill }) {
  const linkState = profile?.link?.state || "";
  const linkText = linkState && linkState !== "fresh" ? (profile?.link?.text || "") : "";
  return JSON.stringify([
    name || profile?.name || "",
    Boolean(selected),
    linkState,
    linkText,
    roundPose(pose),
    roundJoints(joints),
    skill || "",
  ]);
}

/** Mount createRobotView once per robot identity and push state updates without WebGL churn. */
export function createRobot3dHost({ className = "robot-panel-twin" } = {}) {
  const root = document.createElement("div");
  root.className = className;
  let instance = null;
  let curKind;
  let curRobotId;
  let curSelection;
  let lastStateSig = "";

  function dispose() {
    instance?.dispose?.();
    instance = null;
    curKind = undefined;
    curRobotId = undefined;
    curSelection = undefined;
    lastStateSig = "";
    root.replaceChildren();
  }

  function update({
    kind,
    robotId,
    selection,
    profile,
    name,
    selected = true,
    pose,
    joints,
    skill,
    preset = "iso",
    className: nextClass,
  } = {}) {
    if (nextClass && root.className !== nextClass) root.className = nextClass;
    if (!kind) {
      dispose();
      return;
    }
    const stateSig = buildRobotStateSig({ profile, name, selected, pose, joints, skill });
    if (!instance || kind !== curKind || robotId !== curRobotId || selection !== curSelection) {
      instance?.dispose?.();
      root.replaceChildren();
      curKind = kind;
      curRobotId = robotId;
      curSelection = selection;
      lastStateSig = stateSig;
      instance = createRobotView(root, {
        kind,
        robotId,
        selection,
        profile,
        name,
        selected,
        pose,
        joints,
        skill,
        preset,
      });
      return;
    }
    if (stateSig === lastStateSig) return;
    lastStateSig = stateSig;
    instance.setState({ profile, name, selected, pose, joints, skill });
  }

  return { root, update, dispose };
}

/** Mount createTelemetryTrace once per panel session and keep uPlot size synced across drawer opens. */
export function createTelemetryChartHost() {
  const root = document.createElement("div");
  let trace = null;
  let lastUpdateSig = "";

  function clear() {
    lastUpdateSig = "";
    trace?.clear();
  }

  function dispose() {
    lastUpdateSig = "";
    trace?.dispose();
    trace = null;
    root.replaceChildren();
  }

  function update({
    active = false,
    id = null,
    title = "TELEMETRY",
    readout = "—",
    value = null,
    unit = "",
    minBound = null,
    maxBound = null,
    tone = "primary",
    battery = null,
    sampleSeq = 0,
  } = {}) {
    if (!active || !id) {
      clear();
      return;
    }
    const batterySig = battery ? `${battery.percent}:${battery.charging}:${battery.online}` : "";
    const sig = JSON.stringify([id, title, readout, value, unit, minBound, maxBound, tone, batterySig, sampleSeq]);
    if (sig === lastUpdateSig) return;
    lastUpdateSig = sig;
    if (!trace) {
      trace = createTelemetryTrace();
      root.replaceChildren(trace.root);
    }
    trace.update({ id, title, readout, value, unit, minBound, maxBound, tone, battery });
  }

  return { root, update, clear, dispose };
}

/** Render a two-column inspector definition list via pure DOM. */
export function renderPanelKvList(container, rows = [], className = "robot-panel-kv") {
  if (!container) return null;
  if (rows === null) {
    container.replaceChildren();
    return null;
  }
  let dl = container.firstElementChild;
  if (!dl || dl.tagName !== "DL") {
    dl = document.createElement("dl");
    container.replaceChildren(dl);
  }
  if (dl.className !== className) dl.className = className;
  const items = [];
  for (const [label, value] of rows) {
    items.push(node("dt", label ?? ""), node("dd", value || EVIDENCE_LABEL.unavailable));
  }
  dl.replaceChildren(...items);
  return dl;
}
