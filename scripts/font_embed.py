#!/usr/bin/env python3
"""Download, cache, subset, and inline Quicksand + ChillRoundF WOFF2 fonts."""

from __future__ import annotations

import argparse
import base64
import io
import json
import logging
import os
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.error import HTTPError
from urllib.request import Request, urlopen


logger = logging.getLogger(__name__)

DEFAULT_CACHE_DIR: Final[Path] = Path(
    os.environ.get("PROFILE_FONT_CACHE", "/tmp/siiverash-profile-fonts")
)
QUICKSAND_URL: Final[str] = (
    "https://raw.githubusercontent.com/google/fonts/main/ofl/quicksand/"
    "Quicksand%5Bwght%5D.ttf"
)
QUICKSAND_FILENAME: Final[str] = "Quicksand-Variable.ttf"
CHILLROUND_RELEASES_API: Final[str] = (
    "https://api.github.com/repos/Warren2060/ChillRound/releases"
)
CHILLROUND_FALLBACK_NAME: Final[str] = "ChillRoundF_v3.200.zip"
CHILLROUND_FALLBACK_URL: Final[str] = (
    "https://github.com/Warren2060/ChillRound/releases/download/v3.200/"
    "ChillRoundF_v3.200.zip"
)
HTTP_TIMEOUT_SECONDS: Final[float] = 60.0
USER_AGENT: Final[str] = (
    "SiIverAsh-Profile-FontEmbed/1.0 (+https://github.com/SiIverAsh/SiIverAsh)"
)
LATIN_EXTRA_CHARS: Final[frozenset[str]] = frozenset({"·", "—", "–"})
QUICKSAND_UNICODE_RANGE: Final[str] = "U+0020-007E, U+00A0-024F, U+2013-2014"


@dataclass(frozen=True)
class FontAssets:
    """Resolved local paths for cached Quicksand and ChillRoundF fonts."""

    quicksand_path: Path
    chillround_regular: Path
    chillround_bold: Path | None


def _http_headers(accept: str = "*/*") -> dict[str, str]:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    token = (
        os.environ.get("GITHUB_TOKEN", "").strip()
        or os.environ.get("GH_TOKEN", "").strip()
    )
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _download_bytes(url: str, *, accept: str = "*/*") -> bytes:
    request = Request(url, headers=_http_headers(accept))
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return response.read()


def _select_chillround_weights(font_files: list[Path]) -> tuple[Path, Path | None]:
    """Choose regular and optional medium/bold files from extracted fonts."""
    ordered = sorted(font_files, key=lambda path: path.name.lower())
    regular: Path | None = None
    medium: Path | None = None
    bold: Path | None = None
    for path in ordered:
        stem = path.stem.lower()
        if "regular" in stem and regular is None:
            regular = path
        elif "medium" in stem and medium is None:
            medium = path
        elif "bold" in stem and "semibold" not in stem and bold is None:
            bold = path
    if regular is None:
        non_bold = [
            path
            for path in ordered
            if "bold" not in path.stem.lower() and "light" not in path.stem.lower()
        ]
        regular = non_bold[0] if non_bold else ordered[0]
    strong = medium if medium is not None and medium != regular else bold
    if strong == regular:
        strong = None
    return regular, strong


def _find_cached_chillround(cache_dir: Path) -> list[Path]:
    return [
        path
        for path in cache_dir.iterdir()
        if path.is_file()
        and path.suffix.lower() in {".ttf", ".otf"}
        and "chillroundf" in path.name.lower()
    ]


