#!/usr/bin/env python3
"""Generate a transparent hairline Bangumi statistics card."""

from __future__ import annotations

import argparse
import base64
import html
import json
import logging
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Final
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SCRIPT_DIR: Final[Path] = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from card_theme import (  # noqa: E402
    CARD_WIDTH,
    CONTENT_LEFT,
    CONTENT_RIGHT,
    render_hairline_card,
    wrap_text,
    write_svg_atomic,
)
from font_embed import try_embed_fonts  # noqa: E402


logger = logging.getLogger(__name__)

API_BASE: Final[str] = "https://api.bgm.tv"
DEFAULT_USER: Final[str] = "925751"
ANIME_TYPE: Final[int] = 2
PAGE_SIZE: Final[int] = 50
RECENT_TYPES: Final[frozenset[int]] = frozenset({2, 3, 4})
RECENT_LIMIT: Final[int] = 6
MAX_IMAGE_BYTES: Final[int] = 8 * 1024 * 1024
RETRY_STATUSES: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
RETRIES: Final[int] = 4
CARD_HEIGHT: Final[int] = 360
USER_AGENT: Final[str] = (
    "SiIverAsh-Bangumi-Profile-Card/3.0 "
    "(+https://github.com/SiIverAsh/SiIverAsh)"
)


class BangumiError(RuntimeError):
    """Raised when required Bangumi data cannot be fetched or parsed."""


@dataclass(frozen=True)
class BangumiStats:
    """Aggregated anime collection statistics for a Bangumi user."""

    watching: int
    completed: int
    plan: int
    on_hold: int
    dropped: int
    rated: int
    average_score: float


@dataclass(frozen=True)
class BangumiAnimeItem:
    """One recently updated anime entry with optional base64 cover."""

    title: str
    cover_data_uri: str | None


