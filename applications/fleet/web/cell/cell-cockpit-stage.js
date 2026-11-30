// D-960 / D-136 — ARM-CELL Primary Stage & shared Workcell Observation Normalizer.
// Fetches read-only /api/fleet/workcell-observations on both R and ARM-CELL and renders the primary
// workcell camera wall + 3-arm EICAS strip when this control unit owns arms without drive (!owns("drive") && owns("arms")).
import { action, node, patchAttr, patchHidden, patchText, reconcileChildren, uiTag } from "/common/control-dom.js";
import { createMotorHealthState } from "/common/motor-health.js";
import { createCellContextPanel } from "/console/assets/cell-context-panel.js";
import { armIncidentAlertRows, clearArmIncident, clearIncidentClearBody, renderIncidentClearBody } from "/console/assets/arm-incident-clear.js";
import { OPERATOR_REASON } from "/console/assets/authorization.js";
import { createCellFrameFeed } from "/console/assets/cell-frames.js";
import { createCellObjectStager } from "/console/assets/arm-cell-controls.js";
import { canonicalArmId, isArmAttentionOrLive, normalizeWorkcellObservations, obsSignature } from "/console/assets/cell-obs-model.js";
import { createPollGate } from "/console/assets/poll-gate.js";
import { owns } from "/console/assets/unit-scope.js";
import { createArmCard, createCameraTile, regionBox, workReadBtn } from "/console/assets/cell-cockpit-cards.js";

export { isArmAttentionOrLive, canonicalArmId, normalizeWorkcellObservations };

