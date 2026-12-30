"""Minimal verification tests for hairline profile SVG generators."""

from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Final


REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
SCRIPTS_DIR: Final[Path] = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bangumi_card  # noqa: E402
import card_theme  # noqa: E402
import update_music_cards  # noqa: E402


EXPECTED_DIMENSIONS: Final[dict[str, tuple[str, str]]] = {
    "card.languages.svg": ("480", "336"),
    "card.habits.svg": ("480", "336"),
    "card.anilist.svg": ("480", "360"),
    "bangumi.svg": ("480", "360"),
    "music.week.svg": ("480", "516"),
    "music.all.svg": ("480", "516"),
}


class ProfileCardsTest(unittest.TestCase):
    """Validate text helpers, transparent SVG integrity, and parsers."""

    def test_display_width_and_truncate_handle_cjk(self) -> None:
        self.assertEqual(card_theme.display_width("abc"), 3)
        self.assertEqual(card_theme.display_width("番剧"), 4)
        self.assertEqual(card_theme.display_width("A番"), 3)
        self.assertEqual(card_theme.truncate_text("abcdef", 6), "abcdef")
        self.assertEqual(card_theme.truncate_text("abcdefg", 5), "abcd…")
        self.assertEqual(card_theme.truncate_text("落第贤者的学院无双", 8), "落第贤…")

    def test_font_stack_prefers_quicksand_and_chillroundf(self) -> None:
        self.assertIn("Quicksand", card_theme.FONT_SANS)
        self.assertIn("ChillRoundF", card_theme.FONT_SANS)

    def test_generated_svgs_are_transparent_valid_xml(self) -> None:
        cjk_cards = {"bangumi.svg", "music.week.svg", "music.all.svg"}
        latin_only_cards = {"card.languages.svg", "card.habits.svg"}
        for filename, (exp_w, exp_h) in EXPECTED_DIMENSIONS.items():
            svg_path = REPO_ROOT / filename
            content = svg_path.read_text(encoding="utf-8")
            with self.subTest(svg=filename):
                root = ET.fromstring(content)
                self.assertEqual(root.attrib.get("width"), exp_w)
                self.assertEqual(root.attrib.get("height"), exp_h)
                self.assertIn("@media (prefers-color-scheme: light)", content)
                self.assertIn("svg.theme-light", content)
                self.assertIn("@font-face", content)
                self.assertIn('font-family: "Quicksand"', content)
                self.assertIn("data:font/woff2;base64,", content)
                if filename in cjk_cards:
                    self.assertIn('font-family: "ChillRoundF"', content)
                if filename in latin_only_cards:
                    self.assertNotIn('font-family: "ChillRoundF"', content)
                self.assertNotIn("card-bg", content)
                self.assertNotIn("tile-bg", content)

    def test_bangumi_parser_is_idempotent(self) -> None:
        svg_path = REPO_ROOT / "bangumi.svg"
        stats, items, updated_date = bangumi_card.parse_existing_svg(svg_path)
        rerendered = bangumi_card.render_svg(stats, items, updated_date=updated_date)
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_svg = Path(tmp_dir) / "bangumi.svg"
            temp_svg.write_text(rerendered, encoding="utf-8")
            stats_again, items_again, date_again = bangumi_card.parse_existing_svg(
                temp_svg
            )
        self.assertEqual(stats, stats_again)
        self.assertEqual(items, items_again)
        self.assertEqual(updated_date, date_again)

    def test_music_parser_is_idempotent(self) -> None:
        for period, filename in (("week", "music.week.svg"), ("all", "music.all.svg")):
            content = (REPO_ROOT / filename).read_text(encoding="utf-8")
            tracks = update_music_cards.parse_tracks_from_svg(content)
            self.assertGreater(len(tracks), 0)
            rerendered = update_music_cards.render_music_card(period, tracks)
            tracks_again = update_music_cards.parse_tracks_from_svg(rerendered)
            self.assertEqual(tracks, tracks_again)


if __name__ == "__main__":
    unittest.main()
