"""Shared LCD palette constants backed by shared/web/tokens.css (D-82, D-345, D-359).

ROS-free and PIL-free single source of truth for the robot LCD modules
(info_screen.py, character.py, light_assist.py).
"""

# Synced dark-palette tokens (shared/web/tokens.css :root, [data-theme="dark"]).
_BG = (17, 17, 19)  # --ground #111113
_FG = (238, 238, 239)  # --ink #eeeeef
_MUTED = (176, 180, 186)  # --ink-quiet #b0b4ba
_NOMINAL = _FG
_WARN = (255, 197, 61)  # --status-warn #ffc53d
_CRIT = (181, 69, 72)  # --status-crit #b54548
_BRAND_ROSE = (231, 150, 243)  # --brand-rose #e796f3

# Hardware-legibility LCD constants (intentional ST7789 panel-contrast mappings).
PINK = (238, 79, 203)  # token-exempt: character face pink (#ee4fcb) tuned for 32x24 glance luma > 90
BLUSH = (132, 36, 108)  # token-exempt: warm cheek accent (#84246c, luma ~73 below 32x24 threshold)
BLACK = (0, 0, 0)  # token-exempt: pure black face canvas for ST7789 backlight contrast
CATCH = (255, 236, 248)  # token-exempt: warm-white eye specular catchlight (#ffecf8)
IDENTIFY_BLUE = (0, 110, 255)  # token-exempt: overhead-camera robot identification patch
IDENTIFY_AMBER = (255, 165, 0)  # token-exempt: overhead-camera robot identification patch
LIGHT_ASSIST_BG = (255, 255, 255)  # token-exempt: full-white LCD illumination card fill

SYNCED_TOKENS: dict[str, tuple[tuple[int, int, int], str]] = {
    "--ground": (_BG, "#111113"),
    "--ink": (_FG, "#eeeeef"),
    "--ink-quiet": (_MUTED, "#b0b4ba"),
    "--status-warn": (_WARN, "#ffc53d"),
    "--status-crit": (_CRIT, "#b54548"),
    "--brand-rose": (_BRAND_ROSE, "#e796f3"),
}