def _download_chillround_assets(cache_dir: Path) -> list[Path]:
    asset_url = ""
    asset_name = ""
    try:
        payload_bytes = _download_bytes(
            CHILLROUND_RELEASES_API, accept="application/vnd.github+json"
        )
        releases: object = json.loads(payload_bytes.decode("utf-8"))
        if not isinstance(releases, list):
            raise ValueError("Unexpected ChillRound releases payload")
        for release in releases:
            if not isinstance(release, dict):
                continue
            assets = release.get("assets")
            if not isinstance(assets, list):
                continue
            for asset in assets:
                if not isinstance(asset, dict):
                    continue
                name = asset.get("name")
                dl_url = asset.get("browser_download_url")
                if not isinstance(name, str) or not isinstance(dl_url, str):
                    continue
                lower_name = name.lower()
                if "chillroundf" not in lower_name or "chillroundm" in lower_name:
                    continue
                if lower_name.endswith((".zip", ".ttf", ".otf")):
                    asset_url = dl_url
                    asset_name = name
                    break
            if asset_url:
                break
    except HTTPError as exc:
        if exc.code not in {403, 429}:
            raise
        logger.warning(
            "GitHub API returned HTTP %s; using pinned release %s",
            exc.code,
            CHILLROUND_FALLBACK_NAME,
        )
        asset_url = CHILLROUND_FALLBACK_URL
        asset_name = CHILLROUND_FALLBACK_NAME

    if not asset_url:
        raise ValueError(
            "No ChillRoundF .zip/.ttf/.otf release asset found in Warren2060/ChillRound"
        )

    logger.info("Downloading %s", asset_name)
    raw_asset = _download_bytes(asset_url)
    extracted: list[Path] = []
    cache_resolved = cache_dir.resolve()

    if asset_name.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(raw_asset)) as archive:
            for member in archive.infolist():
                if member.is_dir() or "__MACOSX" in member.filename:
                    continue
                member_name = Path(member.filename).name
                lower_member = member_name.lower()
                if (
                    not lower_member.endswith((".ttf", ".otf"))
                    or "chillroundf" not in lower_member
                ):
                    continue
                target = (cache_dir / member_name).resolve()
                if not target.is_relative_to(cache_resolved):
                    raise ValueError(f"Unsafe archive path: {member.filename!r}")
                target.write_bytes(archive.read(member))
                extracted.append(target)
    else:
        target = (cache_dir / Path(asset_name).name).resolve()
        if not target.is_relative_to(cache_resolved):
            raise ValueError(f"Unsafe asset filename: {asset_name!r}")
        target.write_bytes(raw_asset)
        extracted.append(target)

    if not extracted:
        raise ValueError(f"Archive {asset_name!r} contained no ChillRoundF fonts")
    return extracted


