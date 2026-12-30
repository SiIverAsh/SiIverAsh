#!/usr/bin/env python3
"""Generate transparent hairline profile cards from metrics data."""

from __future__ import annotations

import argparse
import base64
import html
import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


SCRIPT_DIR: Final[Path] = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from card_theme import (  # noqa: E402
    CARD_WIDTH,
    CONTENT_LEFT,
    CONTENT_RIGHT,
    language_color,
    render_hairline_card,
    truncate_text,
    write_svg_atomic,
)
from font_embed import try_embed_fonts  # noqa: E402


logger = logging.getLogger(__name__)

ANILIST_GRAPHQL_URL: Final[str] = "https://graphql.anilist.co"
ANILIST_USER: Final[str] = "SiIverAsh"
ANILIST_LIMIT: Final[int] = 8
MAX_IMAGE_BYTES: Final[int] = 8 * 1024 * 1024
HTTP_TIMEOUT_SECONDS: Final[float] = 15.0
DEV_CARD_HEIGHT: Final[int] = 336
ANILIST_CARD_HEIGHT: Final[int] = 360

USER_AGENT: Final[str] = (
    "SiIverAsh-Profile-Cards/2.0 (+https://github.com/SiIverAsh/SiIverAsh)"
)
WEEKDAYS: Final[tuple[str, ...]] = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")

