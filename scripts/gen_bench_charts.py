#!/usr/bin/env python3
"""
BlooDB Minimalist Benchmark SVG Generator (blood-lang.org style)

Generates 3 dark/light adaptive SVG benchmark bands (6 files total) in
`assets/svg/` modeled after https://blood-lang.org/ and BlooDB VI tokens:
  - assets/svg/bench-footprint-{dark,light}.svg
  - assets/svg/bench-search-{dark,light}.svg
  - assets/svg/bench-limits-{dark,light}.svg

Zero external dependencies. No logos, card borders, gridlines, or footers.

Usage:
  python3 scripts/gen_bench_charts.py
  python3 scripts/gen_bench_charts.py --out-dir assets/svg
"""

from __future__ import annotations

import argparse
import html
from dataclasses import dataclass
from pathlib import Path


MONO_FONT = "'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    hairline: str
    ink: str
    muted: str
    dim: str
    crimson: str
    grad: tuple[str, str, str]
    stripe_color: str
    stripe_opacity: str
    void_hatch: str
    loss_bg: str
    loss_hatch: str
    rival_bar: str
    stamp_win_ink: str
    stamp_loss_bg: str
    stamp_loss_ink: str


DARK_THEME = Theme(
    name="dark",
    bg="#090909",
    hairline="#1b1c20",
    ink="#e6e4e0",
    muted="#8e8a84",
    dim="#6e6a64",
    crimson="#dc1f3a",
    grad=("#b8162e", "#dc1f3a", "#e8324c"),
    stripe_color="#090909",
    stripe_opacity="0.22",
    void_hatch="#222328",
    loss_bg="#151518",
    loss_hatch="#45454b",
    rival_bar="#6e6b66",
    stamp_win_ink="#090909",
    stamp_loss_bg="#26262c",
    stamp_loss_ink="#e6e4e0",
)

LIGHT_THEME = Theme(
    name="light",
    bg="#faf9f7",
    hairline="#e4e0d8",
    ink="#090909",
    muted="#6e6a64",
    dim="#8c867e",
    crimson="#c81932",
    grad=("#a81228", "#c81932", "#dc1f3a"),
    stripe_color="#090909",
    stripe_opacity="0.22",
    void_hatch="#dedad1",
    loss_bg="#ece8e0",
    loss_hatch="#b8b2a6",
    rival_bar="#8c867c",
    stamp_win_ink="#faf9f7",
    stamp_loss_bg="#e0dcd2",
    stamp_loss_ink="#090909",
)


@dataclass(frozen=True)
class Row:
    metric: str
    peer: str
    bloodb_val: float
    rival_val: float
    delta: str
    bloodb_str: str
    rival_str: str


@dataclass(frozen=True)
class Band:
    stem: str
    title: str
    stamp: str
    caption: tuple[str, str, str]
    col1_header: str
    is_loss: bool
    rows: tuple[Row, ...]


BANDS: tuple[Band, ...] = (
    Band(
        stem="bench-footprint",
        title="FOOTPRINT",
        stamp="5.7×",
        caption=("smaller binary", "than PocketBase, with", "9.9 ms cold recovery."),
        col1_header="resource",
        is_loss=False,
        rows=(
            Row("2.5k restart", "PocketBase", 9.93, 57.0, "5.7× faster", "9.9 ms", "57.0 ms"),
            Row("binary", "PocketBase", 5.64, 32.0, "5.7× smaller", "5.64 MB", "32.0 MB"),
            Row("idle RAM", "FerretDB", 6.29, 27.1, "4.3× less", "6.29 MB", "27.1 MB"),
            Row("CGI read", "Py+SQLite", 6.20, 26.10, "4.2× faster", "6.2 ms", "26.1 ms"),
            Row("3 MB JSON", "Postgres", 408.0, 664.0, "1.6× smaller", "408 KB", "664 KB"),
        ),
    ),
    Band(
        stem="bench-search",
        title="SEARCH & READS",
        stamp="1.37×",
        caption=("faster JA BM25", "than Meilisearch, with", "#1 HTTP 8-proc reads."),
        col1_header="workload",
        is_loss=False,
        rows=(
            Row("Wire lookup", "FerretDB", 0.146, 5.87, "39× faster", "0.15 ms", "5.87 ms"),
            Row("JA BM25", "Meilisearch", 1.68, 2.30, "1.37× faster", "1.68 ms", "2.30 ms"),
            Row("64d vec build", "Surreal", 211.0, 274.0, "1.30× faster", "211 ms", "274 ms"),
            Row("8P 10k reads", "PB", 3.39, 4.14, "1.22× faster", "3.39 s", "4.14 s"),
            Row("EN BM25", "MongoDB", 1.59, 1.88, "1.18× faster", "1.59 ms", "1.88 ms"),
        ),
    ),
    Band(
        stem="bench-limits",
        title="HONEST LIMITS",
        stamp="4.6×",
        caption=("more RAM at 50k", "ingest, plus write-lock", "& checkpoint limits."),
        col1_header="bottleneck",
        is_loss=True,
        rows=(
            Row("5% write p95", "Surreal", 16.3, 5.8, "2.8× slower", "16.3 ms", "5.8 ms"),
            Row("50k RSS", "MongoDB", 1019.5, 220.6, "4.6× RAM", "1,020 MB", "221 MB"),
            Row("50% write p95", "PB", 61.4, 4.4, "14× slower", "61.4 ms", "4.4 ms"),
            Row("50k IXSCAN", "Postgres", 10.1, 0.27, "37× slower", "10.1 ms", "0.27 ms"),
            Row("50k checkpoint", "10k", 24.8, 0.59, "42× O(N²)", "24.8 s", "0.59 s"),
        ),
    ),
)


