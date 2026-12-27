from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from catalog_parser.drive_combine import DriveMediaFile
from catalog_parser.inner_engineering import frame_looks_like_inner_engineering
from catalog_parser.miracle_of_mind import frame_looks_like_miracle_of_mind
from catalog_parser.sadhguru_app import (
    frame_looks_like_sadhguru_app,
    frame_looks_like_sadhguru_app_lead_in,
    sadhguru_app_end_card_if_present,
    sadhguru_app_image_kind,
)
from catalog_parser.save_soil import extend_to_end_card_lead_in, frame_looks_like_save_soil


def _write_app_card(path: Path) -> None:
    image = Image.new("RGB", (180, 102), (242, 236, 210))
    pixels = image.load()
    for y in range(0, 41):
        for x in range(180):
            pixels[x, y] = (234, 192, 72)
    for y in range(78, 92):
        for x in range(92, 136):
            pixels[x, y] = (8, 8, 8)
    image.save(path)


def _write_gold_title(path: Path) -> None:
    image = Image.new("RGB", (180, 102), (220, 160, 60))
    image.save(path)


def _write_navy(path: Path) -> None:
    image = Image.new("RGB", (180, 102), (40, 40, 109))
    image.save(path)


def _write_reel_card(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (242, 230, 190))
    pixels = image.load()
    for y in range(0, 36):
        for x in range(90):
            pixels[x, y] = (234, 192, 72)
    for y in range(48, 68):
        for x in range(12, 78):
            pixels[x, y] = (8, 8, 8)
    for y in range(88, 141):
        for x in range(18, 74):
            pixels[x, y] = (246, 246, 246)
    image.save(path)


def _write_app_fade(path: Path) -> None:
    image = Image.new("RGB", (180, 102), (90, 88, 74))
    pixels = image.load()
    for y in range(0, 41):
        for x in range(180):
            pixels[x, y] = (92, 78, 32)
    image.save(path)


def _write_reel_fade(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (70, 72, 64))
    pixels = image.load()
    for y in range(0, 36):
        for x in range(90):
            pixels[x, y] = (78, 64, 24)
    image.save(path)


def _write_talking_head(path: Path) -> None:
    image = Image.new("RGB", (180, 102), (56, 48, 47))
    pixels = image.load()
    for y in range(0, 41):
        for x in range(180):
            pixels[x, y] = (62, 50, 48)
    image.save(path)


