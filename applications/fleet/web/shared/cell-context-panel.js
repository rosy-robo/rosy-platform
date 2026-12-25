// ARM-CELL /console right-hand context panel: inline open-incident clearance, active cell work, and links.
import { node, patchAttr, patchHidden, patchText, reconcileChildren, uiTag } from "/common/control-dom.js";
import { setOff } from "/common/cause-line.js";
import { OPERATOR_REASON } from "/console/assets/authorization.js";
import { createPollGate } from "/console/assets/poll-gate.js";
import { isHomeRecovery } from "/console/assets/cell-obs-model.js";
import { armIncidentClearPlan, clearIncidentClearBody, renderIncidentClearBody } from "/console/assets/arm-incident-clear.js";
import { createCellJobPanel } from "/console/assets/cell-job-panel.js";

const WORK_REFRESH_MS = 5000;
const ENDED_WORK_STATES = new Set(["COMPLETED", "FAILED", "CANCELED", "EXPIRED", "CLOSED"]);
const CELL_WORK_SOURCES = new Set(["cell_job", "mission"]);
const WORK_STATUS_LABELS = {
  REQUESTED: "요청 접수",
  UNKNOWN: "결과 미확인",
  PROPOSED: "승인 대기",
  READY: "실행 준비",
  QUEUED: "대기",
  DISPATCHING: "전달 중",
  ACCEPTED: "장치 수락",
  RUNNING: "실행 중",
  ACTION_SUCCEEDED: "동작 완료",
  GOAL_CONFIRMED: "확인 완료",
  HOLD: "보류",
  CLAIMED: "확인 중",
};
const workStatusLabel = (status) => WORK_STATUS_LABELS[status] || "진행 중";

export function activeCellWorkRows(rows) {
  return (Array.isArray(rows) ? rows : []).filter((row) => (
    row
    && CELL_WORK_SOURCES.has(row.source)
    && row.visible_state !== "ended"
    && !ENDED_WORK_STATES.has(row.status)
  ));
}

function makeActionLink(href, label) {
  const link = node("a", label, "ui-action-link");
  link.setAttribute("data-kind", "quiet");
  link.setAttribute("href", href);
  return link;
}

