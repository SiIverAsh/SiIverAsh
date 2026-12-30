"""Shared transparent hairline SVG theme and text layout helpers."""

from __future__ import annotations

import html
import os
import unicodedata
from pathlib import Path
from typing import Final


CARD_WIDTH: Final[int] = 480
HEADER_LINE_Y: Final[float] = 42.5
CONTENT_LEFT: Final[int] = 22
CONTENT_RIGHT: Final[int] = 468

FONT_SANS: Final[str] = (
    '"Quicksand", "ChillRoundF", "寒蝉全圆体", -apple-system, '
    'BlinkMacSystemFont, "Segoe UI", "Noto Sans CJK SC", '
    '"PingFang SC", "Microsoft YaHei", sans-serif'
)

LANGUAGE_COLORS: Final[dict[str, str]] = {
    "kotlin": "#A97BFF",
    "rust": "#dea584",
    "python": "#3572A5",
    "jupyter notebook": "#DA5B0B",
    "typescript": "#3178c6",
    "tsx": "#3178c6",
    "javascript": "#f1e05a",
    "jsx": "#f1e05a",
    "go": "#00ADD8",
    "html": "#e34c26",
    "css": "#663399",
    "markdown": "#58a6ff",
    "json": "#8b949e",
    "yaml": "#cb171e",
    "shell": "#89e051",
    "c": "#555555",
    "c++": "#f34b7d",
    "c#": "#178600",
    "java": "#b07219",
    "swift": "#F05138",
    "other": "#6e7681",
}

LIGHT_OVERRIDE_RULES: Final[str] = """
    .frame-line { stroke: #d0d7de; }
    .subtle-line { stroke: #eaeef2; }
    .fg-primary { fill: #1f2328; }
    .fg-secondary { fill: #424a53; }
    .fg-muted { fill: #656d76; }
    .line-icon { stroke: #656d76; }
    .track-bg { fill: #eaeef2; }
    .cover-border { stroke: #d0d7de; }
    .accent-stroke { stroke: #0969da; }
    .accent-fill { fill: #0969da; }
    .chart-area { fill: #0969da; opacity: 0.08; }"""


def _scope_css_rules(rules: str, prefix: str) -> str:
    """Prefix each CSS rule line for deterministic theme previews."""
    lines: list[str] = []
    for raw_line in rules.splitlines():
        line = raw_line.strip()
        if line:
            lines.append(f"    {prefix} {line}")
    return "\n".join(lines)


def render_theme_style(extra_css: str = "") -> str:
    """Return transparent hairline SVG CSS for dark and light modes."""
    scoped_light = _scope_css_rules(LIGHT_OVERRIDE_RULES, "svg.theme-light")
    extra_block = f"\n{extra_css.strip()}" if extra_css.strip() else ""
    return f"""  <style>
    text {{ font-family: {FONT_SANS}; font-weight: 500; }}
    .nums {{ font-variant-numeric: tabular-nums; }}
    .frame-line {{ stroke: #30363d; stroke-width: 1; }}
    .subtle-line {{ stroke: #21262d; stroke-width: 1; }}
    .fg-primary {{ fill: #e6edf3; }}
    .fg-secondary {{ fill: #c9d1d9; }}
    .fg-muted {{ fill: #8b949e; }}
    .line-icon {{
      fill: none;
      stroke: #8b949e;
      stroke-width: 1.5;
      stroke-linecap: round;
      stroke-linejoin: round;
    }}
    .track-bg {{ fill: #21262d; }}
    .cover-border {{ fill: none; stroke: #30363d; stroke-width: 1; }}
    .accent-stroke {{
      fill: none;
      stroke: #58a6ff;
      stroke-width: 1.6;
      stroke-linecap: round;
      stroke-linejoin: round;
    }}
    .accent-fill {{ fill: #58a6ff; }}
    .chart-area {{ fill: #58a6ff; opacity: 0.10; }}
    .card-title {{ font-size: 16px; font-weight: 700; }}
    .card-meta {{ font-size: 11.5px; }}
    .section-label {{ font-size: 12px; font-weight: 600; }}
    .kv-label {{ font-size: 12px; }}
    .kv-value {{ font-size: 13px; font-weight: 700; }}
    .caption {{ font-size: 11px; }}
    @media (prefers-color-scheme: light) {{{LIGHT_OVERRIDE_RULES}
    }}
{scoped_light}{extra_block}
  </style>"""


