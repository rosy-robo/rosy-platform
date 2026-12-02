export function createFactoryLiveUi({ statusEl, canvas, playbackControls }) {
  function setStatus(state, text, login = false) {
    if (statusEl.getAttribute("state") !== state) statusEl.setAttribute("state", state);
    if (statusEl.textContent === text && Boolean(statusEl.querySelector("a")) === login) return;
    statusEl.textContent = text;
    if (login) {
      const link = document.createElement("a");
      link.href = "/console/login?return=/console/world";
      link.textContent = "다시 로그인";
      statusEl.replaceChildren("연결 끊김 · ", link);
    }
  }

  return {
    setStatus,
    lockPlayback(locked) {
      for (const control of playbackControls) control?.toggleAttribute("disabled", locked);
    },
    dim(reason) {
      canvas.dataset.streamState = reason;
    },
    idle(frame) {
      const robotAge = frame?.pinky?.state_age_s;
      const observedAt = frame?.observed_at_ms;
      const age = Number.isFinite(robotAge) && Number.isFinite(observedAt)
        ? robotAge + Math.max(0, (Date.now() - observedAt) / 1000) : robotAge;
      setStatus("empty", Number.isFinite(age)
        ? `데이터 지연 · 마지막 상태 ${Math.floor(age)}초 전`
        : "실물 현장 미연결");
    },
  };
}

export function factoryStreamLabel(frame) {
  if (frame.adapter === "real") return "실시간 현장";
  if (frame.stream_mode === "synthetic_demo") return "합성 데모";
  return frame.stream_mode === "live" ? "실시간 SIM" : "검증 재생";
}

export function factoryMetaText(frame, stageName, simName) {
  const stacked = frame.cell_ab?.stacked?.length ?? 0;
  const totalSlots = Number.isInteger(frame.cell_ab?.total_slots) && frame.cell_ab.total_slots > 0
    ? frame.cell_ab.total_slots
    : (stacked > 18 ? 27 : stacked > 9 ? 18 : 9);
  const fields = [frame.world_id, stageName, simName];
  if (frame.claim_scope === "contract_only") fields.push("계약 전용");
  if (Number.isFinite(frame.sim_time_s)) {
    const duration = Number.isFinite(frame.duration_s) ? ` / ${frame.duration_s.toFixed(1)}` : "";
    fields.push(`${frame.sim_time_s.toFixed(1)}${duration}초`);
  }
  fields.push(`적재 ${stacked}/${totalSlots}`);
  if (frame.training) {
    const { episode, step, reward, loss } = frame.training;
    const score = Number.isFinite(reward) ? ` R ${reward.toFixed(2)}`
      : Number.isFinite(loss) ? ` Loss ${loss.toFixed(3)}` : "";
    fields.push(`Ep ${episode} Step ${step}${score}`);
  }
  const fleet = frame.fleet_summary;
  const online = Number.isFinite(fleet?.online) ? `${fleet.online}/${fleet.total}` : "6";
  fields.push(`ROSY Fleet ${online}대 (rosy_42/45/46 · arm_s/a/b)`, frame.run_id);
  if (frame.safety?.estop === true) fields.push("비상정지(E-STOP)");
  return fields.filter(Boolean).join(" · ");
}

export function formatRoundtripSummary(verification, report) {
  if (!verification && !report) return { visible: false, state: "", badge: "", note: "" };
  const verdict = verification?.verdict;
  const ov = report?.overall_verdict;
  let state = verdict === "refused" ? "error" : verdict === "verified" ? "ready" : "warning";
  let badge = state === "error" ? "검증 거부" : state === "ready" ? "검증 완료" : "검증 미확정";
  if (ov === "rejected") {
    state = "error";
    badge = "왕복 거절";
  } else if (!verification && report) {
    state = ov === "simulation_passed" && !report.inconclusive ? "ready" : "warning";
    badge = report.inconclusive ? "판정 보류" : ov === "simulation_passed" ? "시뮬 통과" : "검증 대기";
  } else if (report?.inconclusive === true && state === "ready") {
    state = "warning";
    badge = "판정 보류";
  }
  const hash = (verification?.world_spec_sha256 ?? report?.world_spec_sha256)?.slice(0, 8);
  const fields = [hash, ov, report?.contact_claim];
  if (report?.inconclusive === true) fields.push("판정 보류");
  if (typeof report?.real_accepted === "boolean") {
    fields.push(report.real_accepted ? "실물 수용" : "실물 미수용");
  }
  return { visible: true, state, badge, note: fields.filter(Boolean).join(" · ") };
}

export function realMapMismatch(world) {
  const parity = world?.parity;
  if (world?.adapter !== "real" || parity?.map_match !== false ||
      parity.reasons?.length !== 1 || parity.reasons[0] !== "site_map_sha256_mismatch") return "";
  const { bundle_map_version: bundle, live_map_version: live } = parity;
  if (bundle == null || live == null) return "현장 지도와 검증 번들의 내용이 다릅니다";
  if (bundle === live) return `지도 내용 차이 (번들·현장 v${live})`;
  return `지도 버전 차이 (번들 v${bundle} / 현장 v${live})`;
}
