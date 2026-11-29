import test from "node:test";
import assert from "node:assert/strict";

const vendor = await import("/common/vendor/htm-preact.esm.min.js");
const preactUi = await import("/common/preact-ui.js");
const hosts = await import("/console/assets/cockpit-hosts.js");

test("vendored htm/preact, UiButton bridge, and pure-DOM cockpit hosts export clean ESM symbols", (t) => {
  for (const sym of ["html", "render", "useEffect", "useRef", "useState", "useMemo"]) {
    assert.equal(typeof vendor[sym], "function", `missing vendor export ${sym}`);
  }
  assert.equal(typeof preactUi.UiButton, "function");
  for (const sym of ["createRobot3dHost", "createTelemetryChartHost", "renderPanelKvList"]) {
    assert.equal(typeof hosts[sym], "function", `missing host export ${sym}`);
  }
  for (const retired of ["Robot3dHost", "TelemetryChartHost", "PanelKvList"]) {
    assert.equal(hosts[retired], undefined, `retired Preact host ${retired} still exported`);
  }

  const prevDoc = globalThis.document;
  const mkEl = (tag) => {
    const el = {
      tagName: tag.toUpperCase(),
      className: "",
      children: [],
      textContent: "",
      append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = [...nodes]; },
      get firstElementChild() { return this.children[0] || null; },
    };
    return el;
  };
  globalThis.document = { createElement: mkEl };
  t.after(() => { globalThis.document = prevDoc; });

  const container = mkEl("div");
  const dl = hosts.renderPanelKvList(container, [["ID", "rosy_01"], ["연결", undefined]]);
  assert.equal(dl.tagName, "DL");
  assert.equal(dl.className, "robot-panel-kv");
  assert.equal(dl.children.length, 4);
  assert.equal(dl.children[0].textContent, "ID");
  assert.equal(dl.children[1].textContent, "rosy_01");
  assert.equal(dl.children[2].textContent, "연결");
  assert.equal(dl.children[3].textContent, "정보 없음");
});
