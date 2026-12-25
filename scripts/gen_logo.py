#!/usr/bin/env python3
"""
BlooDB Parametric Visual Identity & SVG Asset Generator (Zero-Dependency)

Generates the complete 12-file BlooDB vector brand suite mathematically:
  - 1:1 Equal Visual Height (74.0px): Symbol outer height matches 'BLOODB' wordmark.
  - Symbol:   blood-lang bitangent viscous droplet (r_tip=3.4, r_base=25.8, 60 deg cone)
              sliced by 45-degree stepped BPAG slotted-page cuts (constant normal gap,
              zero <clipPath> dependency via analytical circle-chord intersections).
  - Wordmark: 100% Outlined (stroke-free closed polygons) 45-degree chamfered ALL-CAPS
              'BLOODB' ('BLOO' + 'DB' 2-tone split, or monochrome).
  - Filter:   Optional blood-lang.org '#bs-ink' fractalNoise + displacement stamp bleed.

Usage:
  python3 scripts/gen_logo.py                  # Writes all 12 SVGs to ./assets/svg
  python3 scripts/gen_logo.py --out-dir assets # Custom output directory
  python3 scripts/gen_logo.py --print-studio   # Prints studio.blood inline SVG & favicon
"""

from __future__ import annotations

import argparse
import math
import urllib.parse
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Palette:
    bg: str
    ink: str
    crimson: str


DARK_PALETTE = Palette(bg="#090909", ink="#e3e1dd", crimson="#dc1f3a")
LIGHT_PALETTE = Palette(bg="#faf9f7", ink="#090909", crimson="#c81932")
MONO_WHITE = Palette(bg="#090909", ink="#ffffff", crimson="#ffffff")
MONO_BLACK = Palette(bg="#ffffff", ink="#090909", crimson="#090909")


def fmt(val: float) -> str:
    """Format float compactly (max 2 decimals, stripping trailing zeros)."""
    s = f"{val:.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def circle_x(cx: float, cy: float, r: float, y: float, side: str) -> float:
    """Analytical x-intersection of horizontal line y with circle (cx, cy, r)."""
    dy = y - cy
    disc = r * r - dy * dy
    if disc < 0.0:
        raise ValueError(f"y={y} lies outside circle (cy={cy}, r={r})")
    dx = math.sqrt(disc)
    return cx - dx if side == "left" else cx + dx