export function createCellCockpitStage({
  scope, call, view, auth, selection, contextHost = null, objectHighlight = null, confirmedAction = null, log = null,
  isOperator = () => false, namedReason = () => "", onChanged, onVisionSample, onOpenBlueprint = null,
}) {
  const gate = createPollGate({ slowCodes: { WORKCELL_OBSERVATIONS_UNAVAILABLE: 30000 } });
  const camStates = new Map();
  let disposed = false;
  scope.onDispose?.(() => { disposed = true; });
  let renderingStage = false;
  let notifyQueued = false;
  const stager = createCellObjectStager({ scope, call, auth, objectHighlight, confirmedAction, isOperator, namedReason, log, onChange: () => { lastStageSig = ""; render(); }, onDispatched: () => { gate.reset(); void refresh(); } });
  const frames = createCellFrameFeed({
    call,
    scope,
    intervalMs: 2000,
    onSourcesSample,
    onStateChange(_key, state) {
      if (disposed || !state || state.roiTarget) return;
      const prev = camStates.get(state.source);
      if (prev && prev.live === state.live && prev.hasFrame === state.hasFrame
          && prev.phase === state.phase && prev.kind === state.kind
          && (state.hasFrame || prev.label === state.label)) return;
      camStates.set(state.source, state);
      const obsCams = view.workcellObs?.cameras || [];
      const liveCount = obsCams.filter((c) => camStates.get(c.source_id)?.live).length;
      const checked = obsCams.some((c) => {
        const st = camStates.get(c.source_id);
        return st && st.kind !== "neutral";
      });
      const summaryChanged = view.cellLiveCamCount !== liveCount || Boolean(view.cellCamChecked) !== checked;
      view.cellLiveCamCount = liveCount;
      view.cellCamChecked = checked;
      if (state.kind === "neutral" && !prev) return;
      if (summaryChanged || prev?.live !== state.live || prev?.hasFrame !== state.hasFrame
          || prev?.phase !== state.phase || (!state.hasFrame && prev?.label !== state.label)) {
        if (renderingStage) {
          if (!notifyQueued) {
            notifyQueued = true;
            queueMicrotask(() => {
              notifyQueued = false;
              if (disposed) return;
              render();
              onChanged?.();
            });
          }
          return;
        }
        render();
        onChanged?.();
      }
    },
  });
  const section = document.createElement("section");
  section.className = "panel cell-cockpit-stage";
  section.id = "cell-cockpit-stage";
  section.setAttribute("aria-labelledby", "cell-stage-heading");
  section.hidden = true;

  // One motor-health state per arm id, kept across polls so evidence age is continuous.
  const mhStates = new Map();
  const mhStateFor = (id) => {
    let state = mhStates.get(id);
    if (!state) mhStates.set(id, (state = createMotorHealthState()));
    return state;
  };

  let areaHidden = false;
  let inFlight = false;
  let liveOn = true;
  let showRoi = true;
  let showAllCams = false;
  let showAllArms = false;
  let controlUnitFetched = false;
  let sitePointsFetched = false;
  let lastStageSig = "";
  let lastObsSig = "";
  let notifiedOnce = false;

  const isStageActive = () => !areaHidden && !owns("drive") && owns("arms");
  const isCamActive = (cam) => Boolean(camStates.get(cam.source_id)?.live || camStates.get(cam.source_id)?.hasFrame || cam.fresh);

  function onSourcesSample(sample) {
    if (!owns("drive") && owns("arms")) onVisionSample?.(sample);
  }

  async function clearIncident(arm, incident, payload) {
    const result = await clearArmIncident(call, arm, incident, payload);
    gate.reset();
    await refresh();
    return result;
  }

  const contextPanel = contextHost ? createCellContextPanel({
    scope,
    call,
    view,
    auth,
    host: contextHost,
    isStageActive,
    isOperator,
    namedReason,
    onClearIncident: clearIncident,
  }) : null;

  const syncFeedState = () => {
    frames.setRunning(isStageActive() && !auth.locked && !document.hidden);
    frames.setPaused(!liveOn);
  };

  const onToggleLive = () => {
    liveOn = !liveOn;
    syncFeedState();
    render();
  };

  const camTiles = new Map();
  const armCards = new Map();
  const alertSlotHosts = new Map();
  let dom = null;

  function ensureStageDom() {
    if (dom) return dom;
    const head = node("div", "", "cell-stage-head");
    const titleWrap = node("div");
    const heading = node("h2");
    heading.id = "cell-stage-heading";
    const metaEl = node("p", "", "cell-stage-meta");
    titleWrap.append(heading, metaEl);

    const actions = node("div", "", "cell-stage-actions");
    const sampleTag = uiTag("샘플 데이터", "warn");
    sampleTag.className = "cell-stage-sample-tag";
    const liveTag = uiTag("수신 대기", "neutral");
    const liveBtn = workReadBtn("영상 일시정지", onToggleLive, "segment");
    const roiBtn = workReadBtn("ROI 표시", () => { showRoi = !showRoi; render(); }, "segment");
    roiBtn.dataset.roiToggle = "true";
    const blueprintBtn = onOpenBlueprint ? workReadBtn("구역 도면", () => onOpenBlueprint("yard")) : null;
    const cellLink = node("a", "셀 작업 화면", "ui-action-link");
    cellLink.setAttribute("data-kind", "quiet");
    cellLink.setAttribute("href", "/console/cell");
    head.append(titleWrap, actions);

    const alertBox = node("div", "", "cell-stage-alert");
    alertBox.setAttribute("role", "status");
    const alertP = node("p");
    const alertStrong = node("strong");
    alertP.append(alertStrong, " · 확인이 필요한 정지·고장 상태입니다. 오른쪽 ‘셀 작업 · 열린 사건’에서 원인을 적고 해제하세요.");
    const alertLink = node("a", "팔 관측 상세", "ui-action-link");
    alertLink.setAttribute("data-kind", "quiet");
    alertBox.append(alertP, alertLink);

    const camBanner = node("div", "", "cell-stage-cam-banner");
    const camBannerHint = node("p", "", "hint");
    const camBannerBtn = workReadBtn("", () => { showAllCams = !showAllCams; render(); });
    camBanner.append(camBannerHint, camBannerBtn);

    const camerasEl = regionBox("cell-stage-cameras", "셀 실시간 카메라");
    const noCamsHint = node("p", "등록된 셀 카메라가 없습니다.", "hint");
    const objHost = node("div", "", "cell-stage-obj-host");

    const standbyBanner = node("div", "", "cell-stage-standby");
    const standbyHint = node("p", "", "hint");
    const standbyBtn = workReadBtn("", () => { showAllArms = !showAllArms; render(); });
    standbyBanner.append(standbyHint, standbyBtn);

    const armsEl = regionBox("cell-stage-arms", "셀 팔 상태 요약");
    const noArmsHint = node("p", "", "hint");

    dom = {
      head, heading, metaEl, actions, sampleTag, liveTag, liveBtn, roiBtn, blueprintBtn, cellLink,
      alertBox, alertStrong, alertLink, camBanner, camBannerHint, camBannerBtn,
      camerasEl, noCamsHint, objHost, standbyBanner, standbyHint, standbyBtn, armsEl, noArmsHint,
    };
    return dom;
  }

  const offSel = selection?.subscribe?.(() => render());
  scope.onDispose?.(offSel);
  scope.onDispose?.(() => {
    disposed = true;
    lastStageSig = "";
    lastObsSig = "";
    camTiles.clear();
    armCards.clear();
    for (const entry of alertSlotHosts.values()) clearIncidentClearBody(entry.bodyHost);
    alertSlotHosts.clear();
    dom = null;
    section.replaceChildren();
  });
  scope.listen(document, "visibilitychange", syncFeedState);

  function render() {
    if (disposed) return;
    const show = isStageActive();
    patchHidden(section, !show);
    contextPanel?.render();
    syncFeedState();
    if (!show) {
      lastStageSig = "";
      return;
    }
    const obs = view.workcellObs;
    const cu = view.controlUnit;
    const sum = obs?.summary;
    const unitId = cu?.unit_id || "ARM-CELL";
    const parentText = cu?.parent ? `상위 관제: ${cu.parent}` : "독립 셀 관제";
    const revText = cu?.config_revision ? `구성 ${cu.config_revision}` : "";
    const camStat = sum
      ? (view.cellCamChecked ? `카메라 ${view.cellLiveCamCount ?? 0}/${sum.camsTotal} 실시간` : `카메라 ${sum.camsTotal}대`)
      : "";
    const statText = sum ? `팔 ${sum.armsFresh}/${sum.armsTotal} 실시간 · ${camStat}` : "관측 대기";
    let liveStatus = "neutral";
    let liveText = "수신 대기";
    if (sum?.armsTotal) {
      if (sum.incidentHeldCount > 0 || sum.faultArmCount > 0) {
        liveStatus = "crit";
        liveText = sum.incidentHeldCount ? `보류 ${sum.incidentHeldCount}건` : "고장 확인";
      } else if (sum.homeRecoveryCount > 0) {
        liveStatus = "warn";
        liveText = "홈 복구 대기";
      } else if (sum.armsFresh > 0) {
        liveStatus = "active";
        liveText = `팔 ${sum.armsFresh}/${sum.armsTotal} 실시간`;
      } else {
        liveStatus = "warn";
        liveText = "피드백 대기";
      }
    }
    const cams = obs?.cameras || [];
    const activeCams = cams.filter(isCamActive);
    const hiddenCamCount = cams.length - activeCams.length;
    const camDiag = cams.map((c) => camStates.get(c.source_id)?.label).find(Boolean) || "영상 연결 확인 중";
    const arms = obs?.arms || [];
    const selectedId = selection?.get?.() ?? null;
    const alertArms = arms.filter((arm) => arm.openIncidents.length > 0 || arm.hwFaultMotors > 0 || arm.motorHealth?.status === "fault");
    const activeArms = arms.filter((arm) => isArmAttentionOrLive(arm, selectedId));
    const idleArmCount = arms.length - activeArms.length;
    const visibleArms = showAllArms ? arms : activeArms;
    const stageSig = JSON.stringify([
      unitId, parentText, revText, statText, liveStatus, liveText,
      view.fleet?.name === "샘플 현장", liveOn, showRoi, Boolean(view.sitePointsCameras), stager.sig(view.cellObjects), selectedId, Boolean(auth.locked),
      showAllCams, showAllArms, activeCams.map((c) => c.source_id), camDiag, obsSignature(obs),
    ]);
    if (stageSig === lastStageSig) return;
    lastStageSig = stageSig;
    renderingStage = true;
    try {
      const d = ensureStageDom();
      patchText(d.heading, `${unitId} 작업 셀 관제`);
      patchText(d.metaEl, [parentText, revText, statText].filter(Boolean).join(" · "));
      patchHidden(d.sampleTag, view.fleet?.name !== "샘플 현장");
      patchAttr(d.liveTag, "status", liveStatus);
      patchText(d.liveTag, liveText);
      patchAttr(d.liveBtn, "aria-pressed", liveOn ? "true" : "false");
      patchText(d.liveBtn, liveOn ? "영상 일시정지" : "영상 다시 보기");
      const actionNodes = [d.sampleTag, d.liveTag, d.liveBtn];
      if (view.sitePointsCameras) {
        patchAttr(d.roiBtn, "aria-pressed", showRoi ? "true" : "false");
        patchText(d.roiBtn, showRoi ? "ROI 표시" : "ROI 숨김");
        actionNodes.push(d.roiBtn);
      }
      if (d.blueprintBtn) actionNodes.push(d.blueprintBtn);
      actionNodes.push(d.cellLink);
      reconcileChildren(d.actions, actionNodes);

      const sectionChildren = [d.head];
      if (alertArms.length) {
        patchText(d.alertStrong, alertArms.map((a) => a.label).join(", "));
        patchAttr(d.alertLink, "href", `/console/cell?focus=arm:${encodeURIComponent(alertArms[0].sourceId)}#observation-heading`);
        sectionChildren.push(d.alertBox);
      }
      if (cams.length && (hiddenCamCount > 0 || showAllCams)) {
        patchText(d.camBannerHint, showAllCams
          ? `전체 셀 카메라 ${cams.length}대 표시 중`
          : `실시간 카메라 ${activeCams.length}/${cams.length}대${!activeCams.length ? ` · ${camDiag}` : ` · 대기 ${hiddenCamCount}대 숨김`}`);
        patchText(d.camBannerBtn, showAllCams ? "실시간 카메라만 보기" : `대기 카메라 ${hiddenCamCount}대 보기`);
        sectionChildren.push(d.camBanner);
      }
      sectionChildren.push(d.camerasEl, d.objHost);
      if (arms.length && idleArmCount > 0) {
        patchText(d.standbyHint, showAllArms
          ? `전체 팔 ${arms.length}대 표시 중`
          : activeArms.length
            ? `활성·주의 팔 ${activeArms.length}대 표시 · 대기 팔 ${idleArmCount}대 숨김`
            : `활성·주의 팔 없음 · 대기 팔 ${idleArmCount}대`);
        patchText(d.standbyBtn, showAllArms ? "활성·주의 팔만 보기" : `대기 팔 ${idleArmCount}대 보기`);
        sectionChildren.push(d.standbyBanner);
      }
      sectionChildren.push(d.armsEl);
      reconcileChildren(section, sectionChildren);

      const camIds = new Set(cams.map((c) => c.source_id));
      for (const id of camTiles.keys()) if (!camIds.has(id)) camTiles.delete(id);
      if (cams.length) {
        const tiles = cams.map((cam) => camTiles.get(cam.source_id) || camTiles.set(cam.source_id, createCameraTile(frames)).get(cam.source_id));
        reconcileChildren(d.camerasEl, tiles.map((t) => t.element));
        cams.forEach((cam, idx) => tiles[idx].update({
          cam, liveOn, hidden: !showAllCams && activeCams.length > 0 && !isCamActive(cam),
          cameraRois: view.sitePointsCameras || null, showRoi, cellObjects: view.cellObjects || null, stager,
        }));
      } else {
        reconcileChildren(d.camerasEl, [d.noCamsHint]);
      }

      stager.renderStagingBar(d.objHost, cams, view.cellObjects);

      const armIds = new Set(visibleArms.map((a) => a.id));
      for (const id of armCards.keys()) if (!armIds.has(id)) armCards.delete(id);
      if (arms.length) {
        reconcileChildren(d.armsEl, visibleArms.map((arm) => {
          let card = armCards.get(arm.id);
          if (!card) armCards.set(arm.id, (card = createArmCard({ mhState: mhStateFor(arm.id), selection })));
          card.update({ arm, selected: selectedId === arm.id, receivedAtMs: obs.receivedAtMs });
          return card.element;
        }));
      } else {
        patchText(d.noArmsHint, auth.locked ? "접속 후 팔 관측을 표시합니다." : "관측 중인 팔이 없습니다.");
        reconcileChildren(d.armsEl, [d.noArmsHint]);
      }
    } finally {
      renderingStage = false;
    }
  }

  async function refreshControlUnit(signal) {
    if (controlUnitFetched || owns("drive")) return;
    try {
      view.controlUnit = await call("/api/fleet/control-unit", { signal });
      controlUnitFetched = true;
    } catch (err) {
      if (err?.name !== "AbortError") view.controlUnit = view.controlUnit || null;
    }
  }

  async function refreshSitePointCameras(signal) {
    if (sitePointsFetched || view.sitePointsCameras) return;
    sitePointsFetched = true;
    try {
      const sp = await call("/api/fleet/site-points?view=full", { signal });
      if (sp?.cameras) view.sitePointsCameras = sp.cameras;
    } catch {
      sitePointsFetched = false;
    }
  }

  async function refresh() {
    if (auth.locked || inFlight || !gate.due() || !owns("arms")) return;
    const life = scope.capture();
    inFlight = true;
    try {
      const [payload, , , , , cellObjsRes] = await Promise.all([
        call("/api/fleet/workcell-observations", { signal: life.signal }),
        refreshControlUnit(life.signal),
        isStageActive() ? refreshSitePointCameras(life.signal) : Promise.resolve(),
        isStageActive() ? frames.checkSources(life.signal) : Promise.resolve(),
        isStageActive() && contextPanel ? contextPanel.refresh(life.signal) : Promise.resolve(),
        isStageActive() ? call("/api/fleet/pipeline/cell-objects", { signal: life.signal }).catch(() => null) : Promise.resolve(null),
      ]);
      life.check();
      if (cellObjsRes) view.cellObjects = { ...cellObjsRes, fetchedAtMs: Date.now() };
      gate.ok();
      const nextObs = normalizeWorkcellObservations(payload, Date.now());
      view.workcellObs = nextObs;
      for (const arm of nextObs.arms) mhStateFor(arm.id).accept(arm.motorHealth, { receivedAtMs: nextObs.receivedAtMs });
      const nextSig = `${obsSignature(nextObs)}|${JSON.stringify(stager.sig(view.cellObjects))}`;
      if (!notifiedOnce || nextSig !== lastObsSig) {
        lastObsSig = nextSig;
        notifiedOnce = true;
        render();
        onChanged?.();
      }
    } catch (err) {
      if (err?.name === "AbortError") return;
      if (typeof err?.status === "number") gate.fail(err.status, err.code);
      if (err?.status === 503 || err?.status === 404) {
        lastObsSig = "";
        notifiedOnce = false;
        view.workcellObs = null;
        render();
      }
    } finally {
      inFlight = false;
    }
  }

  // The alert drawer's arm-incident rows (queues.js) open into this clear step; one confirm sends the clear POST.
  function renderAlertSlots() {
    const lockReason = !isOperator() ? OPERATOR_REASON : namedReason?.() || "";
    const { crit, warn } = armIncidentAlertRows(view.workcellObs);
    const rows = [...crit, ...warn];
    const activeKeys = new Set(rows.map((r) => r.key));
    for (const [key, entry] of alertSlotHosts.entries()) {
      if (!activeKeys.has(key)) {
        clearIncidentClearBody(entry.bodyHost);
        alertSlotHosts.delete(key);
      }
    }
    for (const row of rows) {
      const slot = document.querySelector(`[data-decision-slot="${CSS.escape(row.key)}"]`);
      if (!slot) continue;
      const reason = typeof row.incident.decision?.reason === "string" ? row.incident.decision.reason : "";
      let entry = alertSlotHosts.get(row.key);
      if (!entry || entry.slot !== slot) {
        if (entry) clearIncidentClearBody(entry.bodyHost);
        entry = { slot, reasonEl: node("p", "", "stuck-resolver"), bodyHost: document.createElement("div") };
        alertSlotHosts.set(row.key, entry);
      }
      const wanted = [];
      if (reason) {
        patchText(entry.reasonEl, reason);
        wanted.push(entry.reasonEl);
      }
      wanted.push(entry.bodyHost);
      reconcileChildren(slot, wanted);
      renderIncidentClearBody(entry.bodyHost, {
        arm: row.arm,
        incident: row.incident,
        clearReason: lockReason,
        onClearIncident: clearIncident,
      });
    }
  }

  return {
    element: section,
    refresh,
    render,
    renderAlertSlots,
    setAreaHidden(nextHidden) {
      areaHidden = Boolean(nextHidden);
      render();
    },
    pause() {
      controlUnitFetched = false;
      lastObsSig = "";
      notifiedOnce = false;
      gate.reset();
      syncFeedState();
      contextPanel?.pause();
    },
  };
}
