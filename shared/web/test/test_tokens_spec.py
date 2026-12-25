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
    lcd = outputs["rosy_lcd_tokens.py"]
    synced_block = "\n".join([
        "_BG = (17, 17, 19)  # --ground #111113",
        "_FG = (238, 238, 239)  # --ink #eeeeef",
        "_MUTED = (176, 180, 186)  # --ink-quiet #b0b4ba",
        "_NOMINAL = _FG",
        "_WARN = (255, 197, 61)  # --status-warn #ffc53d",
        "_CRIT = (181, 69, 72)  # --status-crit #b54548",
        "_BRAND_ROSE = (231, 150, 243)  # --brand-rose #e796f3",
    ])
    assert synced_block in lcd, lcd
    for expected in (
        "PINK = (238, 79, 203)  # token-exempt:",
        "BLUSH = (132, 36, 108)  # token-exempt:",
        "BLACK = (0, 0, 0)  # token-exempt:",
        "CATCH = (255, 236, 248)  # token-exempt:",
        "IDENTIFY_BLUE = (0, 110, 255)  # token-exempt:",
        "IDENTIFY_AMBER = (255, 165, 0)  # token-exempt:",
        "LIGHT_ASSIST_BG = (255, 255, 255)  # token-exempt:",
        "SYNCED_TOKENS: dict[str, tuple[tuple[int, int, int], str]] = {",
        '"--ground": (_BG, "#111113"),',
        '"--brand-rose": (_BRAND_ROSE, "#e796f3"),',
    ):
        assert expected in lcd, expected


def test_rosy_semantics_cover_core_tokens_without_harbor():
    gen = _generator()
    data, sha = gen.load_spec(ROOT / "tokens.spec.json")
    assert "harbor" not in data["brands"]
    assert "harborWeb" not in data["targets"]
    _, rosy_sem = gen._render_rosy_css(data, sha)
    assert len(rosy_sem) >= 35
