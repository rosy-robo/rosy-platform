// Pure-DOM view builders for the ARM-CELL cockpit stage (split from cell-cockpit-stage.js under D-766).
import { action, node, patchAttr, patchData, patchHidden, patchText, reconcileChildren, uiTag } from "/common/control-dom.js";
import { renderMotorHealthSummary } from "/common/motor-health.js";
import { syncCamRoiOverlay } from "/console/assets/cell-cam-roi.js";
import { objectsForCamView, syncCamObjectsOverlay } from "/console/assets/cell-cam-objects.js";
import { JOINT_SHORT } from "/console/assets/cell-obs-model.js";

export function workReadBtn(label, onClick, kind = "quiet") {
  const btn = action(label, onClick, kind);
  btn.dataset.workRead = "";
  return btn;
}

export function regionBox(className, label) {
  const el = node("div", "", className);
  el.setAttribute("role", "region");
  el.setAttribute("aria-label", label);
  return el;
}

/** One camera tile. frames.bind runs once per camera identity; the feed keeps painting between polls. */
export function createCameraTile(frames) {
  const article = node("article", "", "cell-stage-cam");
  article.tabIndex = 0;
  const head = node("div", "", "cell-stage-cam-head");
  const titleEl = node("strong");
  const objTag = uiTag("", "active", "inline");
  objTag.className = "cell-stage-obj-count";
  objTag.hidden = true;
  const statusEl = node("small", "", "omx-inspector-cam-badge");
  head.append(titleEl, objTag, statusEl);

  const frameEl = node("div", "", "omx-inspector-cam-frame");
  const imgEl = node("img", "", "omx-inspector-main-cam omx-inspector-cam");
  const standbyEl = node("span", "", "omx-inspector-cam-standby");
  standbyEl.setAttribute("role", "status");
  frameEl.append(imgEl, standbyEl);
  article.append(head, frameEl);

  const applyZoom = (zoomed) => {
    imgEl.classList.toggle("focused", zoomed);
    for (const c of [".omx-cam-roi-overlay", ".omx-cam-objects-overlay"]) {
      frameEl.querySelector(c)?.setAttribute("preserveAspectRatio", zoomed ? "xMidYMid meet" : "xMidYMid slice");
    }
  };
  const toggleZoom = (ev) => { if (imgEl.getAttribute("src")) { ev.stopPropagation(); applyZoom(!imgEl.classList.contains("focused")); } };
  imgEl.addEventListener("click", toggleZoom);
  article.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggleZoom(ev); }
    else if (ev.key === "Escape") applyZoom(false);
  });

  let prevBindSig = "", prevLiveOn = null, prevRoiSig = "", prevCameraRois = null, prevObjSig = "", prevCellObjects = null;
  return {
    element: article,
    update({ cam, liveOn, hidden, cameraRois = null, showRoi = true, cellObjects = null, stager = null }) {
      patchData(article, "cameraSource", cam.source_id);
      patchHidden(article, hidden);
      patchText(titleEl, cam.stream === "depth" ? `${cam.label} · 깊이` : cam.label);
      patchAttr(imgEl, "alt", `${cam.label} 실시간 카메라`);
      const objCount = objectsForCamView(cam, cellObjects).objects.length;
      patchHidden(objTag, objCount === 0);
      if (objCount > 0) patchText(objTag, `객체 ${objCount}`);

      const bindSig = `${cam.source_id}|${cam.label}`;
      if (bindSig !== prevBindSig) { prevBindSig = bindSig; frames.bind(imgEl, { source: cam.source_id }, statusEl, cam.label); }
      if (liveOn !== prevLiveOn) { prevLiveOn = liveOn; frames.repaint?.({ source: cam.source_id }); }
      const zoomed = imgEl.classList.contains("focused");
      const roiSig = `${cam.source_id}|${cam.role || ""}|${cam.label}|${showRoi}|${zoomed}`;
      if (roiSig !== prevRoiSig || cameraRois !== prevCameraRois) {
        prevRoiSig = roiSig; prevCameraRois = cameraRois;
        syncCamRoiOverlay(frameEl, cam, cameraRois, showRoi, zoomed);
      }
      const objSig = `${cam.source_id}|${cam.role || ""}|${cam.label}|${zoomed}|${JSON.stringify(stager ? stager.sig(cellObjects) : null)}`;
      if (objSig !== prevObjSig || cellObjects !== prevCellObjects) {
        prevObjSig = objSig; prevCellObjects = cellObjects;
        syncCamObjectsOverlay(frameEl, cam, cellObjects, stager ? stager.overlayOpts(cam, zoomed) : { zoomed });
      }
    },
  };
}

/** One arm card. mhState is created once per arm id by the stage and accepted again on every render. */
export function createArmCard({ mhState, selection }) {
  const btn = node("button", "", "cell-stage-arm");
  btn.type = "button";
  const head = node("div", "", "cell-stage-arm-head");
  const labelEl = node("strong");
  const statusTag = uiTag("", "neutral");
  head.append(labelEl, statusTag);
  const mhEl = node("p");

  const jointsDl = node("dl", "", "cell-stage-joints-grid");
  const ddEls = JOINT_SHORT.map((name) => {
    const row = node("div", "", "cell-stage-joint");
    const dd = node("dd", "—");
    row.append(node("dt", name), dd);
    jointsDl.append(row);
    return dd;
  });
  const jointsEmpty = node("p", "엔코더 최신 피드백 없음", "cell-stage-joints");
  btn.append(head, mhEl, jointsEmpty);

  let currentArmId = "";
  btn.addEventListener("click", () => {
    if (currentArmId) selection?.set?.(currentArmId, { source: "roster" });
  });

  return {
    element: btn,
    update({ arm, selected, receivedAtMs }) {
      currentArmId = arm.id;
      btn.classList.toggle("selected", Boolean(selected));
      patchData(btn, "armId", arm.id);
      const badge = arm.heldIncidents.length ? { status: "crit", text: `보류 ${arm.heldIncidents.length}건` }
        : arm.openIncidents.length ? { status: "warn", text: `사건 ${arm.openIncidents.length}건` }
        : arm.homeRecoveries?.length ? { status: "warn", text: "홈 복구 대기" }
        : arm.fresh ? { status: "active", text: "실시간" }
        : { status: "warn", text: "대기 · 만료" };
      const severity = arm.heldIncidents.length ? "crit"
        : (arm.openIncidents.length || arm.homeRecoveries?.length) ? "warn"
        : arm.fresh ? "live" : "idle";
      patchData(btn, "armSeverity", severity);
      patchText(labelEl, arm.label);
      patchAttr(statusTag, "status", badge.status);
      patchText(statusTag, badge.text);
      mhState.accept(arm.motorHealth, { receivedAtMs });
      renderMotorHealthSummary(mhEl, mhState.read(Date.now()));

      const hasJoints = Boolean(arm.jointsDeg && arm.jointsDeg.some((v) => v !== null));
      if (hasJoints) {
        for (let idx = 0; idx < ddEls.length; idx += 1) {
          const deg = arm.jointsDeg[idx];
          patchText(ddEls[idx], deg === null ? "—" : `${deg.toFixed(1)}°`);
        }
        reconcileChildren(btn, [head, mhEl, jointsDl]);
      } else {
        reconcileChildren(btn, [head, mhEl, jointsEmpty]);
      }
    },
  };
}
