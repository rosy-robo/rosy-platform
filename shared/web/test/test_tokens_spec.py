"""Verify tokens.spec.json single-SSOT generation and ROSY target parity (D-1091)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _generator():
    path = ROOT / "tools/generate_tokens.py"
    spec = importlib.util.spec_from_file_location("generate_tokens", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_tokens_spec_parity_across_all_three_rosy_targets():
    gen = _generator()
    outputs = gen.check_all(ROOT / "tokens.spec.json")
    assert "harbor_css" not in outputs
    assert "--surface-canvas: var(--ground);" in outputs["rosy_css"]
    assert "RosyTokenColors" in outputs["RosyTokenColors.kt"]
    assert "RosyMetrics" in outputs["RosyMetrics.kt"]
    assert "rosy_background" in outputs["colors.xml"]
    assert "LIGHT_ASSIST = (255, 255, 255)" in outputs["rosy_lcd_tokens.py"]


def test_rosy_semantics_cover_core_tokens_without_harbor():
    gen = _generator()
    data, sha = gen.load_spec(ROOT / "tokens.spec.json")
    assert "harbor" not in data["brands"]
    assert "harborWeb" not in data["targets"]
    _, rosy_sem = gen._render_rosy_css(data, sha)
    assert len(rosy_sem) >= 35