def build_stepped_drop_paths(
    cx: float,
    cy_b: float,
    r_base: float = 25.8,
    r_tip: float = 3.4,
    gap: float = 3.8,
    half_angle_deg: float = 30.0,
) -> list[str]:
    """Construct the 3 closed SVG <path> strings of the 45-degree Stepped Blood-Drop."""
    theta = math.radians(half_angle_deg)
    sin_t, cos_t = math.sin(theta), math.cos(theta)
    cy_t = cy_b - (r_base - r_tip) / sin_t

    tx_off = r_tip * cos_t
    ty = cy_t - r_tip * sin_t
    bx_off = r_base * cos_t
    by = cy_b - r_base * sin_t

    scale = r_base / 25.8
    delta = gap * (math.sqrt(2.0) - 1.0)

    step1 = 5.0 * scale
    y1_l, y1_r = cy_b - step1, cy_b
    x1 = cx - 0.8 * scale

    step2 = 5.0 * scale
    y2_l = cy_b + 8.6 * scale
    y2_r = y2_l + step2
    x2 = cx - 10.5 * scale

    x1_r_out = circle_x(cx, cy_b, r_base, y1_r, "right")
    x1_l_out = circle_x(cx, cy_b, r_base, y1_l, "left")
    p1 = (
        f"M{fmt(cx - tx_off)} {fmt(ty)}"
        f"A{fmt(r_tip)} {fmt(r_tip)} 0 0 1 {fmt(cx + tx_off)} {fmt(ty)}"
        f"L{fmt(cx + bx_off)} {fmt(by)}"
        f"A{fmt(r_base)} {fmt(r_base)} 0 0 1 {fmt(x1_r_out)} {fmt(y1_r)}"
        f"H{fmt(x1 + step1)}L{fmt(x1)} {fmt(y1_l)}H{fmt(x1_l_out)}"
        f"A{fmt(r_base)} {fmt(r_base)} 0 0 1 {fmt(cx - bx_off)} {fmt(by)}Z"
    )

    y2_tl, y2_tr = y1_l + gap, y1_r + gap
    x2_tl_out = circle_x(cx, cy_b, r_base, y2_tl, "left")
    x2_tr_out = circle_x(cx, cy_b, r_base, y2_tr, "right")
    x2_br_out = circle_x(cx, cy_b, r_base, y2_r, "right")
    x2_bl_out = circle_x(cx, cy_b, r_base, y2_l, "left")
    p2 = (
        f"M{fmt(x2_tl_out)} {fmt(y2_tl)}"
        f"H{fmt(x1 - delta)}L{fmt(x1 + step1 - delta)} {fmt(y2_tr)}H{fmt(x2_tr_out)}"
        f"A{fmt(r_base)} {fmt(r_base)} 0 0 1 {fmt(x2_br_out)} {fmt(y2_r)}"
        f"H{fmt(x2 + step2)}L{fmt(x2)} {fmt(y2_l)}H{fmt(x2_bl_out)}"
        f"A{fmt(r_base)} {fmt(r_base)} 0 0 1 {fmt(x2_tl_out)} {fmt(y2_tl)}Z"
    )

    y3_tl, y3_tr = y2_l + gap, y2_r + gap
    x3_tl_out = circle_x(cx, cy_b, r_base, y3_tl, "left")
    x3_tr_out = circle_x(cx, cy_b, r_base, y3_tr, "right")
    p3 = (
        f"M{fmt(x3_tl_out)} {fmt(y3_tl)}"
        f"H{fmt(x2 - delta)}L{fmt(x2 + step2 - delta)} {fmt(y3_tr)}H{fmt(x3_tr_out)}"
        f"A{fmt(r_base)} {fmt(r_base)} 0 0 1 {fmt(x3_tl_out)} {fmt(y3_tl)}Z"
    )
    return [p1, p2, p3]


def poly_to_svg_path(outer: list[tuple[float, float]], holes: list[list[tuple[float, float]]]) -> str:
    """Serialize outer clockwise contour + counter-clockwise holes as a compound SVG path."""
    parts = ["M" + "L".join(f"{fmt(x)} {fmt(y)}" for x, y in outer) + "Z"]
    for hole_cw in holes:
        hole_ccw = list(reversed(hole_cw))
        parts.append("M" + "L".join(f"{fmt(x)} {fmt(y)}" for x, y in hole_ccw) + "Z")
    return "".join(parts)


