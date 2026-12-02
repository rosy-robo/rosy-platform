"""G1 golden path checker (tools/sim/golden_g1.py): one short run reaches Fleet, rearms dispatch, writes its JSON."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools" / "sim") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "sim"))

import golden_g1  # noqa: E402
import golden_g1_site  # noqa: E402


def test_golden_g1_virtual_run_passes_fleet_start_and_writes_its_result(tmp_path: Path, capsys) -> None:
    out = tmp_path / "g1.json"
    code = golden_g1.main(["--out", str(out), "--budget-s", "10"])
    result = json.loads(out.read_text(encoding="utf-8"))

    assert result["schema"] == "rosy.golden-g1.v1" and result["stage"] == "virtual"
    steps = {s["step"]: s for s in result["steps"]}
    assert steps["S1"]["status"] == "PASS", steps["S1"]
    assert steps["S2"]["status"] == "PASS", steps["S2"]
    assert steps["S3"]["status"] == "PASS", steps["S3"]  # #27: a real trip job, not the goal fallback
    # The cell owner needs AF_UNIX + SO_PEERCRED: Linux (CI) walks the arm chain, elsewhere S5 and S6 are honest GAPs.
    arm = golden_g1_site.arm_supported() == ""
    for name in ("S5", "S6"):
        assert steps[name]["status"] == ("PASS" if arm else "GAP"), steps[name]
    for step in result["steps"]:
        assert step["step"] in golden_g1.STEPS
        assert step["status"] in ("PASS", "FAIL", "GAP")
        assert isinstance(step["reason"], str) and step["reason"]
        assert isinstance(step["seconds"], float) and step["seconds"] >= 0
    failed = [s for s in result["steps"] if s["status"] == "FAIL"]
    assert code == (1 if failed else 0)
    assert result["status"] == ("FAIL" if failed else "GAP" if any(s["status"] == "GAP" for s in result["steps"])
                                else "PASS")
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last == result["summary"] and last.startswith("G1 virtual: S1 PASS S2 PASS")
