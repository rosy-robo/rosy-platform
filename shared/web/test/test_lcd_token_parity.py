"""LCD token module parity and wiring checks against shared/web/tokens.css."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys

import surface_registry as registry
import test_token_parity as token_parity
import token_themes

ROOT = Path(__file__).resolve().parents[3]
TOKENS = ROOT / "shared" / "web" / "tokens.css"
FACE_DIR = ROOT / "middleware" / "robot_ui" / "face"
EMOTION_DIR = FACE_DIR / "emotion"
LCD_TOKENS = EMOTION_DIR / "rosy_lcd_tokens.py"
LCD_CONSUMERS = (
    EMOTION_DIR / "info_screen.py",
    EMOTION_DIR / "character.py",
    EMOTION_DIR / "light_assist.py",
)

# Intentional hardware-legibility LCD colors that stay outside CSS web tokens:
# - PINK / BLUSH / BLACK / CATCH: ST7789 emotion character palette tuned for
#   32x24 glance silhouette luma (> 90 for PINK, ~73 below threshold for BLUSH)
#   and shipped 20-frame GIF assets.
# - IDENTIFY_BLUE / IDENTIFY_AMBER: full-saturation overhead-camera patches.
# - LIGHT_ASSIST_BG: full-white LCD illumination mode.
EXPECTED_HARDWARE_EXEMPT = {
    "PINK": (238, 79, 203),
    "BLUSH": (132, 36, 108),
    "BLACK": (0, 0, 0),
    "CATCH": (255, 236, 248),
    "IDENTIFY_BLUE": (0, 110, 255),
    "IDENTIFY_AMBER": (255, 165, 0),
    "LIGHT_ASSIST_BG": (255, 255, 255),
}


def _load_lcd_tokens():
    spec = importlib.util.spec_from_file_location("rosy_lcd_tokens_under_test", LCD_TOKENS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_rosy_lcd_tokens_parses_and_matches_tokens_css():
    source = LCD_TOKENS.read_text(encoding="utf-8")
    ast.parse(source, filename=str(LCD_TOKENS))
    mod = _load_lcd_tokens()

    dark = {f"--{name}": value for name, value in token_themes.palettes(TOKENS.read_text(encoding="utf-8"))["dark"].items()}
    assert mod.SYNCED_TOKENS, "SYNCED_TOKENS must declare tokens synced with tokens.css"
    for css_name, (rgb, hex_value) in mod.SYNCED_TOKENS.items():
        assert css_name in dark, f"{css_name} missing from tokens.css dark palette"
        assert hex_value.lower() == dark[css_name], f"{css_name}: {hex_value} != {dark[css_name]}"
        expected_rgb = tuple(int(dark[css_name][i:i + 2], 16) for i in (1, 3, 5))
        assert rgb == expected_rgb, f"{css_name}: {rgb} != {expected_rgb}"

    assert mod._NOMINAL == mod._FG
    for name, expected_rgb in EXPECTED_HARDWARE_EXEMPT.items():
        assert getattr(mod, name) == expected_rgb, f"{name} hardware contrast tuple drifted"

    problems = token_parity.parity_problems(dark, "rosy_lcd_tokens.py", source)
    assert problems == [], problems


def test_all_lcd_modules_import_rosy_lcd_tokens():
    for path in LCD_CONSUMERS:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and node.module.endswith("rosy_lcd_tokens")
        ]
        assert imports, f"{path.name} must import palette constants from rosy_lcd_tokens"


def test_surfaces_yaml_points_robot_face_token_copy_to_rosy_lcd_tokens():
    rows = {row["id"]: row for row in registry.load()}
    assert rows["robot-face"]["token_copy"] == "middleware/robot_ui/face/emotion/rosy_lcd_tokens.py"


def test_lcd_consumers_have_no_raw_rgb_literals():
    import re
    pat = re.compile(r"^[A-Z_]+\s*=\s*\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\)", re.M)
    for path in LCD_CONSUMERS:
        hits = pat.findall(path.read_text(encoding="utf-8"))
        assert not hits, f"{path.name} defines raw RGB constant(s) instead of importing rosy_lcd_tokens: {hits}"