def build_outlined_wordmark_paths(
    x0: float = 95.0,
    cy: float = 54.0,
    cap_half: float = 32.0,
    hw: float = 5.0,
) -> tuple[str, str]:
    """Build 100% outlined (stroke-free) compound <path> strings for 'BLOO' and 'DB'."""
    yt, ym, yb = cy - cap_half, cy, cy + cap_half
    c, cd, wn = 10.0, 16.0, 8.0
    s = hw * (math.sqrt(2.0) - 1.0)
    r2 = hw * math.sqrt(2.0)

    def glyph_b(x: float, w: float = 34.0) -> str:
        xr = x + w
        outer = [
            (x - hw, yt - hw),
            (xr - c + s, yt - hw),
            (xr + hw, yt + c - s),
            (xr + hw, ym - wn + s),
            (xr - wn + r2, ym),
            (xr + hw, ym + wn - s),
            (xr + hw, yb - c + s),
            (xr - c + s, yb + hw),
            (x - hw, yb + hw),
        ]
        hole_top = [
            (x + hw, yt + hw),
            (xr - c - s, yt + hw),
            (xr - hw, yt + c + s),
            (xr - hw, ym - wn - s),
            (xr - wn - s, ym - hw),
            (x + hw, ym - hw),
        ]
        hole_bot = [
            (x + hw, ym + hw),
            (xr - wn - s, ym + hw),
            (xr - hw, ym + wn + s),
            (xr - hw, yb - c - s),
            (xr - c - s, yb - hw),
            (x + hw, yb - hw),
        ]
        return poly_to_svg_path(outer, [hole_top, hole_bot])

    def glyph_l(x: float, w: float = 30.0) -> str:
        outer = [
            (x - hw, yt - hw),
            (x + hw, yt - hw),
            (x + hw, yb - hw),
            (x + w + hw, yb - hw),
            (x + w + hw, yb + hw),
            (x - hw, yb + hw),
        ]
        return poly_to_svg_path(outer, [])

    def glyph_o(x: float, w: float = 36.0) -> str:
        xr = x + w
        outer = [
            (x + c - s, yt - hw),
            (xr - c + s, yt - hw),
            (xr + hw, yt + c - s),
            (xr + hw, yb - c + s),
            (xr - c + s, yb + hw),
            (x + c - s, yb + hw),
            (x - hw, yb - c + s),
            (x - hw, yt + c - s),
        ]
        hole = [
            (x + c + s, yt + hw),
            (xr - c - s, yt + hw),
            (xr - hw, yt + c + s),
            (xr - hw, yb - c - s),
            (xr - c - s, yb - hw),
            (x + c + s, yb - hw),
            (x + hw, yb - c - s),
            (x + hw, yt + c + s),
        ]
        return poly_to_svg_path(outer, [hole])

    def glyph_d(x: float, w: float = 36.0) -> str:
        xr = x + w
        outer = [
            (x - hw, yt - hw),
            (xr - cd + s, yt - hw),
            (xr + hw, yt + cd - s),
            (xr + hw, yb - cd + s),
            (xr - cd + s, yb + hw),
            (x - hw, yb + hw),
        ]
        hole = [
            (x + hw, yt + hw),
            (xr - cd - s, yt + hw),
            (xr - hw, yt + cd + s),
            (xr - hw, yb - cd - s),
            (xr - cd - s, yb - hw),
            (x + hw, yb - hw),
        ]
        return poly_to_svg_path(outer, [hole])

    b1_x = x0
    l_x = b1_x + 53.0
    o1_x = l_x + 48.0
    o2_x = o1_x + 54.0
    d_x = o2_x + 55.0
    b2_x = d_x + 55.0

    bloo_d = glyph_b(b1_x) + glyph_l(l_x) + glyph_o(o1_x) + glyph_o(o2_x)
    db_d = glyph_d(d_x) + glyph_b(b2_x)
    return bloo_d, db_d


def ink_filter_defs(filter_id: str = "bs-ink", scale: float = 1.9, seed: int = 3) -> str:
    """Reproduces blood-lang.org's fractalNoise + displacement stamp-bleed SVG filter."""
    return (
        f'  <defs>\n'
        f'    <filter id="{filter_id}" x="-8%" y="-8%" width="116%" height="116%">\n'
        f'      <feTurbulence type="fractalNoise" baseFrequency="0.025 0.0325" '
        f'numOctaves="2" seed="{seed}" result="noise"/>\n'
        f'      <feDisplacementMap in="SourceGraphic" in2="noise" scale="{fmt(scale)}" '
        f'xChannelSelector="R" yChannelSelector="G"/>\n'
        f'    </filter>\n'
        f'  </defs>'
    )


def render_lockup_svg(
    palette: Palette,
    with_bg: bool = False,
    ink_bleed: bool = False,
    ink_scale: float = 1.9,
    seed: int = 3,
) -> str:
    """Render 1:1 equal-height horizontal lockup SVG (74px Symbol + 74px BLOODB)."""
    w, h = 418, 108
    drop_d = "".join(build_stepped_drop_paths(cx=44.0, cy_b=65.2, r_base=25.8, r_tip=3.4, gap=3.8))
    bloo_d, db_d = build_outlined_wordmark_paths(x0=95.0, cy=54.0, cap_half=32.0, hw=5.0)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}" role="img" aria-label="BlooDB">'
    ]
    if ink_bleed:
        lines.append(ink_filter_defs("bs-ink", scale=ink_scale, seed=seed))
    if with_bg:
        lines.append(f'  <rect width="{w}" height="{h}" fill="{palette.bg}"/>')

    filt = ' filter="url(#bs-ink)"' if ink_bleed else ""
    lines.append(f"  <g{filt}>")
    lines.append(f'    <path d="{drop_d}" fill="{palette.crimson}"/>')
    if palette.ink == palette.crimson:
        lines.append(f'    <path d="{bloo_d}{db_d}" fill="{palette.ink}"/>')
    else:
        lines.append(f'    <path d="{bloo_d}" fill="{palette.ink}"/>')
        lines.append(f'    <path d="{db_d}" fill="{palette.crimson}"/>')
    lines.append("  </g>")
    lines.append("</svg>\n")
    return "\n".join(lines)


