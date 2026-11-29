"""Verify tokens.spec.json single-SSOT generation and 100% shared semantics parity (D-1091)."""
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


def test_tokens_spec_parity_across_all_four_targets():
    gen = _generator()
    outputs = gen.check_all(ROOT / "tokens.spec.json")
    assert "--semantic-cargo-orange" in outputs["harbor_css"]
    assert "rosy_background" in outputs["colors.xml"]
    assert "LIGHT_ASSIST = (255, 255, 255)" in outputs["rosy_lcd_tokens.py"]


def test_rosy_and_harbor_share_identical_semantic_keyset_and_types():
    gen = _generator()
    data, sha = gen.load_spec(ROOT / "tokens.spec.json")
    _, rosy_sem = gen._render_rosy_css(data, sha)
    _, harbor_sem = gen._render_harbor_css(data, sha, "test")
    assert rosy_sem == harbor_sem and len(rosy_sem) >= 35