def ensure_fonts(cache_dir: Path = DEFAULT_CACHE_DIR) -> FontAssets:
    """Ensure Quicksand and ChillRoundF source fonts exist in cache_dir."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    quicksand_path = cache_dir / QUICKSAND_FILENAME
    if not quicksand_path.is_file():
        logger.info("Downloading Quicksand variable font")
        quicksand_path.write_bytes(_download_bytes(QUICKSAND_URL))

    chillround_files = _find_cached_chillround(cache_dir)
    if not chillround_files:
        chillround_files = _download_chillround_assets(cache_dir)

    regular, bold = _select_chillround_weights(chillround_files)
    return FontAssets(
        quicksand_path=quicksand_path,
        chillround_regular=regular,
        chillround_bold=bold,
    )


def _collect_visible_text(svg_text: str) -> str:
    """Extract all visible characters inside SVG <text> and <tspan> nodes."""
    root = ET.fromstring(svg_text)
    chunks: list[str] = []

    def _walk(node: ET.Element) -> None:
        if node.text:
            chunks.append(node.text)
        for child in node:
            _walk(child)
            if child.tail:
                chunks.append(child.tail)

    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "text":
            _walk(element)
    return "".join(chunks)


def _read_cmap_codepoints(font_path: Path) -> set[int]:
    from fontTools.ttLib import TTFont  # type: ignore[import-untyped]

    with TTFont(font_path) as font:
        cmap = font.getBestCmap()
        return set(cmap.keys()) if cmap else set()


def _subset_to_woff2_base64(font_path: Path, text: str) -> str:
    from fontTools.subset import Options, Subsetter  # type: ignore[import-untyped]
    from fontTools.ttLib import TTFont  # type: ignore[import-untyped]

    options = Options()
    options.flavor = "woff2"
    options.desubroutinize = True
    options.layout_features = ["*"]
    options.recalc_timestamp = False

    with TTFont(font_path) as font:
        subsetter = Subsetter(options=options)
        subsetter.populate(text=text)
        subsetter.subset(font)
        buffer = io.BytesIO()
        font.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _font_face_rule(
    family: str,
    b64_woff2: str,
    font_weight: str,
    unicode_range: str | None = None,
) -> str:
    range_line = f"\n      unicode-range: {unicode_range};" if unicode_range else ""
    return (
        "    @font-face {\n"
        f'      font-family: "{family}";\n'
        f'      src: url("data:font/woff2;base64,{b64_woff2}") format("woff2");\n'
        f"      font-weight: {font_weight};\n"
        "      font-style: normal;"
        f"{range_line}\n"
        "    }"
    )


def embed_fonts_in_svg(svg_text: str, assets: FontAssets) -> str:
    """Subset and embed Quicksand + ChillRoundF WOFF2 rules into an SVG."""
    visible = _collect_visible_text(svg_text)
    if not visible:
        return svg_text

    quicksand_cmap = _read_cmap_codepoints(assets.quicksand_path)
    latin_set: set[str] = {" "}
    cjk_set: set[str] = set()
    for char in visible:
        code = ord(char)
        is_latin_candidate = code <= 0x024F or char in LATIN_EXTRA_CHARS
        if is_latin_candidate and code in quicksand_cmap:
            latin_set.add(char)
        elif not char.isspace():
            cjk_set.add(char)

    rules: list[str] = []
    if latin_set:
        latin_b64 = _subset_to_woff2_base64(
            assets.quicksand_path, "".join(sorted(latin_set))
        )
        rules.append(
            _font_face_rule("Quicksand", latin_b64, "300 700", QUICKSAND_UNICODE_RANGE)
        )

    if cjk_set:
        cjk_text = "".join(sorted(cjk_set | {" "}))
        regular_b64 = _subset_to_woff2_base64(assets.chillround_regular, cjk_text)
        if assets.chillround_bold is not None:
            bold_b64 = _subset_to_woff2_base64(assets.chillround_bold, cjk_text)
            rules.append(_font_face_rule("ChillRoundF", regular_b64, "400"))
            rules.append(_font_face_rule("ChillRoundF", bold_b64, "500 700"))
        else:
            rules.append(_font_face_rule("ChillRoundF", regular_b64, "400 700"))

    if not rules:
        return svg_text

    marker = "  <style>\n"
    if marker not in svg_text:
        raise ValueError("SVG is missing expected '<style>' header marker")
    block = "\n".join(rules) + "\n"
    return svg_text.replace(marker, marker + block, 1)


def try_embed_fonts(
    svg_text: str,
    *,
    enabled: bool = True,
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> str:
    """Embed fonts when enabled and fontTools/assets are available."""
    if not enabled:
        return svg_text
    try:
        import fontTools  # type: ignore[import-untyped]  # noqa: F401
    except ImportError:
        logger.warning("fontTools not installed; keeping system font fallback")
        return svg_text
    try:
        assets = ensure_fonts(cache_dir)
        return embed_fonts_in_svg(svg_text, assets)
    except Exception as exc:  # noqa: BLE001 - optional font embedding fallback
        logger.warning("Skipping embedded WOFF2 fonts (%s)", exc)
        return svg_text


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help=f"Directory used to cache source fonts (default: {DEFAULT_CACHE_DIR})",
    )
    parser.add_argument(
        "--ensure-only",
        action="store_true",
        help="Download and verify source fonts in the cache directory.",
    )
    parser.add_argument(
        "--embed",
        type=Path,
        nargs="*",
        default=[],
        help="Existing SVG files to update in place with embedded font subsets.",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = parse_args()
    assets = ensure_fonts(args.cache_dir)
    logger.info(
        "Fonts ready: quicksand=%s, chillround_regular=%s, chillround_bold=%s",
        assets.quicksand_path.name,
        assets.chillround_regular.name,
        assets.chillround_bold.name if assets.chillround_bold else "none",
    )
    if args.ensure_only:
        return 0
    for svg_path in args.embed:
        original = svg_path.read_text(encoding="utf-8")
        updated = embed_fonts_in_svg(original, assets)
        svg_path.write_text(updated, encoding="utf-8", newline="\n")
        logger.info("Embedded fonts into %s (%s bytes)", svg_path.name, len(updated))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