def render_icon_svg(palette: Palette = DARK_PALETTE, with_tile: bool = True, size: int = 128) -> str:
    """Render 1:1 square standalone symbol SVG."""
    drop_d = "".join(build_stepped_drop_paths(cx=64.0, cy_b=79.2, r_base=35.0, r_tip=4.6, gap=5.2))
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" '
        f'width="{size}" height="{size}" role="img" aria-label="BlooDB Icon">'
    ]
    if with_tile:
        lines.append(f'  <rect width="128" height="128" fill="{palette.bg}"/>')
    lines.append(f'  <path d="{drop_d}" fill="{palette.crimson}"/>')
    lines.append("</svg>\n")
    return "\n".join(lines)


def build_studio_snippets(crimson: str = "#dc1f3a") -> dict[str, str]:
    """Build ultra-compact zero-dependency inline SVG and Data-URI favicon for studio.blood."""
    drop_d = "".join(build_stepped_drop_paths(cx=64.0, cy_b=79.2, r_base=35.0, r_tip=4.6, gap=5.2))
    inline_brand_svg = (
        f"<svg viewBox='26 12 76 104' width='15' height='20' "
        f"fill='{crimson}' aria-hidden='true'><path d='{drop_d}'/></svg>"
    )
    favicon_raw = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
        f'<rect width="128" height="128" fill="#090909"/>'
        f'<path d="{drop_d}" fill="{crimson}"/></svg>'
    )
    favicon_uri = "data:image/svg+xml," + urllib.parse.quote(favicon_raw, safe=",:/")
    favicon_tag = f"<link rel='icon' type='image/svg+xml' href='{favicon_uri}'>"
    return {"inline_brand_svg": inline_brand_svg, "favicon_tag": favicon_tag}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate BlooDB VI vector suite.")
    parser.add_argument("--out-dir", type=Path, default=Path("assets/svg"))
    parser.add_argument("--ink-scale", type=float, default=1.9)
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--print-studio", action="store_true")
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        "logo-dark.svg": render_lockup_svg(DARK_PALETTE, with_bg=False, ink_bleed=False),
        "logo-light.svg": render_lockup_svg(LIGHT_PALETTE, with_bg=False, ink_bleed=False),
        "logo-dark-bg.svg": render_lockup_svg(DARK_PALETTE, with_bg=True, ink_bleed=False),
        "logo-light-bg.svg": render_lockup_svg(LIGHT_PALETTE, with_bg=True, ink_bleed=False),
        "logo-dark-ink.svg": render_lockup_svg(
            DARK_PALETTE, with_bg=True, ink_bleed=True, ink_scale=args.ink_scale, seed=args.seed
        ),
        "logo-light-ink.svg": render_lockup_svg(
            LIGHT_PALETTE, with_bg=True, ink_bleed=True, ink_scale=args.ink_scale, seed=args.seed
        ),
        "logo-mono-white.svg": render_lockup_svg(MONO_WHITE, with_bg=False, ink_bleed=False),
        "logo-mono-black.svg": render_lockup_svg(MONO_BLACK, with_bg=False, ink_bleed=False),
        "icon.svg": render_icon_svg(DARK_PALETTE, with_tile=False, size=128),
        "icon-dark.svg": render_icon_svg(DARK_PALETTE, with_tile=True, size=128),
        "icon-light.svg": render_icon_svg(LIGHT_PALETTE, with_tile=True, size=128),
        "favicon.svg": render_icon_svg(DARK_PALETTE, with_tile=True, size=32),
    }

    for filename, content in outputs.items():
        dest = args.out_dir / filename
        dest.write_text(content, encoding="utf-8")
        print(f"wrote {dest} ({len(content)} bytes)")

    if args.print_studio:
        s = build_studio_snippets(DARK_PALETTE.crimson)
        print("\n--- studio.blood <head> favicon ---\n" + s["favicon_tag"])
        print("\n--- studio.blood .brand inline SVG ---\n" + s["inline_brand_svg"])


if __name__ == "__main__":
    main()
