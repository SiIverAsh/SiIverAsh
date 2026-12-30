#!/usr/bin/env python3
"""Fetch and render NetEase music top-track cards in hairline style."""

from __future__ import annotations

import argparse
import html
import logging
import os
import random
import re
import sys
import time
from dataclasses import dataclass
from http.client import HTTPException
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
    truncate_text,
    write_svg_atomic,
)
from font_embed import try_embed_fonts  # noqa: E402


logger = logging.getLogger(__name__)

API_URL: Final[str] = "https://netease-music-widget.vercel.app/api"
USER_ID: Final[str] = os.environ.get("NETEASE_USER_ID", "623550269")
RETRIES: Final[int] = 5
TIMEOUT_SECONDS: Final[int] = 30
TRACK_LIMIT: Final[int] = 8
CARD_HEIGHT: Final[int] = 516
ROOT: Final[Path] = SCRIPT_DIR.parent


@dataclass(frozen=True)
class MusicTrack:
    """One ranked track row with optional embedded album art."""

    rank: int
    title: str
    artist: str
    cover_data_uri: str | None


def validate_svg(data: bytes, content_type: str) -> None:
    """Validate that an upstream HTTP body looks like an SVG document."""
    preview = data[:2048].lower()
    if len(data) < 200 or b"<svg" not in preview:
        raise ValueError("response is not a valid SVG")
    if content_type and not any(
        expected in content_type.lower()
        for expected in ("image/svg+xml", "text/xml", "application/xml")
    ):
        raise ValueError(f"unexpected content type: {content_type}")


def parse_tracks_from_svg(text: str) -> list[MusicTrack]:
    """Extract track metadata from upstream or hairline music SVGs."""
    tagged_blocks = re.findall(
        r'<g data-track-rank="(\d+)" data-track-title="([^"]*)" '
        r'data-track-artist="([^"]*)">(.*?)</g>',
        text,
        flags=re.DOTALL,
    )
    if tagged_blocks:
        tracks: list[MusicTrack] = []
        for rank_str, title, artist, block in tagged_blocks[:TRACK_LIMIT]:
            img_match = re.search(r'href="(data:image/[^;]+;base64,[^"]+)"', block)
            tracks.append(
                MusicTrack(
                    rank=int(rank_str),
                    title=html.unescape(title),
                    artist=html.unescape(artist),
                    cover_data_uri=img_match.group(1) if img_match else None,
                )
            )
        return tracks

    titles = re.findall(
        r'<text y="36"[^>]*>\s*(.*?)\s*</text>', text, flags=re.DOTALL
    )
    artists = re.findall(
        r'<text y="54"[^>]*>\s*(.*?)\s*</text>', text, flags=re.DOTALL
    )
    covers = re.findall(r'href="(data:image/[^;]+;base64,[^"]+)"', text)
    if not titles or len(titles) != len(artists):
        raise ValueError("upstream music SVG track layout changed")

    return [
        MusicTrack(
            rank=index + 1,
            title=html.unescape(title.strip()),
            artist=html.unescape(artists[index].strip()),
            cover_data_uri=covers[index] if index < len(covers) else None,
        )
        for index, title in enumerate(titles[:TRACK_LIMIT])
    ]


