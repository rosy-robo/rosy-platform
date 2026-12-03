// ARM-CELL run/recover for OMX arms A/B through Fleet's /api/fleet/cells/{cell}/jobs proxy to the cell job API.
// Every arm guard stays in the job API; this panel only gates the buttons it shows. Errors stay inline here.
import { node, patchText, reconcileChildren } from "/common/control-dom.js";
import { setOff } from "/common/cause-line.js";
import { evidenceAgeText } from "/common/core_ui_logic.js";

const READINESS_MS = 3000;
const MODES = [["act", "ACT 정책"], ["hybrid", "혼합"], ["taught", "가르친 동작"]];
export const DEFAULT_FORM = Object.freeze({ arm: "arm_a", mode: "act", paced: false, model: "", maxChunks: 1, dryRun: true, proposer: "" });

/** Pure: the key a real run must share with a passed dry run (dry_run itself and the proposer are not part of it). */
export const runParamsKey = (form) => JSON.stringify([form.arm, form.mode, Boolean(form.paced), form.model || "", Number(form.maxChunks)]);

/** Pure: the run button's lock reason; "" means it may be pressed. */
export function runReason(form, { lockReason = "", passedDryRunKey = "", busy = false, running = false } = {}) {
  if (lockReason) return lockReason;
  if (busy) return "요청을 보내는 중입니다.";
  if (running) return "이 화면에서 보낸 작업이 아직 실행 중입니다.";
  if (!String(form.proposer || "").trim()) return "제안자 이름을 적으세요. 운영자와 다른 사람이어야 합니다.";
  const n = Number(form.maxChunks);
  if (!Number.isInteger(n) || n < 1 || n > 60) return "청크 수는 1~60입니다.";
  if (form.mode !== "taught" && !form.model) return "모델을 고르세요.";
  if (!form.dryRun && passedDryRunKey !== runParamsKey(form)) return "같은 조건의 시험 실행이 먼저 성공해야 합니다.";
  return "";
}

/** Pure: which recovery jobs the arm's readiness says apply right now. */
export function armRecoveryActions(arm) {
  if (!arm || arm.active_job_id) return { recoverHold: false, safeHome: false };
  return { recoverHold: arm.human_hold_latched === true, safeHome: arm.incident_held === true || arm.folded === false
    || (arm.folded == null && !!arm.state_unknown && arm.state_unknown.reason !== "board_missing") };  // stale may be extended; no board: nothing to drive
}

function minutesAgo(s) {
  if (s >= 3600) return `${Math.floor(s / 3600)}시간 ${Math.floor(s % 3600 / 60)}분 전`;
  return s >= 60 ? `${Math.floor(s / 60)}분 전` : evidenceAgeText(s).replace(" · ", "");
}

function unknownText({ reason, last_observed_at: at }) {
  const why = reason === "board_missing" ? "보드 없음 · " : "";
  const seen = typeof at === "number" ? `마지막 관측 ${minutesAgo(Math.max(0, Math.floor(Date.now() / 1000 - at)))}` : "관측 기록 없음";
  return `알 수 없음 (${why}${seen})`;
}

/** Pure: one Korean line per readiness fact of an arm. */
export function armReadinessText(arm) {
  if (!arm) return ["준비 상태를 받지 못했습니다."];
  // evidenceAgeText prefixes " · "; these lines are already joined by it.
  const age = typeof arm.live_state_age_s === "number" ? `관측 ${evidenceAgeText(arm.live_state_age_s).replace(" · ", "")}` : "관측 없음";
  return [
    arm.state_unknown ? unknownText(arm.state_unknown) : arm.folded === true ? "접힘" : arm.folded === false ? "펼쳐짐" : "접힘 미확인",
    arm.human_hold_latched ? "보류 · 자동 복구 재시도 중" : "보류 없음",
    arm.incident_held ? `사건 보류: ${arm.incident_reason || "사유 없음"}` : "사건 없음",
    arm.session_lock_held ? "세션 잠금 있음" : "세션 잠금 없음",
    arm.fault ? `고장: ${arm.fault}` : null,
    arm.active_job_id ? `실행 중 작업 ${arm.active_job_id}` : null,
    age,
  ].filter(Boolean);
}