ANILIST_QUERY: Final[str] = """
query ($name: String, $perPage: Int) {
  User(name: $name) {
    favourites {
      characters(page: 1, perPage: $perPage) {
        nodes {
          name {
            native
            full
          }
          image {
            large
            medium
          }
        }
      }
    }
    statistics {
      anime {
        genres(limit: 1, sort: COUNT_DESC) {
          genre
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class JupyterStats:
    """Summary badge data for Python lines inside Jupyter notebooks."""

    label: str
    message: str


@dataclass(frozen=True)
class HabitsStats:
    """Parsed coding rhythm data from metrics.habits.svg."""

    push_events: int
    active_days: int
    day_streak: int
    weekend_share: str
    peak_hour_label: str
    peak_day_label: str
    hourly_commits: tuple[int, ...]
    weekday_commits: tuple[int, ...]


@dataclass(frozen=True)
class LanguageEntry:
    """One repository language row parsed from metrics.languages.svg."""

    name: str
    lines_text: str
    size_text: str
    percent: float
    color: str


@dataclass(frozen=True)
class CodebaseLanguages:
    """Aggregate repository language distribution."""

    total_languages: int
    total_size: str
    total_commits: str
    entries: tuple[LanguageEntry, ...]


@dataclass(frozen=True)
class WakaLangEntry:
    """One 30-day editor language entry from metrics.wakatime.svg."""

    name: str
    duration_text: str
    percent: float
    color: str


@dataclass(frozen=True)
class WakaStats:
    """Parsed 30-day WakaTime summary and language breakdown."""

    total_hours: str
    daily_avg: str
    primary_lang: str
    primary_ide: str
    best_day: str
    entries: tuple[WakaLangEntry, ...]


@dataclass(frozen=True)
class CharacterPortrait:
    """One favorite AniList character portrait."""

    name: str
    image_data_uri: str


@dataclass(frozen=True)
class AniListData:
    """Favorite genre and character gallery from AniList."""

    favorite_genre: str
    characters: tuple[CharacterPortrait, ...]


def _require_match(pattern: str, text: str, description: str) -> re.Match[str]:
    match = re.search(pattern, text, flags=re.DOTALL)
    if match is None:
        raise ValueError(f"Could not parse {description}")
    return match


def parse_jupyter_stats(path: Path) -> JupyterStats:
    """Read and narrow jupyter-python-lines.json into JupyterStats."""
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")
    label = raw.get("label")
    message = raw.get("message")
    if not isinstance(label, str) or not isinstance(message, str):
        raise ValueError(f"Missing label or message string in {path}")
    return JupyterStats(label=label, message=message)


def _parse_chart_values(group_markup: str, expected_count: int) -> tuple[int, ...]:
    """Extract numeric values from a metrics chart label group."""
    tokens = re.findall(r"<text\b[^>]*(?:/>|>([^<]*)</text>)", group_markup)
    values = [int(token.strip()) if token.strip().isdigit() else 0 for token in tokens]
    if len(values) != expected_count:
        raise ValueError(f"Expected {expected_count} chart values, got {len(values)}")
    return tuple(values)


def parse_habits_svg(path: Path) -> HabitsStats:
    """Parse coding rhythm statistics from metrics.habits.svg."""
    text = path.read_text(encoding="utf-8")

    push_events = int(
        _require_match(
            r">(\d+)</div>\s*<div[^>]*>push events</div>",
            text,
            "push events count",
        ).group(1)
    )
    active_days = int(
        _require_match(
            r">(\d+)</div>\s*<div[^>]*>active days</div>",
            text,
            "active days count",
        ).group(1)
    )
    day_streak = int(
        _require_match(
            r">(\d+)</div>\s*<div[^>]*>day streak</div>",
            text,
            "day streak count",
        ).group(1)
    )
    weekend_share = (
        _require_match(
            r">([^<]+)</div>\s*<div[^>]*>on weekends</div>",
            text,
            "weekend share",
        )
        .group(1)
        .strip()
    )

    peak_hour_match = re.search(
        r"Mostly pushes code around\s*([0-9]{1,2}:[0-9]{2})", text
    )
    peak_hour_label = peak_hour_match.group(1) if peak_hour_match else "—"
    peak_day_match = re.search(r"Mostly active on\s*([A-Za-z]+)", text)
    peak_day_label = peak_day_match.group(1)[:3] if peak_day_match else "—"

    label_groups = re.findall(
        r'<g fill="currentColor" text-anchor="middle"[^>]*>(.*?)</g>',
        text,
        flags=re.DOTALL,
    )
    if len(label_groups) < 2:
        raise ValueError("Expected hourly and weekday chart groups in habits SVG")
    hourly = _parse_chart_values(label_groups[0], 24)
    weekday = _parse_chart_values(label_groups[1], 7)

    return HabitsStats(
        push_events=push_events,
        active_days=active_days,
        day_streak=day_streak,
        weekend_share=weekend_share,
        peak_hour_label=peak_hour_label,
        peak_day_label=peak_day_label,
        hourly_commits=hourly,
        weekday_commits=weekday,
    )


def parse_languages_svg(path: Path) -> CodebaseLanguages:
    """Parse repository language statistics from metrics.languages.svg."""
    text = path.read_text(encoding="utf-8")
    total_languages = int(
        _require_match(r"(\d+)\s+Languages", text, "total languages").group(1)
    )
    summary_raw = _require_match(
        r"estimation from\s+([^<]+)", text, "languages summary"
    ).group(1)
    size_match = re.search(r"([0-9.]+\s*[a-zA-Z]+)\s+of code", summary_raw)
    commits_match = re.search(r"across\s+([0-9,]+)\s+commits", summary_raw)
    total_size = (
        size_match.group(1).upper().replace("MB", " MB") if size_match else "—"
    )
    total_commits = commits_match.group(1) if commits_match else "—"

    row_pattern = re.compile(
        r'<div class="field language details">.*?'
        r'<path fill="(#[0-9a-fA-F]+)"[^>]*/>.*?</svg>\s*([^<\n]+?)\s*</div>.*?'
        r"<small>\s*<div>([^<]+)</div>\s*<div>([^<]+)</div>\s*<div>([^<]+)</div>",
        flags=re.DOTALL,
    )
    entries: list[LanguageEntry] = []
    for color, name, lines_text, size_text, pct_text in row_pattern.findall(text):
        clean_name = html.unescape(name.strip())
        entries.append(
            LanguageEntry(
                name=clean_name,
                lines_text=lines_text.strip(),
                size_text=size_text.strip(),
                percent=float(pct_text.strip().rstrip("%")),
                color=language_color(clean_name, color),
            )
        )
    if not entries:
        raise ValueError(f"No language entries found in {path}")

    return CodebaseLanguages(
        total_languages=total_languages,
        total_size=total_size,
        total_commits=total_commits,
        entries=tuple(entries),
    )


def parse_wakatime_svg(path: Path) -> WakaStats:
    """Parse 30-day WakaTime statistics from metrics.wakatime.svg."""
    text = path.read_text(encoding="utf-8")
    total_hours = _require_match(
        r"(~?\d+)\s+coding hours recorded", text, "WakaTime total hours"
    ).group(1)
    daily_avg = _require_match(
        r"(~?\d+)\s+hours?\s+of coding per day", text, "WakaTime daily average"
    ).group(1)
    mostly_matches = re.findall(r"Mostly coding in\s*([^<\n]+)", text)
    primary_lang = mostly_matches[0].strip() if mostly_matches else "—"
    primary_ide = mostly_matches[1].strip() if len(mostly_matches) > 1 else "—"
    best_day_match = re.search(r"Best day:\s*([^<\n]+)", text)
    best_day = (
        html.unescape(best_day_match.group(1).strip()) if best_day_match else "—"
    )
    best_day = (
        best_day.replace(" — ", " (")
        .replace(" hrs ", "h ")
        .replace(" mins", "m")
        .replace(" min", "m")
    )
    if "(" in best_day and not best_day.endswith(")"):
        best_day = f"{best_day})"

    entry_pattern = re.compile(
        r"background-color:(#[0-9a-fA-F]+)[^>]*></span>\s*"
        r"<span[^>]*>([^<]+?)\s*-\s*([^<(]+?)\s*\(([0-9.]+)%\)</span>",
        flags=re.DOTALL,
    )
    entries: list[WakaLangEntry] = []
    for color, name, duration, pct in entry_pattern.findall(text):
        clean_name = html.unescape(name.strip())
        entries.append(
            WakaLangEntry(
                name=clean_name,
                duration_text=duration.strip(),
                percent=float(pct),
                color=language_color(clean_name, color),
            )
        )
    if not entries:
        raise ValueError(f"No WakaTime language entries found in {path}")

    return WakaStats(
        total_hours=total_hours,
        daily_avg=daily_avg,
        primary_lang=primary_lang,
        primary_ide=primary_ide,
        best_day=best_day,
        entries=tuple(entries),
    )


def parse_existing_anilist_svg(path: Path) -> AniListData:
    """Parse AniList genre and portraits from metrics.anilist.svg."""
    text = path.read_text(encoding="utf-8")
    genre_match = re.search(r"Favorites genres:\s*([^<\n]+)", text)
    favorite_genre = (
        html.unescape(genre_match.group(1).strip()) if genre_match else "—"
    )
    uris = re.findall(r'src="(data:image/[^;]+;base64,[^"]+)"', text)
    characters = tuple(
        CharacterPortrait(name="", image_data_uri=uri) for uri in uris[:ANILIST_LIMIT]
    )
    if not characters:
        raise ValueError(f"No portrait images found in {path}")
    return AniListData(favorite_genre=favorite_genre, characters=characters)


def _download_data_uri(url: str) -> str:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        content_type = (
            response.headers.get("Content-Type", "").split(";", 1)[0].strip()
        )
        if not content_type.startswith("image/"):
            raise ValueError(f"Unexpected content type {content_type!r}")
        raw = response.read(MAX_IMAGE_BYTES + 1)
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(f"Invalid image byte length: {len(raw)}")
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{content_type};base64,{encoded}"


def fetch_anilist_data(username: str = ANILIST_USER) -> AniListData:
    """Fetch favorite characters and top genre from AniList GraphQL."""
    body = json.dumps(
        {
            "query": ANILIST_QUERY,
            "variables": {"name": username, "perPage": ANILIST_LIMIT},
        }
    ).encode("utf-8")
    request = Request(
        ANILIST_GRAPHQL_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload: object = json.loads(response.read().decode("utf-8"))

    if not isinstance(payload, dict):
        raise ValueError("AniList response is not a JSON object")
    data = payload.get("data")
    user = data.get("User") if isinstance(data, dict) else None
    if not isinstance(user, dict):
        raise ValueError(f"AniList user {username!r} missing from payload")

    favorite_genre = "—"
    stats = user.get("statistics")
    anime_stats = stats.get("anime") if isinstance(stats, dict) else None
    genres = anime_stats.get("genres") if isinstance(anime_stats, dict) else None
    if isinstance(genres, list) and genres and isinstance(genres[0], dict):
        top_genre = genres[0].get("genre")
        if isinstance(top_genre, str) and top_genre.strip():
            favorite_genre = top_genre.strip()

    favourites = user.get("favourites")
    char_conn = favourites.get("characters") if isinstance(favourites, dict) else None
    nodes = char_conn.get("nodes") if isinstance(char_conn, dict) else None
    if not isinstance(nodes, list):
        raise ValueError("AniList favorite characters missing")

    portraits: list[CharacterPortrait] = []
    for node in nodes[:ANILIST_LIMIT]:
        if not isinstance(node, dict):
            continue
        name_obj = node.get("name")
        image_obj = node.get("image")
        raw_name = ""
        if isinstance(name_obj, dict):
            native = name_obj.get("native")
            full = name_obj.get("full")
            if isinstance(native, str) and native.strip():
                raw_name = native.strip()
            elif isinstance(full, str) and full.strip():
                raw_name = full.strip()
        image_url = ""
        if isinstance(image_obj, dict):
            large = image_obj.get("large")
            medium = image_obj.get("medium")
            if isinstance(large, str) and large.startswith("https://"):
                image_url = large
            elif isinstance(medium, str) and medium.startswith("https://"):
                image_url = medium
        if not image_url:
            continue
        portraits.append(
            CharacterPortrait(
                name=raw_name,
                image_data_uri=_download_data_uri(image_url),
            )
        )

    if not portraits:
        raise ValueError("No AniList portraits could be downloaded")
    return AniListData(favorite_genre=favorite_genre, characters=tuple(portraits))


def _render_kv_grid(rows: tuple[tuple[str, str, str, str], ...]) -> str:
    """Render two-column inline key-value pairs without boxes."""
    parts: list[str] = []
    for index, (k1, v1, k2, v2) in enumerate(rows):
        y = 66 + index * 24
        parts.append(
            f'<text class="fg-muted kv-label" x="{CONTENT_LEFT}" y="{y}">'
            f"{html.escape(k1)}</text>"
            f'<text class="fg-primary kv-value nums" x="224" y="{y}" '
            f'text-anchor="end">{html.escape(v1)}</text>'
            f'<text class="fg-muted kv-label" x="254" y="{y}">'
            f"{html.escape(k2)}</text>"
            f'<text class="fg-primary kv-value nums" x="{CONTENT_RIGHT}" y="{y}" '
            f'text-anchor="end">{html.escape(v2)}</text>'
        )
    return "".join(parts)


def render_languages_card(
    jupyter: JupyterStats,
    codebase: CodebaseLanguages,
    waka: WakaStats,
) -> str:
    """Render the transparent 480x336 Languages & WakaTime card."""
    icon_svg = (
        '<polyline points="5.2 4 1.5 8 5.2 12"/>'
        '<polyline points="10.8 4 14.5 8 10.8 12"/>'
    )
    compact_jupyter = jupyter.message.replace("notebooks", "nb").replace("notebook", "nb")
    kv_svg = _render_kv_grid(
        (
            ("Coding Time", f"{waka.total_hours} hrs", "Daily Average", f"{waka.daily_avg} hrs"),
            ("Codebase", f"{codebase.total_size} · {codebase.total_languages} langs", "Notebooks", compact_jupyter),
        )
    )

    loc_lookup: dict[str, str] = {
        entry.name.lower(): entry.lines_text
        for entry in codebase.entries
        if entry.name.lower() != "other"
    }
    display_entries = [
        entry for entry in waka.entries if entry.name.lower() != "other"
    ][:7]
    if not display_entries:
        display_entries = list(waka.entries[:7])

    total_pct = sum(entry.percent for entry in display_entries) or 100.0
    stacked_parts: list[str] = []
    seg_x = float(CONTENT_LEFT)
    bar_width = float(CONTENT_RIGHT - CONTENT_LEFT)
    for entry in display_entries:
        seg_w = (entry.percent / total_pct) * bar_width
        stacked_parts.append(
            f'<rect x="{seg_x:.2f}" y="122" width="{seg_w + 0.5:.2f}" '
            f'height="6" fill="{entry.color}"/>'
        )
        seg_x += seg_w

    row_parts: list[str] = []
    for index, entry in enumerate(display_entries):
        ry = 151 + index * 23
        loc_tag = loc_lookup.get(entry.name.lower(), "")
        loc_markup = (
            f'<text class="fg-muted nums" x="235" y="{ry}" '
            f'font-size="11.5" text-anchor="end">{html.escape(loc_tag)}</text>'
            if loc_tag
            else ""
        )
        row_parts.append(
            f'<circle cx="27" cy="{ry - 4}" r="3.8" fill="{entry.color}"/>'
            f'<text class="fg-primary" x="39" y="{ry}" font-size="12.5" '
            f'font-weight="500">{html.escape(truncate_text(entry.name, 16))}</text>'
            f"{loc_markup}"
            f'<text class="fg-secondary nums" x="{CONTENT_RIGHT}" y="{ry}" '
            f'font-size="12" text-anchor="end">'
            f"{html.escape(entry.duration_text)} · {entry.percent:.1f}%</text>"
        )

    defs = (
        '    <clipPath id="lang-bar-clip">'
        f'<rect x="{CONTENT_LEFT}" y="122" width="{CONTENT_RIGHT - CONTENT_LEFT}" '
        'height="6" rx="3"/></clipPath>'
    )
    body = (
        f"  {kv_svg}\n"
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="108" '
        f'x2="{CONTENT_RIGHT}" y2="108"/>\n'
        '  <g clip-path="url(#lang-bar-clip)">'
        f'{"".join(stacked_parts)}</g>\n'
        f'  {"".join(row_parts)}\n'
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="306" '
        f'x2="{CONTENT_RIGHT}" y2="306"/>\n'
        f'  <text class="fg-muted caption nums" x="{CONTENT_LEFT}" y="324">'
        f"{html.escape(waka.primary_ide)} · "
        f"{html.escape(codebase.total_commits)} commits</text>\n"
        f'  <text class="fg-muted caption nums" x="{CONTENT_RIGHT}" y="324" '
        f'text-anchor="end">Best day: {html.escape(truncate_text(waka.best_day, 24))}'
        "</text>"
    )

    return render_hairline_card(
        width=CARD_WIDTH,
        height=DEV_CARD_HEIGHT,
        title_id="languages-title",
        title="Languages and WakaTime",
        desc="30-day coding time by language, codebase size, and notebook lines.",
        header_title="Languages & WakaTime",
        header_meta="last 30 days",
        icon_svg=icon_svg,
        defs=defs,
        body=body,
    )


def render_habits_card(habits: HabitsStats) -> str:
    """Render the transparent 480x336 Coding Habits card."""
    icon_svg = (
        '<circle cx="8" cy="8" r="6.2"/>'
        '<polyline points="8 4.4 8 8.2 10.6 9.6"/>'
    )
    kv_svg = _render_kv_grid(
        (
            ("Push Events", str(habits.push_events), "Active Days", str(habits.active_days)),
            (
                "Day Streak",
                f"{habits.day_streak} days",
                "Most Active",
                f"{habits.peak_day_label} · {habits.peak_hour_label}",
            ),
        )
    )

    max_hour = max(habits.hourly_commits) if max(habits.hourly_commits) > 0 else 1
    peak_idx = habits.hourly_commits.index(max(habits.hourly_commits))
    x_start = 26.0
    x_end = 464.0
    y_base = 208.0
    y_top = 144.0
    step_x = (x_end - x_start) / 23.0

    points: list[tuple[float, float]] = []
    for hour, count in enumerate(habits.hourly_commits):
        px = x_start + hour * step_x
        py = y_base - (count / max_hour) * (y_base - y_top)
        points.append((px, py))

    line_d = " ".join(
        f"{'M' if idx == 0 else 'L'}{px:.1f},{py:.1f}"
        for idx, (px, py) in enumerate(points)
    )
    area_d = (
        f"M{x_start:.1f},{y_base:.1f} "
        + " ".join(f"L{px:.1f},{py:.1f}" for px, py in points)
        + f" L{x_end:.1f},{y_base:.1f} Z"
    )
    peak_x, peak_y = points[peak_idx]

    tick_labels = "".join(
        f'<text class="fg-muted nums" x="{points[hour][0]:.1f}" y="224" '
        f'font-size="10" text-anchor="middle">{hour:02d}</text>'
        for hour in (0, 4, 8, 12, 16, 20, 23)
    )

    max_day = max(habits.weekday_commits) if max(habits.weekday_commits) > 0 else 1
    day_parts: list[str] = []
    bar_w = 48.0
    day_step = (CONTENT_RIGHT - CONTENT_LEFT - bar_w) / 6.0
    for idx, (day_name, count) in enumerate(zip(WEEKDAYS, habits.weekday_commits)):
        dx = CONTENT_LEFT + idx * day_step
        cx = dx + bar_w / 2
        is_peak = count == max_day
        fill_w = max(4.0, bar_w * (count / max_day))
        label_cls = "fg-primary" if is_peak else "fg-muted"
        weight = "600" if is_peak else "400"
        opacity = "0.9" if is_peak else "0.35"
        day_parts.append(
            f'<text class="{label_cls}" x="{cx:.1f}" y="283" font-size="11.5" '
            f'font-weight="{weight}" text-anchor="middle">{day_name}</text>'
            f'<rect class="track-bg" x="{dx:.1f}" y="292" width="{bar_w}" '
            'height="3.5" rx="1.75"/>'
            f'<rect class="accent-fill" x="{dx:.1f}" y="292" '
            f'width="{fill_w:.1f}" height="3.5" rx="1.75" opacity="{opacity}"/>'
            f'<text class="fg-muted nums" x="{cx:.1f}" y="313" font-size="11" '
            f'text-anchor="middle">{count}</text>'
        )

    body = (
        f"  {kv_svg}\n"
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="108" '
        f'x2="{CONTENT_RIGHT}" y2="108"/>\n'
        f'  <text class="fg-secondary section-label" x="{CONTENT_LEFT}" y="129">'
        "Hourly Commits</text>\n"
        f'  <text class="fg-muted caption nums" x="{CONTENT_RIGHT}" y="129" '
        f'text-anchor="end">peak {max_hour} at {peak_idx:02d}:00</text>\n'
        f'  <line class="subtle-line" x1="{x_start:.1f}" y1="{y_base:.1f}" '
        f'x2="{x_end:.1f}" y2="{y_base:.1f}"/>\n'
        f'  <path class="chart-area" d="{area_d}"/>\n'
        f'  <path class="accent-stroke" d="{line_d}"/>\n'
        f'  <circle class="accent-fill" cx="{peak_x:.1f}" cy="{peak_y:.1f}" r="2.8"/>\n'
        f"  {tick_labels}\n"
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="240" '
        f'x2="{CONTENT_RIGHT}" y2="240"/>\n'
        f'  <text class="fg-secondary section-label" x="{CONTENT_LEFT}" y="261">'
        "Weekly Distribution</text>\n"
        f'  <text class="fg-muted caption nums" x="{CONTENT_RIGHT}" y="261" '
        f'text-anchor="end">{html.escape(habits.weekend_share)} on weekends</text>\n'
        f'  {"".join(day_parts)}'
    )

    return render_hairline_card(
        width=CARD_WIDTH,
        height=DEV_CARD_HEIGHT,
        title_id="habits-title",
        title="Coding Habits",
        desc="Push events, active days, streak, hourly and weekly commit trends.",
        header_title="Coding Habits",
        header_meta="",
        icon_svg=icon_svg,
        body=body,
    )


def render_anilist_card(anilist: AniListData) -> str:
    """Render the transparent 480x360 AniList Favorites card."""
    icon_svg = (
        '<path d="M8 13.6S2 9.9 2 5.7A3.2 3.2 0 015.2 2.5'
        "c1.1 0 2.1.5 2.8 1.4.7-.9 1.7-1.4 2.8-1.4A3.2 3.2 0 0114 5.7"
        'C14 9.9 8 13.6 8 13.6z"/>'
    )

    has_names = any(char.name.strip() for char in anilist.characters)
    cover_w = 98
    cover_h = 112 if has_names else 128
    gap_x = 18
    row_step = 138 if has_names else 140
    start_y = 54 if has_names else 56

    clip_parts: list[str] = []
    portrait_parts: list[str] = []
    for index in range(ANILIST_LIMIT):
        col = index % 4
        row = index // 4
        x = CONTENT_LEFT + col * (cover_w + gap_x)
        y = start_y + row * row_step
        clip_id = f"anilist-char-{index}"
        clip_parts.append(
            f'    <clipPath id="{clip_id}">'
            f'<rect x="{x}" y="{y}" width="{cover_w}" height="{cover_h}" rx="4"/>'
            "</clipPath>"
        )
        if index < len(anilist.characters):
            char = anilist.characters[index]
            caption_markup = ""
            if has_names:
                label = html.escape(truncate_text(char.name, 13))
                caption_markup = (
                    f'<text class="fg-secondary" x="{x + cover_w / 2:.1f}" '
                    f'y="{y + cover_h + 14}" font-size="10.5" '
                    f'text-anchor="middle">{label}</text>'
                )
            portrait_parts.append(
                f'<image href="{html.escape(char.image_data_uri, quote=True)}" '
                f'x="{x}" y="{y}" width="{cover_w}" height="{cover_h}" '
                f'preserveAspectRatio="xMidYMid slice" clip-path="url(#{clip_id})"/>'
                f'<rect class="cover-border" x="{x}" y="{y}" '
                f'width="{cover_w}" height="{cover_h}" rx="4"/>'
                f"{caption_markup}"
            )

    body = (
        f'  {"".join(portrait_parts)}\n'
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="332" '
        f'x2="{CONTENT_RIGHT}" y2="332"/>\n'
        f'  <text class="fg-muted caption" x="{CONTENT_LEFT}" y="349">'
        f"Favorite genre: {html.escape(anilist.favorite_genre)}</text>\n"
        f'  <text class="fg-muted caption nums" x="{CONTENT_RIGHT}" y="349" '
        f'text-anchor="end">{len(anilist.characters)} favorite characters</text>'
    )

    return render_hairline_card(
        width=CARD_WIDTH,
        height=ANILIST_CARD_HEIGHT,
        title_id="anilist-title",
        title="AniList Favorites",
        desc="Gallery of favorite anime characters from AniList.",
        header_title="AniList Favorites",
        header_meta=f"@{ANILIST_USER}",
        icon_svg=icon_svg,
        defs="\n".join(clip_parts),
        body=body,
    )


def parse_args() -> argparse.Namespace:
    repo_root = SCRIPT_DIR.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=repo_root,
        help="Repository root directory containing source data and output SVGs.",
    )
    parser.add_argument(
        "--fetch-anilist",
        action="store_true",
        help="Fetch fresh portraits and names from AniList GraphQL API.",
    )
    parser.add_argument(
        "--no-embed-fonts",
        action="store_true",
        help="Skip subsetting and embedding WOFF2 fonts into generated SVGs.",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = parse_args()
    root: Path = args.root

    jupyter = parse_jupyter_stats(root / "jupyter-python-lines.json")
    habits = parse_habits_svg(root / "metrics.habits.svg")
    codebase = parse_languages_svg(root / "metrics.languages.svg")
    waka = parse_wakatime_svg(root / "metrics.wakatime.svg")

    if args.fetch_anilist:
        try:
            anilist = fetch_anilist_data(ANILIST_USER)
        except (HTTPError, URLError, OSError, ValueError) as exc:
            logger.warning("AniList fetch failed (%s); falling back to local SVG", exc)
            anilist = parse_existing_anilist_svg(root / "metrics.anilist.svg")
    else:
        anilist = parse_existing_anilist_svg(root / "metrics.anilist.svg")

    outputs: dict[str, str] = {
        "card.languages.svg": render_languages_card(jupyter, codebase, waka),
        "card.habits.svg": render_habits_card(habits),
        "card.anilist.svg": render_anilist_card(anilist),
    }
    for filename, svg_content in outputs.items():
        destination = root / filename
        final_svg = try_embed_fonts(svg_content, enabled=not args.no_embed_fonts)
        write_svg_atomic(destination, final_svg)
        logger.info("Generated %s (%s bytes)", destination.name, len(final_svg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