def render_music_card(period: str, tracks: list[MusicTrack]) -> str:
    """Render a transparent 480x516 hairline music tracklist card."""
    is_week = period == "week"
    header_title = "Last 7 Days" if is_week else "All Time"
    title_id = "music-week-title" if is_week else "music-all-title"
    desc = (
        "Top eight NetEase Cloud Music tracks from the last seven days."
        if is_week
        else "All-time top eight NetEase Cloud Music tracks."
    )
    icon_svg = (
        '<path d="M6 12.2V3l7.5-1.5v9.2"/>'
        '<circle cx="4.2" cy="12.2" r="2"/>'
        '<circle cx="11.7" cy="10.7" r="2"/>'
    )

    clip_parts: list[str] = []
    row_parts: list[str] = []
    start_y = 50
    row_step = 57
    cover_size = 38
    for index, track in enumerate(tracks[:TRACK_LIMIT]):
        ry = start_y + index * row_step
        cover_x = 48
        cover_y = ry + 9
        clip_id = f"music-{period}-cover-{index}"
        clip_parts.append(
            f'    <clipPath id="{clip_id}">'
            f'<rect x="{cover_x}" y="{cover_y}" width="{cover_size}" '
            f'height="{cover_size}" rx="4"/></clipPath>'
        )

        if track.cover_data_uri:
            cover_markup = (
                f'<image href="{html.escape(track.cover_data_uri, quote=True)}" '
                f'x="{cover_x}" y="{cover_y}" width="{cover_size}" '
                f'height="{cover_size}" preserveAspectRatio="xMidYMid slice" '
                f'clip-path="url(#{clip_id})"/>'
            )
        else:
            cover_markup = (
                f'<rect class="track-bg" x="{cover_x}" y="{cover_y}" '
                f'width="{cover_size}" height="{cover_size}" rx="4"/>'
                f'<text class="fg-muted" x="{cover_x + 19}" '
                f'y="{cover_y + 24}" font-size="15" text-anchor="middle">♪</text>'
            )

        separator = ""
        if index < min(len(tracks), TRACK_LIMIT) - 1:
            separator = (
                f'<line class="subtle-line" x1="{CONTENT_LEFT}" '
                f'y1="{ry + 56.5}" x2="{CONTENT_RIGHT}" y2="{ry + 56.5}"/>'
            )

        title_display = html.escape(truncate_text(track.title, 40))
        artist_display = html.escape(truncate_text(track.artist, 44))
        row_parts.append(
            f'<g data-track-rank="{track.rank}" '
            f'data-track-title="{html.escape(track.title, quote=True)}" '
            f'data-track-artist="{html.escape(track.artist, quote=True)}">'
            f'<text class="fg-muted nums" x="{CONTENT_LEFT}" y="{ry + 33}" '
            f'font-size="12">{track.rank:02d}</text>'
            f"{cover_markup}"
            f'<rect class="cover-border" x="{cover_x}" y="{cover_y}" '
            f'width="{cover_size}" height="{cover_size}" rx="4"/>'
            f'<text class="fg-primary" x="98" y="{ry + 24}" '
            f'font-size="13" font-weight="500">{title_display}</text>'
            f'<text class="fg-muted" x="98" y="{ry + 42}" '
            f'font-size="11.5">{artist_display}</text>'
            f"</g>{separator}"
        )

    return render_hairline_card(
        width=CARD_WIDTH,
        height=CARD_HEIGHT,
        title_id=title_id,
        title=header_title,
        desc=desc,
        header_title=header_title,
        header_meta="NetEase Music",
        icon_svg=icon_svg,
        defs="\n".join(clip_parts),
        body="  " + "\n  ".join(row_parts),
    )


def download_tracks(period: str) -> list[MusicTrack]:
    """Download one period card from upstream and parse its tracks."""
    query = urlencode(
        {
            "id": USER_ID,
            "type": period,
            "count": TRACK_LIMIT,
            "theme": "dark",
            "show_rank": "true",
        }
    )
    request = Request(
        f"{API_URL}?{query}",
        headers={
            "Accept": "image/svg+xml,application/xml;q=0.9,*/*;q=0.8",
            "User-Agent": "github-profile-music-card-updater/3.0",
        },
    )

    for attempt in range(1, RETRIES + 1):
        try:
            with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                data = response.read()
                validate_svg(data, response.headers.get("Content-Type", ""))
                return parse_tracks_from_svg(data.decode("utf-8"))
        except (HTTPError, URLError, HTTPException, OSError, ValueError) as exc:
            if attempt == RETRIES:
                raise RuntimeError(
                    f"failed to download {period!r} card after {RETRIES} attempts"
                ) from exc
            delay = min(2 ** (attempt - 1), 16) + random.random()
            logger.warning(
                "Attempt %s/%s for %r failed (%s); retrying in %.1fs",
                attempt,
                RETRIES,
                period,
                exc,
                delay,
            )
            time.sleep(delay)

    raise AssertionError("retry loop ended unexpectedly")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--from-existing",
        action="store_true",
        help="Re-render from local music.week.svg and music.all.svg offline.",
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

    cards: dict[str, str] = {}
    for period, filename in (("week", "music.week.svg"), ("all", "music.all.svg")):
        if args.from_existing:
            raw_text = (ROOT / filename).read_text(encoding="utf-8")
            tracks = parse_tracks_from_svg(raw_text)
        else:
            tracks = download_tracks(period)
        cards[filename] = try_embed_fonts(
            render_music_card(period, tracks), enabled=not args.no_embed_fonts
        )

    for filename, svg_content in cards.items():
        destination = ROOT / filename
        write_svg_atomic(destination, svg_content)
        logger.info("Updated %s (%s bytes)", destination.name, len(svg_content))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