export function createCellContextPanel({
  scope,
  call,
  view,
  auth,
  host,
  isStageActive,
  isOperator = () => false,
  namedReason = () => "",
  onClearIncident,
}) {
  const workGate = createPollGate();
  let workInFlight = false;
  let workCheckedAt = 0;
  let workRows = [];
  let workLoaded = false;
  let workError = "";
  let admittingId = "";
  let admitFeedback = "";
  let lastContextSig = "";
  let dom = null;
  const incidentForms = new Map();
  const workItems = new Map();
  const jobPanel = createCellJobPanel({ call, onChange: () => render() });

  scope.onDispose?.(() => {
    lastContextSig = "";
    for (const entry of incidentForms.values()) clearIncidentClearBody(entry.bodyHost);
    incidentForms.clear();
    workItems.clear();
    dom = null;
    if (host) host.replaceChildren();
  });

  function ensureDom() {
    if (dom) return dom;
    const headEl = node("div", "", "cell-stage-head");
    const heading = node("h2", "셀 작업 · 열린 사건");
    heading.id = "cell-context-heading";
    const headTag = uiTag("이상 없음", "neutral");
    headEl.append(heading, headTag);

    const quietSection = node("div", "", "cell-context-section");
    const quietFeedbackEl = node("p", "", "hint");
    quietFeedbackEl.setAttribute("role", "status");
    const quietHintEl = node("p", "확인할 사건이나 진행 중인 셀 작업이 없습니다.", "hint");
    quietSection.append(quietHintEl);

    const attentionSection = node("div", "", "cell-context-section");
    const attentionHeading = node("h3", "지금 확인 · 승인 필요");
    const attentionFeedbackEl = node("p", "", "hint");
    attentionFeedbackEl.setAttribute("role", "status");
    const attentionList = node("ul", "", "cell-context-list");
    attentionSection.append(attentionHeading, attentionList);

    const workSection = node("div", "", "cell-context-section");
    const workHeading = node("h3", "진행 중인 셀 작업");
    const workFeedbackEl = node("p", "", "hint");
    workFeedbackEl.setAttribute("role", "status");
    const workHintEl = node("p", "", "hint");
    const workList = node("ul", "", "cell-context-list");
    workSection.append(workHeading, workHintEl);

    const jobSection = node("div", "", "cell-context-section");
    const jobHeading = node("h3", "팔 A/B 실행 · 복구");
    jobSection.append(jobHeading);

    const linksSection = node("div", "", "cell-context-section");
    const linksWrap = node("div", "", "cell-context-links");
    linksWrap.append(
      makeActionLink("/console/cell#observation-heading", "팔 관측·사건"),
      makeActionLink("/console/cell#real2sim-heading", "셀 태스크·시뮬"),
      makeActionLink("/console/cell#saved-heading", "팔레트 적재 준비"),
      makeActionLink("/console?view=work", "전체 작업 목록"),
    );
    linksSection.append(node("h3", "목적별 화면 이동"), linksWrap);

    dom = {
      headEl, heading, headTag,
      quietSection, quietFeedbackEl, quietHintEl,
      attentionSection, attentionHeading, attentionFeedbackEl, attentionList,
      workSection, workHeading, workFeedbackEl, workHintEl, workList,
      jobSection, jobHeading,
      linksSection,
    };
    return dom;
  }

  function syncIncidentForm(entry) {
    const { arm, incident, clearReason, onClearIncident: clearCb } = entry.props;
    const nextStep = armIncidentClearPlan(incident).mode === "next_step";
    const summaryText = typeof incident?.decision?.reason === "string"
      ? incident.decision.reason
      : "사람 확인이 필요한 팔 정지 사건입니다.";
    const tagStatus = !isHomeRecovery(incident) && incident?.decision?.hold !== false ? "crit" : "warn";
    const tagText = isHomeRecovery(incident)
      ? "홈 복구 대기"
      : incident?.decision?.hold !== false ? "보류 · 해제 필요" : "원인 기록 대기";

    patchAttr(entry.li, "data-incident-id", incident.incident_id);
    patchText(entry.armLabelEl, arm.label);
    patchAttr(entry.statusTagEl, "status", tagStatus);
    patchText(entry.statusTagEl, tagText);
    patchText(entry.reasonEl, summaryText);
    patchAttr(entry.detailLinkEl, "href", `/console/cell?focus=arm:${encodeURIComponent(arm.sourceId)}#observation-heading`);
    patchAttr(entry.toggleBtn, "aria-expanded", entry.expanded ? "true" : "false");
    patchText(entry.toggleLabelEl, entry.expanded ? "접기" : nextStep ? "다음 단계 보기" : "확인하고 해제");

    if (entry.expanded) {
      if (entry.bodyHost.parentNode !== entry.li) entry.li.append(entry.bodyHost);
      renderIncidentClearBody(entry.bodyHost, { arm, incident, clearReason, onClearIncident: clearCb });
    } else {
      if (entry.bodyHost.parentNode === entry.li) entry.li.removeChild(entry.bodyHost);
      clearIncidentClearBody(entry.bodyHost);
    }
  }

  function buildIncidentForm(key, props) {
    let entry = incidentForms.get(key);
    if (!entry) {
      const li = node("li", "", "cell-context-item");
      const head = node("div", "", "cell-context-item-head");
      const armLabelEl = node("strong");
      const statusTagEl = uiTag("", "warn");
      head.append(armLabelEl, statusTagEl);

      const reasonEl = node("p", "", "cell-context-reason");
      const actions = node("div", "", "cell-context-item-actions");
      const toggleBtn = node("ui-button");
      toggleBtn.setAttribute("kind", "quiet");
      toggleBtn.setAttribute("type", "button");
      toggleBtn.setAttribute("data-work-read", "");
      const toggleLabelEl = node("span");
      toggleBtn.append(toggleLabelEl);
      const detailLinkEl = makeActionLink("#", "상세");
      actions.append(toggleBtn, detailLinkEl);
      li.append(head, reasonEl, actions);

      entry = {
        expanded: false,
        li,
        armLabelEl,
        statusTagEl,
        reasonEl,
        toggleBtn,
        toggleLabelEl,
        detailLinkEl,
        bodyHost: node("div"),
        props,
      };
      toggleBtn.addEventListener("click", () => {
        entry.expanded = !entry.expanded;
        syncIncidentForm(entry);
      });
      incidentForms.set(key, entry);
    } else {
      entry.props = props;
    }
    syncIncidentForm(entry);
    return entry.li;
  }

  function buildWorkRow(row, lockReason) {
    const key = `${row.source}:${row.source_id}`;
    const rowBusy = admittingId === row.source_id;
    const btnReason = rowBusy ? "승인 요청을 처리하는 중입니다." : lockReason;
    const statusText = workStatusLabel(row.status);

    let entry = workItems.get(key);
    if (!entry) {
      const li = node("li", "", "cell-context-item");
      const head = node("div", "", "cell-context-item-head");
      const titleEl = node("strong");
      const tagEl = uiTag("", "active");
      head.append(titleEl, tagEl);
      const reasonEl = node("p", "", "cell-context-reason");
      const actionsEl = node("div", "", "cell-context-item-actions");
      const admitBtn = node("ui-button");
      admitBtn.setAttribute("kind", "primary");
      admitBtn.setAttribute("type", "button");
      admitBtn.append(node("span", "실행 승인"));
      actionsEl.append(admitBtn);
      li.append(head);
      entry = { li, head, titleEl, tagEl, reasonEl, actionsEl, admitBtn, row };
      admitBtn.addEventListener("click", () => { if (!admitBtn.disabled) void admitWork(entry.row); });
      workItems.set(key, entry);
    }
    entry.row = row;
    patchText(entry.titleEl, `${row.device_id || "작업 셀"} · ${statusText}`);
    patchAttr(entry.tagEl, "status", row.status === "PROPOSED" ? "warn" : "active");
    patchText(entry.tagEl, statusText);

    const rowParts = [entry.head];
    if (row.reason) {
      patchText(entry.reasonEl, row.reason);
      rowParts.push(entry.reasonEl);
    }
    if (row.status === "PROPOSED") {
      setOff(entry.admitBtn, Boolean(btnReason), btnReason);
      rowParts.push(entry.actionsEl);
    }
    reconcileChildren(entry.li, rowParts);
    return entry.li;
  }

  async function refresh(signal, { force = false } = {}) {
    if (auth.locked || !isStageActive() || workInFlight) return;
    jobPanel.refresh(signal);
    if (!force && !workGate.due()) return;
    const now = Date.now();
    if (!force && now - workCheckedAt < WORK_REFRESH_MS) return;
    workCheckedAt = now;
    workInFlight = true;
    try {
      const res = await call("/api/fleet/work", { signal });
      workGate.ok();
      workRows = Array.isArray(res?.rows) ? res.rows : [];
      workLoaded = true;
      workError = "";
    } catch (err) {
      if (err?.name === "AbortError") return;
      if (typeof err?.status === "number") workGate.fail(err.status, err.code);
      workError = err?.status === 401 || err?.status === 403
        ? "작업 조회 권한을 확인하세요."
        : "작업 목록을 확인하지 못했습니다.";
    } finally {
      workInFlight = false;
      render();
    }
  }

  async function admitWork(row) {
    if (!row?.source_id || admittingId) return;
    const opReason = !isOperator() ? OPERATOR_REASON : namedReason?.() || "";
    if (opReason) {
      admitFeedback = opReason;
      render();
      return;
    }
    admittingId = row.source_id;
    admitFeedback = "";
    render();
    try {
      const control = await call("/api/fleet/dispatch-control", { timeoutMs: 2000 });
      if (control?.paused) {
        admitFeedback = "발행이 일시정지되어 승인할 수 없습니다. 정지 해제를 먼저 확인하세요.";
        return;
      }
      await call(`/api/fleet/missions/${encodeURIComponent(row.source_id)}/admit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_generation: control?.generation ?? 0 }),
        timeoutMs: 3000,
      });
      admitFeedback = `${row.device_id || "셀"} 작업을 실행 승인했습니다.`;
      workCheckedAt = 0;
      await refresh(scope.capture().signal, { force: true });
    } catch (err) {
      admitFeedback = typeof err?.status === "number" && err.status >= 400 && err.status < 500
        ? `승인이 거절됐습니다 · ${err?.message || "상태 확인 필요"}`
        : "승인 결과 미확인 · 다시 보내지 않았습니다. 작업 원장을 확인하세요.";
    } finally {
      admittingId = "";
      render();
    }
  }

  function render() {
    if (!host) return;
    const show = isStageActive();
    patchHidden(host, !show);
    if (!show) {
      lastContextSig = "";
      return;
    }
    const obs = view.workcellObs;
    const opOk = isOperator();
    const lockReason = !opOk ? OPERATOR_REASON : namedReason?.() || "";
    const openIncidents = [];
    for (const arm of obs?.arms || []) {
      for (const incident of [...(arm.openIncidents || []), ...(arm.homeRecoveries || [])]) {
        openIncidents.push({ arm, incident });
      }
    }
    const activeWork = activeCellWorkRows(workRows);
    const contextSig = JSON.stringify([
      openIncidents.map(({ arm, incident }) => [arm.sourceId, incident.incident_id, incident.state, incident.event_kind, incident.decision?.hold]),
      activeWork.map((r) => [r.source, r.source_id, r.device_id, r.status, r.visible_state, r.updated_at]),
      workLoaded, workError, admittingId, admitFeedback, lockReason, Boolean(auth.locked), jobPanel.sig(),
    ]);
    if (contextSig === lastContextSig) return;
    lastContextSig = contextSig;

    const d = ensureDom();
    const proposedWork = activeWork.filter((r) => r.status === "PROPOSED");
    const runningWork = activeWork.filter((r) => r.status !== "PROPOSED");
    const attentionCount = openIncidents.length + proposedWork.length;
    const allQuiet = !auth.locked && workLoaded && !workError && attentionCount === 0 && runningWork.length === 0;
    const physicalIncidents = openIncidents.filter(({ incident }) => !isHomeRecovery(incident));
    const headTagStatus = physicalIncidents.some((x) => x.incident?.decision?.hold !== false)
      ? "crit"
      : attentionCount ? "warn" : runningWork.length ? "active" : "neutral";
    const headTagText = physicalIncidents.length
      ? `사건 ${physicalIncidents.length}건`
      : openIncidents.length ? "홈 복구 대기" : proposedWork.length
        ? `승인 대기 ${proposedWork.length}건`
        : runningWork.length ? `진행 ${runningWork.length}건` : "이상 없음";

    patchAttr(d.headTag, "status", headTagStatus);
    patchText(d.headTag, headTagText);

    const activeIncidentKeys = new Set(openIncidents.map(({ arm, incident }) => `${arm.sourceId}:${incident.incident_id}`));
    for (const [key, entry] of incidentForms.entries()) {
      if (!activeIncidentKeys.has(key)) {
        clearIncidentClearBody(entry.bodyHost);
        incidentForms.delete(key);
      }
    }
    const activeWorkKeys = new Set(activeWork.map((r) => `${r.source}:${r.source_id}`));
    for (const key of workItems.keys()) {
      if (!activeWorkKeys.has(key)) workItems.delete(key);
    }

    const hostSections = [d.headEl];
    if (allQuiet) {
      const quietParts = [];
      if (admitFeedback) {
        patchText(d.quietFeedbackEl, admitFeedback);
        quietParts.push(d.quietFeedbackEl);
      }
      quietParts.push(d.quietHintEl);
      reconcileChildren(d.quietSection, quietParts);
      hostSections.push(d.quietSection);
    } else {
      if (attentionCount > 0) {
        const attParts = [d.attentionHeading];
        if (admitFeedback) {
          patchText(d.attentionFeedbackEl, admitFeedback);
          attParts.push(d.attentionFeedbackEl);
        }
        const attRows = [
          ...openIncidents.map(({ arm, incident }) => buildIncidentForm(`${arm.sourceId}:${incident.incident_id}`, {
            arm, incident, clearReason: lockReason, onClearIncident,
          })),
          ...proposedWork.map((row) => buildWorkRow(row, lockReason)),
        ];
        reconcileChildren(d.attentionList, attRows);
        attParts.push(d.attentionList);
        reconcileChildren(d.attentionSection, attParts);
        hostSections.push(d.attentionSection);
      }
      if (auth.locked || workError || !workLoaded || runningWork.length > 0) {
        const workParts = [d.workHeading];
        if (!attentionCount && admitFeedback) {
          patchText(d.workFeedbackEl, admitFeedback);
          workParts.push(d.workFeedbackEl);
        }
        if (workError) {
          patchText(d.workHintEl, workError);
          workParts.push(d.workHintEl);
        } else if (!workLoaded) {
          patchText(d.workHintEl, auth.locked ? "접속 후 셀 작업을 확인합니다." : "셀 작업 목록을 확인하는 중입니다.");
          workParts.push(d.workHintEl);
        } else {
          reconcileChildren(d.workList, runningWork.map((row) => buildWorkRow(row, lockReason)));
          workParts.push(d.workList);
        }
        reconcileChildren(d.workSection, workParts);
        hostSections.push(d.workSection);
      }
    }

    const jobView = jobPanel.view({ lockReason });
    reconcileChildren(d.jobSection, [d.jobHeading, jobView]);
    hostSections.push(d.jobSection, d.linksSection);
    reconcileChildren(host, hostSections);
  }

  function pause() {
    workCheckedAt = 0;
    workLoaded = false;
    workRows = [];
    workError = "";
    admittingId = "";
    admitFeedback = "";
    lastContextSig = "";
    workGate.reset();
    render();
  }

  return { refresh, render, pause };
}
