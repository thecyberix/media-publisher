from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from catalog_parser.inner_engineering import frame_looks_like_inner_engineering
from catalog_parser.maha_shivaratri import (
    frame_looks_like_maha_shivaratri,
    maha_shivaratri_image_kind,
)
from catalog_parser.miracle_of_mind import frame_looks_like_miracle_of_mind
from catalog_parser.sadhguru_app import frame_looks_like_sadhguru_app
from catalog_parser.save_soil import frame_looks_like_save_soil


def _write_card(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (24, 13, 14))
    pixels = image.load()
    for y in range(0, 26):
        for x in range(90):
            pixels[x, y] = (42, 40, 108)
    for y in range(78, 81):
        for x in range(8, 82):
            pixels[x, y] = (240, 240, 240)
    for y in range(144, 160):
        for x in range(90):
            pixels[x, y] = (8, 1, 32)
    image.save(path)


def _write_bright_sky(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (139, 167, 191))
    image.save(path)


def _write_talking_head(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (159, 111, 77))
    image.save(path)


class MahaShivaratriFrameTests(unittest.TestCase):
    def test_portrait_night_card_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "card.jpg"
            _write_card(path)
            self.assertTrue(frame_looks_like_maha_shivaratri(path))
            self.assertFalse(frame_looks_like_save_soil(path))
            self.assertFalse(frame_looks_like_inner_engineering(path))
            self.assertFalse(frame_looks_like_miracle_of_mind(path))
            self.assertFalse(frame_looks_like_sadhguru_app(path))

    def test_bright_sky_and_talking_head_do_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sky = root / "sky.jpg"
            talk = root / "talk.jpg"
            _write_bright_sky(sky)
            _write_talking_head(talk)
            self.assertFalse(frame_looks_like_maha_shivaratri(sky))
            self.assertFalse(frame_looks_like_maha_shivaratri(talk))

    def test_landscape_card_does_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "wide.jpg"
            _write_card(path)
            wide = Image.open(path).resize((160, 90))
            wide_path = Path(tmpdir) / "wide-out.jpg"
            wide.save(wide_path)
            self.assertFalse(frame_looks_like_maha_shivaratri(wide_path))

    def test_image_names_encode_orientation(self) -> None:
        self.assertEqual(maha_shivaratri_image_kind("MahaShivaRatriReel.jpeg"), "vertical")
        self.assertEqual(maha_shivaratri_image_kind("MahaShivaRatriVideo.jpg"), "horizontal")
        self.assertIsNone(maha_shivaratri_image_kind("SadhguruAppReel.jpg"))
