import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../web/factory-live-ui.js", import.meta.url), "utf8");
const { factoryMetaText, formatRoundtripSummary } =
  await import(`data:text/javascript,${encodeURIComponent(source)}`);

test("factory metadata labels contract-only frames", () => {
  assert.match(factoryMetaText({ claim_scope: "contract_only" }, "S3", "SIM"), /계약 전용/);
  assert.doesNotMatch(factoryMetaText({}, "S3", "SIM"), /계약 전용/);
});

test("roundtrip summary is hidden without evidence", () => {
  assert.deepEqual(formatRoundtripSummary(null, null), {
    visible: false, state: "", badge: "", note: "",
  });
});

test("roundtrip summary displays the verification verdict and short spec hash", () => {
  for (const [verdict, state] of [["verified", "ready"], ["unconfirmed", "warning"], ["refused", "error"]]) {
    const summary = formatRoundtripSummary({ verdict, world_spec_sha256: "0123456789abcdef" }, null);
    assert.equal(summary.visible, true);
    assert.equal(summary.state, state);
    assert.match(summary.note, /01234567\b/);
  }
});

test("roundtrip summary includes the reported claim and explicit real acceptance", () => {
  const report = {
    overall_verdict: "contract_pass_physics_pending", contact_claim: "not_evaluated",
    inconclusive: true, real_accepted: false,
  };
  const summary = formatRoundtripSummary({ verdict: "verified" }, report);
  assert.equal(summary.state, "warning");
  assert.equal(summary.badge, "판정 보류");
  assert.match(summary.note, /contract_pass_physics_pending/);
  assert.match(summary.note, /not_evaluated/);
  assert.match(summary.note, /판정 보류/);
  assert.match(summary.note, /실물 미수용/);
  const rejected = formatRoundtripSummary({ verdict: "verified" }, { ...report, overall_verdict: "rejected" });
  assert.equal(rejected.state, "error");
  assert.equal(rejected.badge, "왕복 거절");
  assert.equal(formatRoundtripSummary({ verdict: "refused" }, report).state, "error");
  assert.equal(formatRoundtripSummary(null, report).visible, true);
  assert.equal(formatRoundtripSummary(null, report).state, "warning");
  assert.match(formatRoundtripSummary(null, { real_accepted: true }).note, /실물 수용/);
});