def display_width(text: str) -> int:
    """Estimate rendered column width with full-width CJK as two."""
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def truncate_text(text: str, max_units: int) -> str:
    """Truncate text to at most max_units display columns."""
    cleaned = " ".join(text.split())
    if display_width(cleaned) <= max_units:
        return cleaned
    if max_units <= 1:
        return "…"
    result: list[str] = []
    used = 0
    for char in cleaned:
        width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if used + width > max_units - 1:
            break
        result.append(char)
        used += width
    return "".join(result).rstrip() + "…"


def wrap_text(text: str, max_units: int, max_lines: int = 2) -> list[str]:
    """Wrap CJK or Latin text into up to max_lines fitted lines."""
    cleaned = " ".join(text.split())
    if not cleaned or max_lines <= 0:
        return []
    lines: list[str] = []
    current: list[str] = []
    used = 0
    for idx, char in enumerate(cleaned):
        width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if current and used + width > max_units:
            if len(lines) == max_lines - 1:
                remainder = "".join(current).rstrip() + cleaned[idx:]
                lines.append(truncate_text(remainder, max_units))
                return lines
            lines.append("".join(current).rstrip())
            current = [] if char == " " else [char]
            used = 0 if char == " " else width
        else:
            current.append(char)
            used += width
    if current:
        lines.append("".join(current).rstrip())
    return lines[:max_lines]


def language_color(name: str, fallback: str = "#6e7681") -> str:
    """Return canonical GitHub Linguist color for a language name."""
    key = name.strip().lower()
    if key in LANGUAGE_COLORS:
        return LANGUAGE_COLORS[key]
    normalized_fallback = fallback.strip()
    if not normalized_fallback or normalized_fallback.lower() == "#ededed":
        return "#6e7681"
    return normalized_fallback


def render_hairline_card(
    *,
    height: int,
    title_id: str,
    title: str,
    desc: str,
    header_title: str,
    header_meta: str,
    icon_svg: str,
    body: str,
    width: int = CARD_WIDTH,
    defs: str = "",
    extra_css: str = "",
) -> str:
    """Render a transparent open-frame SVG echoing bangumi.svg."""
    style_block = render_theme_style(extra_css)
    defs_block = f"  <defs>\n{defs}\n  </defs>\n" if defs.strip() else ""
    escaped_title_id = html.escape(title_id, quote=True)
    escaped_title = html.escape(title)
    escaped_desc = html.escape(desc)
    escaped_header = html.escape(header_title)
    meta_markup = (
        f'  <text class="fg-muted card-meta nums" x="{CONTENT_RIGHT}" y="28" '
        f'text-anchor="end">{html.escape(header_meta)}</text>\n'
        if header_meta
        else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}" fill="none" '
        f'role="img" aria-labelledby="{escaped_title_id}">\n'
        f'  <title id="{escaped_title_id}">{escaped_title}</title>\n'
        f"  <desc>{escaped_desc}</desc>\n"
        f"{defs_block}"
        f"{style_block}\n"
        f'  <line class="frame-line" x1="1" y1="2" x2="1" y2="{height - 2}"/>\n'
        f'  <line class="frame-line" x1="1" y1="{HEADER_LINE_Y}" '
        f'x2="472" y2="{HEADER_LINE_Y}"/>\n'
        f'  <g class="line-icon" transform="translate({CONTENT_LEFT} 15)">\n'
        f"    {icon_svg}\n"
        "  </g>\n"
        f'  <text class="fg-primary card-title" x="45" y="28">'
        f"{escaped_header}</text>\n"
        f"{meta_markup}"
        f"{body}\n"
        "</svg>\n"
    )


def write_svg_atomic(path: Path, content: str) -> None:
    """Write SVG text atomically via a temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    os.replace(temporary, path)