class SadhguruAppFrameTests(unittest.TestCase):
    def test_yellow_card_with_store_badges_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "app.jpg"
            _write_app_card(path)
            self.assertTrue(frame_looks_like_sadhguru_app(path))
            self.assertFalse(frame_looks_like_save_soil(path))
            self.assertFalse(frame_looks_like_inner_engineering(path))
            self.assertFalse(frame_looks_like_miracle_of_mind(path))

    def test_gold_title_and_other_cards_do_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            gold = root / "gold.jpg"
            navy = root / "navy.jpg"
            _write_gold_title(gold)
            _write_navy(navy)
            self.assertFalse(frame_looks_like_sadhguru_app(gold))
            self.assertFalse(frame_looks_like_sadhguru_app(navy))

    def test_portrait_card_matches_and_a_tall_gold_card_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            reel = root / "reel.jpg"
            gold = root / "gold.jpg"
            _write_reel_card(reel)
            Image.new("RGB", (90, 160), (220, 160, 60)).save(gold)
            self.assertTrue(frame_looks_like_sadhguru_app(reel))
            self.assertFalse(frame_looks_like_sadhguru_app(gold))

    def test_image_names_encode_orientation(self) -> None:
        self.assertEqual(sadhguru_app_image_kind("SadhguruAppVideo.jpg"), "horizontal")
        self.assertEqual(sadhguru_app_image_kind("SadhguruAppVideo.jpeg"), "horizontal")
        self.assertEqual(sadhguru_app_image_kind("SadhguruAppReel.jpg"), "vertical")
        self.assertIsNone(sadhguru_app_image_kind("SaveSoilVideo.jpeg"))

    def test_lead_in_accepts_the_dim_fade(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fade = root / "fade.jpg"
            reel = root / "reel.jpg"
            talk = root / "talk.jpg"
            gold = root / "gold.jpg"
            _write_app_fade(fade)
            _write_reel_fade(reel)
            _write_talking_head(talk)
            _write_gold_title(gold)
            self.assertTrue(frame_looks_like_sadhguru_app_lead_in(fade))
            self.assertFalse(frame_looks_like_sadhguru_app(fade))
            self.assertTrue(frame_looks_like_sadhguru_app_lead_in(reel))
            self.assertFalse(frame_looks_like_sadhguru_app(reel))
            self.assertFalse(frame_looks_like_sadhguru_app_lead_in(talk))
            self.assertFalse(frame_looks_like_sadhguru_app_lead_in(gold))

    def test_lead_in_on_local_fade_frames(self) -> None:
        fade = Path("_tmp_chakras/detect-end/ref_3.48_180.jpg")
        content = Path("_tmp_chakras/detect-end/ref_3.40_180.jpg")
        reel_fade = Path("_tmp_endcard_fade/reel-app_76.56.jpg")
        reel_talk = Path("_tmp_endcard_fade/reel-app_76.40.jpg")
        if not all(path.is_file() for path in (fade, content, reel_fade, reel_talk)):
            self.skipTest("local Sadhguru App fade frames are not present")
        self.assertTrue(frame_looks_like_sadhguru_app_lead_in(fade))
        self.assertFalse(frame_looks_like_sadhguru_app(fade))
        self.assertFalse(frame_looks_like_sadhguru_app_lead_in(content))
        self.assertTrue(frame_looks_like_sadhguru_app_lead_in(reel_fade))
        self.assertFalse(frame_looks_like_sadhguru_app_lead_in(reel_talk))

    def test_lead_in_search_starts_before_the_finished_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "clip.mp4"
            video.write_bytes(b"video")

            def fake_extract(video_path, timestamp, destination, *, ffmpeg):
                del video_path, ffmpeg
                if timestamp >= 8.0:
                    _write_app_card(destination)
                elif timestamp >= 7.5:
                    _write_app_fade(destination)
                else:
                    _write_talking_head(destination)
                return destination

            with patch(
                "catalog_parser.save_soil._extract_frame",
                side_effect=fake_extract,
            ), patch(
                "catalog_parser.save_soil.resolve_ffmpeg_path",
                return_value="ffmpeg",
            ):
                start = extend_to_end_card_lead_in(
                    video,
                    8.0,
                    frame_looks_like_sadhguru_app,
                    frame_looks_like_sadhguru_app_lead_in,
                    lookback_seconds=2.0,
                    work_dir=Path(tmpdir),
                )
        self.assertGreaterEqual(start, 7.45)
        self.assertLess(start, 7.55)


class SadhguruAppReplaceTests(unittest.TestCase):
    def test_replace_overlays_from_the_fade_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            video = root / "clip.mp4"
            video.write_bytes(b"video")
            image = root / "SadhguruAppVideo.jpg"
            image.write_bytes(b"image")
            with patch(
                "catalog_parser.sadhguru_app.detect_ending_card",
                return_value=8.0,
            ), patch(
                "catalog_parser.sadhguru_app.extend_to_end_card_lead_in",
                return_value=7.5,
            ) as extend, patch(
                "catalog_parser.sadhguru_app.find_sadhguru_app_image",
                return_value=DriveMediaFile(
                    id="app",
                    name="SadhguruAppVideo.jpg",
                    mime_type="image/jpeg",
                    parent_id="folder",
                ),
            ), patch(
                "catalog_parser.sadhguru_app.download_drive_file",
                return_value=image,
            ), patch(
                "catalog_parser.sadhguru_app.overlay_save_soil_end_card",
                side_effect=lambda _video, _image, _start, output, **_kwargs: output.write_bytes(
                    b"out"
                ),
            ) as overlay, patch(
                "catalog_parser.sadhguru_app._orientation_from_video_file",
                return_value="horizontal",
            ):
                sadhguru_app_end_card_if_present(
                    MagicMock(),
                    video,
                    work_dir=root,
                    video_type="Video",
                )
        extend.assert_called_once()
        overlay.assert_called_once()
        self.assertEqual(overlay.call_args.args[2], 7.5)
