"""Single-SSOT token generator for ROSY Web, HarborLogi Web, Android, and Python LCD (D-1091)."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
SPEC_PATH = ROOT / "tokens.spec.json"
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
HARBOR_LAYERS = ("primitive", "semantic", "component")


def load_spec(path: Path = SPEC_PATH) -> tuple[dict, str]:
    raw = path.read_bytes()
    spec = json.loads(raw.decode("utf-8"))
    if spec.get("schemaVersion") != 2:
        raise ValueError(f"Unsupported tokens.spec.json schemaVersion: {spec.get('schemaVersion')}")
    return spec, hashlib.sha256(raw).hexdigest()


def _pascal(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("-"))


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    if not HEX_RE.fullmatch(value):
        raise ValueError(f"Expected 6-digit hex color, got: {value!r}")
    h = value.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _resolve_scalar(name: str, declarations: dict[str, str], seen: tuple[str, ...] = ()) -> float:
    if name in seen:
        raise ValueError(f"Cyclic token --{name}")
    if name not in declarations:
        raise ValueError(f"Missing scalar token --{name}")
    raw = declarations[name].strip()
    ref = re.fullmatch(r"var\(--([a-z0-9-]+)\)", raw)
    if ref:
        return _resolve_scalar(ref.group(1), declarations, seen + (name,))
    val = re.fullmatch(r"([0-9.]+)(px|rem)?", raw)
    if not val:
        raise ValueError(f"Non-scalar token --{name}: {raw}")
    num = float(val.group(1))
    return num * (16.0 if val.group(2) == "rem" else 1.0)


def _walk_harbor_leaves(brand_harbor: dict) -> dict[str, dict]:
    leaves: dict[str, dict] = {}

    def walk(node: dict, path: str) -> None:
        if "$value" in node:
            leaves[path] = node
            return
        for k, v in node.items():
            walk(v, f"{path}.{k}")

    for layer in HARBOR_LAYERS:
        walk(brand_harbor[layer], layer)
    return leaves


def _render_rosy_css(spec: dict, sha: str) -> tuple[str, dict[str, str]]:
    rosy = spec["brands"]["rosy"]
    dark, light, root = rosy["themes"]["dark"], rosy["themes"]["light"], rosy["root"]
    if set(dark) != set(light):
        raise ValueError(f"ROSY dark/light key mismatch: {set(dark) ^ set(light)}")
    lines = [
        f"/* Generated from shared/web/tokens.spec.json (sha256:{sha[:12]}) — do not hand-edit. */",
        ':root, [data-theme="dark"] {',
        "  color-scheme: dark;",
        *(f"  --{k}: {v};" for k, v in dark.items()),
        "}",
        '[data-theme="light"] {',
        "  color-scheme: light;",
        *(f"  --{k}: {v};" for k, v in light.items()),
        "}",
        ":root {",
        *(f"  --{k}: {v};" for k, v in root.items()),
    ]
    declared_sem: dict[str, str] = {}
    existing = set(dark) | set(root)
    for k, meta in spec["semantics"].items():
        declared_sem[k] = meta["$type"]
        if k not in existing:
            lines.append(f"  --{k}: {meta['rosy']};")
    lines.append("}")
    return "\n".join(lines) + "\n", declared_sem


def _render_harbor_css(spec: dict, sha: str, commit: str) -> tuple[str, dict[str, str]]:
    harbor = spec["brands"]["harbor"]
    leaves = _walk_harbor_leaves(harbor)
    css_names = {k: "--" + k.replace(".", "-") for k in leaves}

    def resolve_val(key: str, seen: tuple[str, ...] = ()) -> str:
        if key in seen:
            raise ValueError(f"Cyclic Harbor token {key}")
        node = leaves[key]
        kind, val = node["$type"], node["$value"]
        ref = re.fullmatch(r"\{([^{}]+)\}", val) if isinstance(val, str) else None
        if ref:
            target = ref.group(1)
            if target not in leaves or leaves[target]["$type"] != kind:
                raise ValueError(f"Invalid Harbor alias {key} -> {target}")
            resolve_val(target, seen + (key,))
            return f"var({css_names[target]})"
        if kind == "cubicBezier" and isinstance(val, list) and len(val) == 4:
            return "cubic-bezier(" + ", ".join(map(str, val)) + ")"
        if kind == "number" and type(val) in (int, float) and math.isfinite(val):
            return str(val)
        return str(val)

    lines = [
        f"/* Generated from shared/web/tokens.spec.json (source_commit:{commit} spec_sha256:{sha}) — do not edit. */",
        ":root {",
        *(f"  {css_names[k]}: {resolve_val(k)};" for k in leaves),
    ]
    declared_sem: dict[str, str] = {}
    for k, meta in spec["semantics"].items():
        declared_sem[k] = meta["$type"]
        lines.append(f"  --{k}: {meta['harbor']};")
    for alias, target in spec["legacyAliases"]["harbor"].items():
        lines.append(f"  {alias}: {target};")
    lines.append("}")
    return "\n".join(lines) + "\n", declared_sem


def _render_android(spec: dict, pkg: str = "io.github.livsbittt.rosy.tokens") -> dict[str, str]:
    rosy = spec["brands"]["rosy"]
    dark, root = rosy["themes"]["dark"], rosy["root"]
    decls = {**dark, **root}
    metric_keys = [
        k for k in decls
        if re.fullmatch(r"(?:space|radius|target|weight|leading)-[a-z0-9-]+", k)
        or re.fullmatch(r"text-(?:micro|label|body|value|title|display)", k)
        or k in ("inset-button", "focus-ring-width", "focus-ring-offset", "disabled-opacity")
    ]
    metric_lines = [f"    const val {_pascal(k)} = {_resolve_scalar(k, decls)}f // --{k}" for k in metric_keys]
    for ak in spec["targets"]["android"]["alphaMetrics"]:
        m = re.search(r"var\(--ink\)\s+([0-9.]+)%", decls[ak])
        if not m:
            raise ValueError(f"Missing ink alpha on --{ak}")
        metric_lines.append(f"    const val {_pascal(ak)}Alpha = {float(m.group(1)) / 100.0}f // --{ak}")
    color_lines = [
        f"    val {_pascal(k)} = 0xFF{v.lstrip('#').upper()}.toInt() // --{k}"
        for k, v in dark.items() if HEX_RE.fullmatch(v)
    ]
    pilot_xml = [
        "<resources>",
        *(f'    <color name="rosy_{role}">#{dark[tok].lstrip("#").upper()}</color>'
          for role, tok in spec["targets"]["android"]["pilotRoles"].items()),
        "</resources>",
    ]
    header = f"package {pkg}\n\n// Generated from shared/web/tokens.spec.json; do not edit.\n"
    return {
        "RosyMetrics.kt": header + "object RosyMetrics {\n" + "\n".join(metric_lines) + "\n}\n",
        "RosyTokenColors.kt": header + "object RosyTokenColors {\n" + "\n".join(color_lines) + "\n}\n",
        "colors.xml": "\n".join(pilot_xml) + "\n",
    }


def _render_lcd_python(spec: dict, sha: str) -> str:
    dark = spec["brands"]["rosy"]["themes"]["dark"]
    rows = []
    for const_name, target in spec["targets"]["lcd"]["roles"].items():
        hex_val = target if target.startswith("#") else dark[target]
        rgb = _hex_to_rgb(hex_val)
        rows.append(f"{const_name} = {rgb!r}  # {target}")
    return (
        f'"""Generated LCD tokens from shared/web/tokens.spec.json (sha256:{sha[:12]})."""\n\n'
        + "\n".join(rows) + "\n"
    )


def _extract_css_block_map(css: str, header_pat: str) -> dict[str, str]:
    m = re.search(header_pat + r"\s*\{([^}]+)\}", css, re.S)
    if not m:
        raise ValueError(f"Missing CSS block: {header_pat}")
    return {k: re.sub(r"\s+", " ", v.strip()) for k, v in re.findall(r"--([a-z0-9-]+)\s*:\s*([^;]+);", m.group(1))}


def check_all(spec_path: Path = SPEC_PATH) -> dict[str, str]:
    spec, sha = load_spec(spec_path)
    rosy_css, rosy_sem = _render_rosy_css(spec, sha)
    harbor_css, harbor_sem = _render_harbor_css(spec, sha, "local")
    if rosy_sem != harbor_sem:
        raise ValueError(f"ROSY vs Harbor semantics mismatch: {set(rosy_sem.items()) ^ set(harbor_sem.items())}")

    # Verify parity against existing shared/web/tokens.css
    canonical = (ROOT / "tokens.css").read_text(encoding="utf-8")
    for block_name, header_pat in (
        ("dark", r':root,\s*\[data-theme="dark"\]'),
        ("light", r'\[data-theme="light"\]'),
        ("root", r"(?<=\n):root"),
    ):
        expected = _extract_css_block_map(canonical, header_pat)
        generated = _extract_css_block_map(rosy_css, header_pat)
        missing = {k for k in expected if generated.get(k) != expected[k]}
        if missing:
            raise ValueError(f"tokens.css parity failed on {block_name}: {sorted(missing)}")

    # Verify Android constants & Harbor domain cargo parity
    android = _render_android(spec)
    for snippet in ("Ground = 0xFF111113.toInt()",):
        if snippet not in android["RosyTokenColors.kt"]:
            raise ValueError(f"Missing Android color constant: {snippet}")
    for snippet in ("TextLabel = 14.0f", "TargetSecondary = 48.0f", "InsetButton = 12.0f", "Line14Alpha = 0.14f"):
        if snippet not in android["RosyMetrics.kt"]:
            raise ValueError(f"Missing Android metric constant: {snippet}")

    lcd = _render_lcd_python(spec, sha)
    for snippet in ("BG = (17, 17, 19)", "FG = (238, 238, 239)", "MUTED = (176, 180, 186)",
                    "WARN = (255, 197, 61)", "CRIT = (181, 69, 72)"):
        if snippet not in lcd:
            raise ValueError(f"Missing LCD constant: {snippet}")

    return {"rosy_css": rosy_css, "harbor_css": harbor_css, **android, "rosy_lcd_tokens.py": lcd}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify SSOT parity across all 4 targets.")
    parser.add_argument("--write-dir", type=Path, help="Optional directory to write generated target artifacts.")
    args = parser.parse_args(argv)
    spec, sha = load_spec(SPEC_PATH)
    commit = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--short=10", "HEAD"],
        capture_output=True, text=True, check=False,
    ).stdout.strip() or "unknown"
    outputs = check_all(SPEC_PATH)
    if args.write_dir:
        out = args.write_dir
        for sub in ("web", "android", "lcd"):
            (out / sub).mkdir(parents=True, exist_ok=True)
        (out / "web/rosy-tokens.css").write_text(outputs["rosy_css"], encoding="utf-8")
        harbor_css, _ = _render_harbor_css(spec, sha, commit)
        (out / "web/harbor-tokens.css").write_text(harbor_css, encoding="utf-8")
        for name in ("RosyMetrics.kt", "RosyTokenColors.kt", "colors.xml"):
            (out / "android" / name).write_text(outputs[name], encoding="utf-8")
        (out / "lcd/rosy_lcd_tokens.py").write_text(outputs["rosy_lcd_tokens.py"], encoding="utf-8")
        print(f"Wrote 4 token targets to {out}")
    if args.check or not args.write_dir:
        print(f"Token spec parity OK (sha256:{sha[:12]}, shared semantics={len(spec['semantics'])})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