/** Pure: the refusal the server or the job API gave, as said by it. */
export function jobErrorText(err) {
  if (err?.name === "AbortError") return "";
  if (err?.status === 403) return "이름 있는 운영자만 팔 작업을 보낼 수 있습니다.";
  const reason = err?.message && !/^HTTP \d+$/.test(err.message) ? err.message : "";
  return `거절됨${err?.code ? ` (${err.code})` : ""}${reason ? `: ${reason}` : `: HTTP ${err?.status ?? "?"}`}`;
}

/** Pure: a job status line. */
export function jobStateText(job) {
  if (!job) return "";
  if (job.running) return `${job.job} 실행 중 (${job.id})`;
  return job.exit === 0 ? `${job.job} 완료 (${job.id})` : `${job.job} 실패: 종료 코드 ${job.exit} (${job.id})`;
}

function makeOption(value, label) {
  const opt = node("option", label);
  opt.value = value;
  return opt;
}

function makeUiButton(label, jobName, onClick) {
  const btn = node("ui-button");
  btn.setAttribute("kind", "primary");
  btn.setAttribute("type", "button");
  btn.setAttribute("data-job", jobName);
  const textNode = node("span", label);
  btn.append(textNode);
  btn.addEventListener("click", () => { if (!btn.disabled) onClick(); });
  return { btn, textNode };
}