def fmt(val: float) -> str:
    s = f"{val:.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def render_band(band: Band, t: Theme) -> str:
    W, H = 880, 276
    bar_x = 446.0
    bar_w = 168.0
    bar_h = 15.0

    sw = len(band.stamp) * 7.8 + 14.0
    stamp_bg = t.stamp_loss_bg if band.is_loss else t.crimson
    stamp_ink = t.stamp_loss_ink if band.is_loss else t.stamp_win_ink

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
        f'width="{W}" height="{H}" role="img" aria-label="{esc(f"BlooDB v0.2.0 {band.title} benchmark")}">',
        "  <defs>",
        '    <filter id="bs-stamp-ink" x="-8%" y="-20%" width="116%" height="140%">',
        '      <feTurbulence type="fractalNoise" baseFrequency="0.035 0.05" numOctaves="2" seed="3" result="n"/>',
        '      <feDisplacementMap in="SourceGraphic" in2="n" scale="1.4" xChannelSelector="R" yChannelSelector="G"/>',
        "    </filter>",
        '    <linearGradient id="crimson-grad" x1="0%" y1="0%" x2="100%" y2="0%">',
        f'      <stop offset="0%" stop-color="{t.grad[0]}"/>',
        f'      <stop offset="78%" stop-color="{t.grad[1]}"/>',
        f'      <stop offset="100%" stop-color="{t.grad[2]}"/>',
        "    </linearGradient>",
        '    <pattern id="crimson-stripe" width="3.5" height="3.5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">',
        f'      <line x1="0" y1="0" x2="0" y2="3.5" stroke="{t.stripe_color}" stroke-width="1.1" stroke-opacity="{t.stripe_opacity}"/>',
        "    </pattern>",
        '    <pattern id="void-hatch" width="5.5" height="5.5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">',
        f'      <line x1="0" y1="0" x2="0" y2="5.5" stroke="{t.void_hatch}" stroke-width="1.15"/>',
        "    </pattern>",
        '    <pattern id="loss-hatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">',
        f'      <rect width="5" height="5" fill="{t.loss_bg}"/>',
        f'      <line x1="0" y1="0" x2="0" y2="5" stroke="{t.loss_hatch}" stroke-width="1.8"/>',
        "    </pattern>",
        "  </defs>",
        # Flat background + subtle top separator hairline
        f'  <rect width="{W}" height="{H}" fill="{t.bg}"/>',
        f'  <line x1="28" y1="0.5" x2="856" y2="0.5" stroke="{t.hairline}" stroke-width="1"/>',
        # Left rail
        f'  <text x="28" y="42" font-family="{MONO_FONT}" font-size="13.5" font-weight="700" '
        f'letter-spacing="1.5" fill="{t.ink}">{esc(band.title)}</text>',
        f'  <rect x="28" y="61" width="{fmt(sw)}" height="20" rx="1.5" fill="{stamp_bg}" filter="url(#bs-stamp-ink)"/>',
        f'  <text x="{fmt(28 + sw / 2)}" y="75.5" text-anchor="middle" font-family="{MONO_FONT}" '
        f'font-size="12" font-weight="700" fill="{stamp_ink}">{esc(band.stamp)}</text>',
        f'  <text x="{fmt(28 + sw + 8)}" y="76" font-family="{MONO_FONT}" font-size="12" '
        f'fill="{t.muted}">{esc(band.caption[0])}</text>',
        f'  <text x="28" y="98" font-family="{MONO_FONT}" font-size="12" '
        f'fill="{t.muted}">{esc(band.caption[1])}</text>',
        f'  <text x="28" y="120" font-family="{MONO_FONT}" font-size="12" '
        f'fill="{t.muted}">{esc(band.caption[2])}</text>',
        # Column headers
        f'  <text x="256" y="42" font-family="{MONO_FONT}" font-size="11.5" font-weight="500" '
        f'fill="{t.muted}">{esc(band.col1_header)}</text>',
        f'  <text x="{fmt(bar_x)}" y="42" font-family="{MONO_FONT}" font-size="11.5" font-weight="500" '
        f'fill="{t.muted if band.is_loss else t.crimson}">{"rival" if band.is_loss else "BlooDB"}</text>',
        f'  <text x="{fmt(bar_x + bar_w)}" y="42" text-anchor="end" font-family="{MONO_FONT}" font-size="11.5" '
        f'font-weight="500" fill="{t.muted}">{"BlooDB (100%)" if band.is_loss else "rival (100%)"}</text>',
        f'  <text x="788" y="42" text-anchor="end" font-family="{MONO_FONT}" font-size="11.5" '
        f'font-weight="500" fill="{t.muted}">BlooDB</text>',
        f'  <text x="856" y="42" text-anchor="end" font-family="{MONO_FONT}" font-size="11.5" '
        f'font-weight="500" fill="{t.muted}">rival</text>',
    ]

    for i, row in enumerate(band.rows):
        cy = 78.0 + i * 42.0
        ty = cy + 4.0
        by = cy - bar_h / 2.0

        # Col 1: metric, peer
        lines.append(
            f'  <text x="256" y="{fmt(ty)}" font-family="{MONO_FONT}" font-size="12">'
            f'<tspan fill="{t.ink}">{esc(row.metric)}</tspan>'
            f'<tspan fill="{t.muted}">, {esc(row.peer)}</tspan></text>'
        )

        # Col 2: proportional hatch bar
        if band.is_loss:
            rw = max(4.5, min(bar_w, (row.rival_val / row.bloodb_val) * bar_w))
            lines.append(
                f'  <rect x="{fmt(bar_x)}" y="{fmt(by)}" width="{fmt(rw)}" height="{fmt(bar_h)}" '
                f'fill="{t.rival_bar}"/>'
            )
            if bar_w - rw > 0.2:
                lines.append(
                    f'  <rect x="{fmt(bar_x + rw)}" y="{fmt(by)}" width="{fmt(bar_w - rw)}" height="{fmt(bar_h)}" '
                    f'fill="url(#loss-hatch)"/>'
                )
            lines.append(
                f'  <line x1="{fmt(bar_x + rw)}" y1="{fmt(by)}" x2="{fmt(bar_x + rw)}" y2="{fmt(by + bar_h)}" '
                f'stroke="{t.ink}" stroke-width="1.5"/>'
            )
        else:
            fw = max(5.0, min(bar_w, (row.bloodb_val / row.rival_val) * bar_w))
            lines.append(
                f'  <rect x="{fmt(bar_x)}" y="{fmt(by)}" width="{fmt(fw)}" height="{fmt(bar_h)}" '
                f'fill="url(#crimson-grad)"/>'
            )
            lines.append(
                f'  <rect x="{fmt(bar_x)}" y="{fmt(by)}" width="{fmt(fw)}" height="{fmt(bar_h)}" '
                f'fill="url(#crimson-stripe)"/>'
            )
            if bar_w - fw > 0.2:
                lines.append(
                    f'  <rect x="{fmt(bar_x + fw)}" y="{fmt(by)}" width="{fmt(bar_w - fw)}" height="{fmt(bar_h)}" '
                    f'fill="url(#void-hatch)"/>'
                )

        # Col 3: delta ratio
        lines.append(
            f'  <text x="716" y="{fmt(ty)}" text-anchor="end" font-family="{MONO_FONT}" '
            f'font-size="11.5" font-weight="{"500" if band.is_loss else "600"}" '
            f'fill="{t.muted if band.is_loss else t.crimson}">{esc(row.delta)}</text>'
        )
        # Col 4: BlooDB value
        lines.append(
            f'  <text x="788" y="{fmt(ty)}" text-anchor="end" font-family="{MONO_FONT}" '
            f'font-size="12" fill="{t.ink}">{esc(row.bloodb_str)}</text>'
        )
        # Col 5: rival value
        lines.append(
            f'  <text x="856" y="{fmt(ty)}" text-anchor="end" font-family="{MONO_FONT}" '
            f'font-size="12" fill="{t.muted}">{esc(row.rival_str)}</text>'
        )

    lines.append("</svg>\n")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate minimalist blood-lang.org-style BlooDB benchmark SVGs.")
    parser.add_argument("--out-dir", type=Path, default=Path("assets/svg"))
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for band in BANDS:
        for theme in (DARK_THEME, LIGHT_THEME):
            svg = render_band(band, theme)
            dest = args.out_dir / f"{band.stem}-{theme.name}.svg"
            dest.write_text(svg, encoding="utf-8")
            print(f"wrote {dest} ({len(svg)} bytes)")


if __name__ == "__main__":
    main()