def _build_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    token = os.getenv("BANGUMI_ACCESS_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def get_json(
    path: str,
    *,
    timeout: float,
    params: dict[str, str | int] | None = None,
) -> dict[str, object]:
    """Fetch and validate a JSON object from the Bangumi API."""
    query = f"?{urlencode(params)}" if params else ""
    url = f"{API_BASE}{path}{query}"
    request = Request(url, headers=_build_headers())

    for attempt in range(1, RETRIES + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                payload: object = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise BangumiError(f"Unexpected non-object payload for {path}")
            return payload
        except HTTPError as exc:
            if exc.code in RETRY_STATUSES and attempt < RETRIES:
                delay = min(2 ** (attempt - 1), 8)
                logger.warning(
                    "Bangumi %s returned %s; retrying in %ss", path, exc.code, delay
                )
                time.sleep(delay)
                continue
            raise BangumiError(f"Bangumi API HTTP {exc.code} for {path}") from exc
        except (URLError, OSError, ValueError) as exc:
            if attempt < RETRIES:
                delay = min(2 ** (attempt - 1), 8)
                logger.warning(
                    "Bangumi %s failed (%s); retrying in %ss", path, exc, delay
                )
                time.sleep(delay)
                continue
            raise BangumiError(f"Bangumi API request failed for {path}: {exc}") from exc

    raise AssertionError("retry loop ended unexpectedly")


def get_user_nickname(user: str, *, timeout: float = 15.0) -> str:
    """Fetch a public Bangumi user's display nickname."""
    profile = get_json(f"/v0/users/{user}", timeout=timeout)
    for key in ("nickname", "username"):
        value = profile.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return user


def get_collections(user: str, *, timeout: float = 15.0) -> list[dict[str, object]]:
    """Fetch every public anime collection entry for a Bangumi user."""
    collections: list[dict[str, object]] = []
    offset = 0

    while True:
        payload = get_json(
            f"/v0/users/{user}/collections",
            timeout=timeout,
            params={
                "subject_type": ANIME_TYPE,
                "limit": PAGE_SIZE,
                "offset": offset,
            },
        )
        page = payload.get("data")
        if not isinstance(page, list):
            raise BangumiError("Bangumi collections response has no valid data list")

        for item in page:
            if isinstance(item, dict) and item.get("subject_type") == ANIME_TYPE:
                collections.append(item)

        raw_total = payload.get("total")
        total = raw_total if isinstance(raw_total, int) else len(collections)
        received = len(page)
        offset += received
        if received == 0 or received < PAGE_SIZE or offset >= total:
            break

    return collections


def calculate_stats(collections: list[dict[str, object]]) -> BangumiStats:
    """Calculate collection counts and average user rating."""
    type_counts: Counter[int] = Counter()
    ratings: list[float] = []
    for item in collections:
        raw_type = item.get("type")
        if isinstance(raw_type, int) and not isinstance(raw_type, bool):
            type_counts[raw_type] += 1
        raw_rate = item.get("rate")
        if (
            isinstance(raw_rate, (int, float))
            and not isinstance(raw_rate, bool)
            and raw_rate > 0
        ):
            ratings.append(float(raw_rate))

    avg_score = sum(ratings) / len(ratings) if ratings else 0.0
    return BangumiStats(
        watching=type_counts[3],
        completed=type_counts[2],
        plan=type_counts[1],
        on_hold=type_counts[4],
        dropped=type_counts[5],
        rated=len(ratings),
        average_score=avg_score,
    )


def _parse_updated_at(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _cover_url(item: dict[str, object]) -> str:
    subject = item.get("subject")
    if not isinstance(subject, dict):
        return ""
    images = subject.get("images")
    if not isinstance(images, dict):
        return ""
    for size in ("small", "grid", "medium", "common", "large"):
        value = images.get(size)
        if isinstance(value, str) and value.startswith(("https://", "http://")):
            return value
    return ""


def _item_title(item: dict[str, object]) -> str:
    subject = item.get("subject")
    if not isinstance(subject, dict):
        return "Untitled"
    for key in ("name_cn", "name"):
        value = subject.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Untitled"


def _download_image_data_uri(url: str, *, timeout: float = 15.0) -> str | None:
    if not url:
        return None
    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            content_type = (
                response.headers.get("Content-Type", "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if not content_type.startswith("image/"):
                raise ValueError(f"unexpected content type {content_type!r}")
            raw = response.read(MAX_IMAGE_BYTES + 1)
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            raise ValueError(f"invalid image size: {len(raw)}")
        encoded = base64.b64encode(raw).decode("ascii")
        return f"data:{content_type};base64,{encoded}"
    except (HTTPError, URLError, OSError, ValueError) as exc:
        logger.warning("Unable to download cover %s: %s", url, exc)
        return None


def get_recent_items(
    collections: list[dict[str, object]],
    *,
    limit: int = RECENT_LIMIT,
    timeout: float = 15.0,
) -> list[BangumiAnimeItem]:
    """Return recently updated anime with embedded cover data URIs."""
    candidates = [item for item in collections if item.get("type") in RECENT_TYPES]
    ranked = sorted(
        candidates,
        key=lambda item: _parse_updated_at(item.get("updated_at")),
        reverse=True,
    )[:limit]
    return [
        BangumiAnimeItem(
            title=_item_title(item),
            cover_data_uri=_download_image_data_uri(
                _cover_url(item), timeout=timeout
            ),
        )
        for item in ranked
    ]


def parse_existing_svg(path: Path) -> tuple[BangumiStats, list[BangumiAnimeItem], str]:
    """Parse stats, recent anime, and date from existing bangumi.svg."""
    text = path.read_text(encoding="utf-8")

    meta_match = re.search(
        r'data-bgm-stats="(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),([0-9.]+)"',
        text,
    )
    updated_match = re.search(r"Updated\s+(\d{4}-\d{2}-\d{2})", text)
    updated_date = (
        updated_match.group(1)
        if updated_match
        else datetime.now(timezone.utc).date().isoformat()
    )

    if meta_match:
        watching, completed, plan, on_hold, dropped, rated = (
            int(meta_match.group(idx)) for idx in range(1, 7)
        )
        stats = BangumiStats(
            watching=watching,
            completed=completed,
            plan=plan,
            on_hold=on_hold,
            dropped=dropped,
            rated=rated,
            average_score=float(meta_match.group(7)),
        )
        items: list[BangumiAnimeItem] = []
        block_pattern = re.compile(
            r'data-bgm-title="([^"]*)"[^>]*>(.*?)</g>',
            flags=re.DOTALL,
        )
        for raw_title, block in block_pattern.findall(text):
            img_match = re.search(r'href="(data:image/[^;]+;base64,[^"]+)"', block)
            items.append(
                BangumiAnimeItem(
                    title=html.unescape(raw_title),
                    cover_data_uri=img_match.group(1) if img_match else None,
                )
            )
        if items:
            return stats, items[:RECENT_LIMIT], updated_date

    def _legacy_stat(label: str) -> str:
        match = re.search(
            rf">{re.escape(label)}</text>\s*<text[^>]*>([^<]+)</text>",
            text,
        )
        if match is None:
            raise BangumiError(f"Missing Bangumi stat {label!r} in {path}")
        return match.group(1).strip()

    stats = BangumiStats(
        watching=int(_legacy_stat("Watching")),
        completed=int(_legacy_stat("Completed")),
        plan=int(_legacy_stat("Plan to Watch")),
        on_hold=int(_legacy_stat("On Hold")),
        dropped=0,
        rated=int(_legacy_stat("Rated")),
        average_score=float(_legacy_stat("Average Score")),
    )
    covers = re.findall(r'href="(data:image/[^;]+;base64,[^"]+)"', text)
    titles = re.findall(r'<text class="anime-title"[^>]*>([^<]+)</text>', text)
    items = [
        BangumiAnimeItem(
            title=html.unescape(title.strip()),
            cover_data_uri=covers[idx] if idx < len(covers) else None,
        )
        for idx, title in enumerate(titles[:RECENT_LIMIT])
    ]
    if not items:
        raise BangumiError(f"No recent anime entries found in {path}")
    return stats, items, updated_date


def render_svg(
    stats: BangumiStats,
    recent: list[BangumiAnimeItem],
    *,
    updated_date: str,
    user: str = DEFAULT_USER,
) -> str:
    """Render the transparent 480x360 hairline Bangumi Stats card."""
    icon_svg = (
        '<path d="M8 1.6l1.9 3.9 4.3.6-3.1 3 .7 4.3L8 11.4l-3.8 2 .7-4.3'
        '-3.1-3 4.3-.6z"/>'
    )

    stat_items = (
        ("Watching", str(stats.watching)),
        ("Completed", str(stats.completed)),
        ("Plan", str(stats.plan)),
        ("On Hold", str(stats.on_hold)),
        ("Avg Score", f"{stats.average_score:.2f}"),
        ("Rated", str(stats.rated)),
    )
    stat_icons = (
        '<polygon points="3,2 12,7 3,12"/>',
        '<path d="M2 7.5l3.5 3.5L13 3"/>',
        '<path d="M3 1.5h9v11.5L7.5 10.2 3 13z"/>',
        '<path d="M4 2v10M11 2v10"/>',
        '<path d="M7.5 1.4l1.8 3.6 4 .6-2.9 2.8.7 4-3.6-1.9-3.6 1.9.7-4-2.9-2.8 4-.6z"/>',
        '<path d="M2 3h7l3.5 3.5-6.2 6.2L2 8.4z"/><circle cx="5.2" cy="6" r="0.8"/>',
    )

    col_xs = (22, 178, 334)
    col_widths = (130, 130, 134)
    stat_parts: list[str] = []
    for index, (label, value) in enumerate(stat_items):
        col = index % 3
        row = index // 3
        x = col_xs[col]
        y = 68 + row * 28
        right_x = x + col_widths[col]
        stat_parts.append(
            f'<g transform="translate({x} {y - 11})">'
            f'<g class="line-icon">{stat_icons[index]}</g>'
            f'<text class="fg-muted kv-label" x="19" y="11">'
            f"{html.escape(label)}</text>"
            f'<text class="fg-primary kv-value nums" x="{right_x - x}" y="11" '
            f'text-anchor="end">{html.escape(value)}</text>'
            "</g>"
        )

    cover_w = 66
    cover_h = 106
    gap = 10
    cover_y = 156
    clip_parts: list[str] = []
    poster_parts: list[str] = []
    for idx in range(RECENT_LIMIT):
        x = CONTENT_LEFT + idx * (cover_w + gap)
        center_x = x + cover_w / 2
        clip_id = f"bgm-poster-{idx}"
        clip_parts.append(
            f'    <clipPath id="{clip_id}">'
            f'<rect x="{x}" y="{cover_y}" width="{cover_w}" '
            f'height="{cover_h}" rx="4"/></clipPath>'
        )
        if idx < len(recent):
            item = recent[idx]
            if item.cover_data_uri:
                cover_markup = (
                    f'<image href="{html.escape(item.cover_data_uri, quote=True)}" '
                    f'x="{x}" y="{cover_y}" width="{cover_w}" '
                    f'height="{cover_h}" preserveAspectRatio="xMidYMid slice" '
                    f'clip-path="url(#{clip_id})"/>'
                )
            else:
                cover_markup = (
                    f'<rect class="track-bg" x="{x}" y="{cover_y}" '
                    f'width="{cover_w}" height="{cover_h}" rx="4"/>'
                    f'<text class="fg-muted" x="{center_x:.1f}" '
                    f'y="{cover_y + 52}" font-size="18" text-anchor="middle">✿</text>'
                )
            lines = wrap_text(item.title, max_units=10, max_lines=2)
            title_markup = "".join(
                f'<text class="fg-secondary" x="{center_x:.1f}" '
                f'y="{cover_y + cover_h + 18 + i * 16}" font-size="10.5" '
                f'text-anchor="middle">{html.escape(line)}</text>'
                for i, line in enumerate(lines)
            )
            poster_parts.append(
                f'<g data-bgm-title="{html.escape(item.title, quote=True)}">'
                f"{cover_markup}"
                f'<rect class="cover-border" x="{x}" y="{cover_y}" '
                f'width="{cover_w}" height="{cover_h}" rx="4"/>'
                f"{title_markup}</g>"
            )
        else:
            poster_parts.append(
                f'<rect class="track-bg" x="{x}" y="{cover_y}" '
                f'width="{cover_w}" height="{cover_h}" rx="4" opacity="0.6"/>'
                f'<text class="fg-muted caption" x="{center_x:.1f}" '
                f'y="{cover_y + cover_h + 18}" text-anchor="middle">—</text>'
            )

    total_entries = (
        stats.watching + stats.completed + stats.plan + stats.on_hold + stats.dropped
    )
    meta_attr = (
        f"{stats.watching},{stats.completed},{stats.plan},{stats.on_hold},"
        f"{stats.dropped},{stats.rated},{stats.average_score:.2f}"
    )
    body = (
        f'  <g data-bgm-stats="{meta_attr}">\n'
        f'    {"".join(stat_parts)}\n'
        "  </g>\n"
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="114" '
        f'x2="{CONTENT_RIGHT}" y2="114"/>\n'
        f'  <g class="line-icon" transform="translate({CONTENT_LEFT} 129)">'
        '<path d="M6.5 11.5S1.5 8.5 1.5 5A2.7 2.7 0 014.2 2.2'
        'c.9 0 1.7.4 2.3 1.1.6-.7 1.4-1.1 2.3-1.1A2.7 2.7 0 0111.5 5'
        'C11.5 8.5 6.5 11.5 6.5 11.5z"/></g>\n'
        '  <text class="fg-secondary section-label" x="41" y="140">'
        "Recent Watching</text>\n"
        f'  {"".join(poster_parts)}\n'
        f'  <line class="subtle-line" x1="{CONTENT_LEFT}" y1="332" '
        f'x2="{CONTENT_RIGHT}" y2="332"/>\n'
        f'  <text class="fg-muted caption nums" x="{CONTENT_LEFT}" y="349">'
        f"{total_entries} anime in collection</text>\n"
        f'  <text class="fg-muted caption" x="{CONTENT_RIGHT}" y="349" '
        f'text-anchor="end">bgm.tv/user/{html.escape(user)}</text>'
    )

    return render_hairline_card(
        width=CARD_WIDTH,
        height=CARD_HEIGHT,
        title_id="bangumi-title",
        title="Bangumi Stats",
        desc="Bangumi anime collection statistics and six recently updated titles.",
        header_title="Bangumi Stats",
        header_meta=f"Updated {updated_date}",
        icon_svg=icon_svg,
        defs="\n".join(clip_parts),
        body=body,
    )


def parse_args() -> argparse.Namespace:
    repo_root = SCRIPT_DIR.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--user",
        default=os.getenv("BANGUMI_USER", DEFAULT_USER),
        help=f"Bangumi username or UID (default: {DEFAULT_USER})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=repo_root / "bangumi.svg",
        help="Output SVG path (default: repository root/bangumi.svg)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-request timeout in seconds (default: 15)",
    )
    parser.add_argument(
        "--from-existing",
        action="store_true",
        help="Re-render from the existing local SVG without network calls.",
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
    try:
        if args.from_existing:
            stats, recent, updated_date = parse_existing_svg(args.output)
            svg = render_svg(stats, recent, updated_date=updated_date, user=args.user)
            svg = try_embed_fonts(svg, enabled=not args.no_embed_fonts)
            write_svg_atomic(args.output, svg)
            logger.info(
                "Re-rendered %s from existing data (%s entries)",
                args.output.name,
                len(recent),
            )
            return 0

        nickname = get_user_nickname(args.user, timeout=args.timeout)
        collections = get_collections(args.user, timeout=args.timeout)
        stats = calculate_stats(collections)
        recent = get_recent_items(collections, timeout=args.timeout)
        updated_date = datetime.now(timezone.utc).date().isoformat()
        svg = render_svg(stats, recent, updated_date=updated_date, user=args.user)
        svg = try_embed_fonts(svg, enabled=not args.no_embed_fonts)
        write_svg_atomic(args.output, svg)
        logger.info(
            "Generated %s for %s: %s anime, %s recent titles",
            args.output.name,
            nickname,
            len(collections),
            len(recent),
        )
        return 0
    except (BangumiError, OSError) as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