export function createCellJobPanel({ call, cell = "cell_ab", onChange = () => {} }) {
  const base = `/api/fleet/cells/${encodeURIComponent(cell)}/jobs`;
  const s = { options: null, readiness: null, readAt: 0, error: "", form: { ...DEFAULT_FORM }, job: null, jobDry: false,
    jobKey: "", passedDryRunKey: "", busy: false, notConfigured: false };
  let seq = 0;
  let inFlight = false;
  let offEl = null;
  let dom = null;
  const changed = () => { seq += 1; onChange(); };

  async function refresh(signal) {
    if (inFlight) return;
    inFlight = true;
    try {
      if (!s.options && !s.notConfigured) s.options = await call(`${base}/options`, { signal });
      if (s.notConfigured) return;
      if (Date.now() - s.readAt >= READINESS_MS) {
        s.readAt = Date.now();
        s.readiness = await call(`${base}/readiness`, { signal });
      }
      if (s.job?.running) {
        s.job = await call(`${base}/${encodeURIComponent(s.job.id)}`, { signal });
        if (!s.job.running && s.jobDry && s.job.exit === 0) s.passedDryRunKey = s.jobKey;
      }
    } catch (err) {
      if (err?.name === "AbortError") return;
      if (err?.code === "CELL_JOBS_NOT_CONFIGURED") s.notConfigured = true;
      else s.error = jobErrorText(err);
    } finally {
      inFlight = false;
    }
    changed();
  }

  async function send(job, body) {
    s.busy = true; s.error = ""; changed();
    try {
      const out = await call(`${base}/${job}`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body), timeoutMs: 10000 });
      s.job = { id: out.id, job, running: true, exit: null };
      s.jobDry = job === "cell_policy_drive" && body.dry_run === true;
      s.jobKey = runParamsKey(s.form);
      s.readAt = 0;
    } catch (err) {
      s.error = jobErrorText(err);
    } finally {
      s.busy = false; changed();
    }
  }

  const set = (patch) => { s.form = { ...s.form, ...patch }; changed(); };
  const runBody = () => ({ arm: s.form.arm, proposer: s.form.proposer.trim(), mode: s.form.mode, paced_chunks: Boolean(s.form.paced),
    max_chunks: Number(s.form.maxChunks), dry_run: Boolean(s.form.dryRun), ...(s.form.model ? { model: s.form.model } : {}) });

  function ensureDom() {
    if (dom) return dom;
    const root = node("div", "", "cell-context-clear");
    root.setAttribute("data-cell-jobs", "");
    const armList = node("ul", "", "cell-context-list");
    const armRows = new Map();

    const armSelect = document.createElement("select");
    armSelect.className = "ui-field";
    armSelect.setAttribute("aria-label", "팔");
    armSelect.addEventListener("change", (e) => set({ arm: e.target.value }));

    const modeSelect = document.createElement("select");
    modeSelect.className = "ui-field";
    modeSelect.setAttribute("aria-label", "동작 방식");
    for (const [v, label] of MODES) modeSelect.append(makeOption(v, label));
    modeSelect.addEventListener("change", (e) => set({ mode: e.target.value }));

    const modelSelect = document.createElement("select");
    modelSelect.className = "ui-field";
    modelSelect.setAttribute("aria-label", "모델");
    modelSelect.addEventListener("change", (e) => set({ model: e.target.value }));

    const chunksInput = document.createElement("input");
    chunksInput.className = "ui-field";
    chunksInput.type = "number";
    chunksInput.setAttribute("min", "1");
    chunksInput.setAttribute("max", "60");
    chunksInput.setAttribute("aria-label", "최대 청크 수");
    chunksInput.addEventListener("input", (e) => set({ maxChunks: e.target.value }));

    const pacedLabel = node("label", "", "ui-check");
    const pacedInput = document.createElement("input");
    pacedInput.className = "ui-field";
    pacedInput.type = "checkbox";
    pacedInput.addEventListener("change", (e) => set({ paced: e.target.checked }));
    pacedLabel.append(pacedInput, " 청크마다 정착 대기");

    const proposerInput = document.createElement("input");
    proposerInput.className = "ui-field";
    proposerInput.type = "text";
    proposerInput.setAttribute("maxlength", "64");
    proposerInput.setAttribute("aria-label", "제안자");
    proposerInput.setAttribute("placeholder", "제안자 이름 (운영자와 다른 사람)");
    proposerInput.addEventListener("input", (e) => set({ proposer: e.target.value }));

    const dryRunLabel = node("label", "", "ui-check");
    const dryRunInput = document.createElement("input");
    dryRunInput.className = "ui-field";
    dryRunInput.type = "checkbox";
    dryRunInput.addEventListener("change", (e) => set({ dryRun: e.target.checked }));
    dryRunLabel.append(dryRunInput, " 시험 실행 (팔을 움직이지 않음)");

    const { btn: runBtn, textNode: runBtnText } = makeUiButton("시험 실행", "cell_policy_drive", () => send("cell_policy_drive", runBody()));

    const jobStateEl = node("p", "", "hint");
    jobStateEl.setAttribute("role", "status");
    jobStateEl.setAttribute("data-job-state", "");

    const jobErrorEl = node("p", "", "hint");
    jobErrorEl.setAttribute("role", "alert");
    jobErrorEl.setAttribute("data-job-error", "");

    root.append(armList, armSelect, modeSelect, modelSelect, chunksInput, pacedLabel, proposerInput, dryRunLabel, runBtn);
    dom = {
      root, armList, armRows, armSelect, modeSelect, modelSelect, chunksInput,
      pacedLabel, pacedInput, proposerInput, dryRunLabel, dryRunInput, runBtn, runBtnText, jobStateEl, jobErrorEl,
      armsKey: "", modelsKey: "",
    };
    return dom;
  }

  function view({ lockReason = "" } = {}) {
    if (s.notConfigured) {
      if (!offEl) {
        offEl = node("p", "이 셀의 작업 API가 Fleet에 설정되지 않았습니다.", "hint");
        offEl.setAttribute("data-cell-jobs-off", "");
      }
      return offEl;
    }
    const d = ensureDom();
    const f = s.form;
    const arms = s.options?.arms?.length ? s.options.arms : ["arm_a", "arm_b"];
    const running = Boolean(s.job?.running);
    const reason = runReason(f, { lockReason, passedDryRunKey: s.passedDryRunKey, busy: s.busy, running });
    const recoverReason = lockReason || (s.busy ? "요청을 보내는 중입니다." : running ? "이 화면에서 보낸 작업이 아직 실행 중입니다."
      : !f.proposer.trim() ? "제안자 이름을 적으세요. 운영자와 다른 사람이어야 합니다." : "");
    const off = Boolean(lockReason);

    const armItems = arms.map((arm) => {
      let row = d.armRows.get(arm);
      if (!row) {
        const li = node("li", "", "cell-context-item");
        li.setAttribute("data-arm", arm);
        const head = node("div", "", "cell-context-item-head");
        head.append(node("strong", arm === "arm_a" ? "팔 A" : arm === "arm_b" ? "팔 B" : arm));
        const reasonEl = node("p", "", "cell-context-reason");
        const actionsEl = node("div", "", "cell-context-item-actions");
        const recoverBtn = makeUiButton("보류 복구", "recover_hold", () => send("recover_hold", { arm, proposer: s.form.proposer.trim() })).btn;
        const safeHomeBtn = makeUiButton("안전 홈 복귀", "safe_home", () => send("safe_home", { arm, proposer: s.form.proposer.trim() })).btn;
        li.append(head, reasonEl);
        row = { li, reasonEl, actionsEl, recoverBtn, safeHomeBtn };
        d.armRows.set(arm, row);
      }
      const r = s.readiness?.arms?.[arm];
      const acts = armRecoveryActions(r);
      patchText(row.reasonEl, armReadinessText(r).join(" · "));
      const actButtons = [];
      if (acts.recoverHold) {
        setOff(row.recoverBtn, Boolean(recoverReason), recoverReason);
        actButtons.push(row.recoverBtn);
      }
      if (acts.safeHome) {
        setOff(row.safeHomeBtn, Boolean(recoverReason), recoverReason);
        actButtons.push(row.safeHomeBtn);
      }
      if (actButtons.length) {
        reconcileChildren(row.actionsEl, actButtons);
        if (row.actionsEl.parentNode !== row.li) row.li.append(row.actionsEl);
      } else if (row.actionsEl.parentNode === row.li) {
        row.li.removeChild(row.actionsEl);
      }
      return row.li;
    });
    reconcileChildren(d.armList, armItems);

    const armsKey = arms.join("\0");
    if (d.armsKey !== armsKey) {
      d.armsKey = armsKey;
      d.armSelect.replaceChildren(...arms.map((arm) => makeOption(arm, arm)));
    }
    d.armSelect.value = f.arm;
    setOff(d.armSelect, off, lockReason);

    d.modeSelect.value = f.mode;
    setOff(d.modeSelect, off, lockReason);

    const models = s.options?.models || [];
    const modelsKey = JSON.stringify(models.map((m) => [m.id, m.label || m.id]));
    if (d.modelsKey !== modelsKey) {
      d.modelsKey = modelsKey;
      d.modelSelect.replaceChildren(
        makeOption("", "모델 선택"),
        ...models.map((m) => makeOption(m.id, m.label || m.id)),
      );
    }
    d.modelSelect.value = f.model;
    setOff(d.modelSelect, off, lockReason);

    if (String(d.chunksInput.value) !== String(f.maxChunks)) d.chunksInput.value = String(f.maxChunks);
    setOff(d.chunksInput, off, lockReason);

    d.pacedInput.checked = Boolean(f.paced);
    setOff(d.pacedInput, off, lockReason);

    if (d.proposerInput.value !== f.proposer) d.proposerInput.value = f.proposer;
    setOff(d.proposerInput, off, lockReason);

    d.dryRunInput.checked = Boolean(f.dryRun);
    setOff(d.dryRunInput, off, lockReason);

    setOff(d.runBtn, Boolean(reason), reason);
    patchText(d.runBtnText, f.dryRun ? "시험 실행" : "실제 실행");

    const footerNodes = [
      d.armList, d.armSelect, d.modeSelect, d.modelSelect, d.chunksInput, d.pacedLabel, d.proposerInput, d.dryRunLabel, d.runBtn,
    ];
    if (s.job) {
      patchText(d.jobStateEl, jobStateText(s.job));
      footerNodes.push(d.jobStateEl);
    }
    if (s.error) {
      patchText(d.jobErrorEl, s.error);
      footerNodes.push(d.jobErrorEl);
    }
    reconcileChildren(d.root, footerNodes);
    return d.root;
  }

  return { refresh, view, sig: () => seq, set, runDry: () => send("cell_policy_drive", runBody()), state: () => s };
}
