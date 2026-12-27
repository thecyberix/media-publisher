from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from catalog_parser.drive_combine import DriveMediaFile
from catalog_parser.save_soil import (
    detect_save_soil_end_card,
    end_card_start_from_samples,
    end_card_start_from_window_samples,
    extend_to_end_card_lead_in,
    find_save_soil_image,
    frame_looks_like_save_soil,
    frame_looks_like_save_soil_lead_in,
    orientation_for_video_type,
    overlay_end_card_command,
    pick_save_soil_image,
    replace_save_soil_end_card_if_present,
    save_soil_image_kind,
)


def _media(name: str, file_id: str = "id") -> DriveMediaFile:
    return DriveMediaFile(
        id=file_id,
        name=name,
        mime_type="image/jpeg",
        parent_id="folder",
    )


def _write_save_soil_still(path: Path) -> None:
    image = Image.new("RGB", (180, 320), (18, 32, 110))
    pixels = image.load()
    for y in range(28, 110):
        for x in range(50, 130):
            if (x - 90) ** 2 + (y - 70) ** 2 <= 38**2:
                pixels[x, y] = (70, 170, 55)
    image.save(path)


def _write_horizontal_save_soil_still(path: Path) -> None:
    image = Image.new("RGB", (320, 180), (18, 32, 110))
    pixels = image.load()
    for y in range(20, 160):
        for x in range(18, 140):
            if (x - 78) ** 2 + (y - 90) ** 2 <= 52**2:
                pixels[x, y] = (70, 170, 55)
    image.save(path)


def _write_content_still(path: Path) -> None:
    image = Image.new("RGB", (180, 320), (118, 112, 118))
    pixels = image.load()
    for y in range(80, 220):
        for x in range(40, 140):
            pixels[x, y] = (160, 140, 120)
    image.save(path)


def _write_save_soil_fade(path: Path) -> None:
    image = Image.new("RGB", (180, 320), (5, 11, 36))
    pixels = image.load()
    for y in range(28, 110):
        for x in range(50, 130):
            if (x - 90) ** 2 + (y - 70) ** 2 <= 38**2:
                pixels[x, y] = (30, 40, 34)
    image.save(path)


class SaveSoilImageSelectionTests(unittest.TestCase):
    def test_kind_from_canonical_names(self) -> None:
        self.assertEqual(save_soil_image_kind("SaveSoilReel.jpeg"), "vertical")
        self.assertEqual(save_soil_image_kind("SaveSoilVideo.jpeg"), "horizontal")
        self.assertIsNone(save_soil_image_kind("thumbnail.jpg"))

    def test_kind_ignores_separators_and_case(self) -> None:
        self.assertEqual(save_soil_image_kind("save_soil_reel.PNG"), "vertical")
        self.assertEqual(save_soil_image_kind("Save-Soil-Video.JPG"), "horizontal")

    def test_pick_reel_image_for_vertical(self) -> None:
        picked = pick_save_soil_image(
            [_media("SaveSoilVideo.jpeg", "video"), _media("SaveSoilReel.jpeg", "reel")],
            orientation="vertical",
        )
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.id, "reel")

    def test_pick_video_image_for_horizontal(self) -> None:
        picked = pick_save_soil_image(
            [_media("SaveSoilReel.jpeg", "reel"), _media("SaveSoilVideo.jpeg", "video")],
            orientation="horizontal",
        )
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.id, "video")

    def test_orientation_from_airtable_type(self) -> None:
        self.assertEqual(orientation_for_video_type("Reel"), "vertical")
        self.assertEqual(orientation_for_video_type("Short"), "vertical")
        self.assertEqual(orientation_for_video_type("Video"), "horizontal")
        self.assertIsNone(orientation_for_video_type("other"))

    def test_find_save_soil_image_picks_reel_file(self) -> None:
        drive = MagicMock()
        with patch(
            "catalog_parser.save_soil.list_folder_children",
            return_value=[
                {
                    "id": "video-img",
                    "name": "SaveSoilVideo.jpeg",
                    "mimeType": "image/jpeg",
                },
                {
                    "id": "reel-img",
                    "name": "SaveSoilReel.jpeg",
                    "mimeType": "image/jpeg",
                },
            ],
        ), patch(
            "catalog_parser.save_soil.resolve_drive_item",
            side_effect=lambda _drive, item: item,
        ):
            picked = find_save_soil_image(
                drive, orientation="vertical", folder_id="save-soil-id"
            )
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.id, "reel-img")
        self.assertEqual(picked.name, "SaveSoilReel.jpeg")


class SaveSoilReplaceSkipTests(unittest.TestCase):
    def test_detects_on_reference_when_given(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            video = root / "mixed.mp4"
            reference = root / "REF 720p.mp4"
            video.write_bytes(b"video")
            reference.write_bytes(b"ref")
            with patch(
                "catalog_parser.save_soil.detect_save_soil_end_card",
                return_value=None,
            ) as detect:
                replace_save_soil_end_card_if_present(
                    MagicMock(),
                    video,
                    work_dir=root,
                    video_type="Reel",
                    reference_path=reference,
                )
        detect.assert_called_once()
        self.assertEqual(detect.call_args.args[0], reference)

    def test_replace_skips_missing_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "missing.mp4"
            result = replace_save_soil_end_card_if_present(
                MagicMock(),
                missing,
                work_dir=Path(tmpdir),
                video_type="Reel",
            )
        self.assertEqual(result.video_path, missing)
        self.assertFalse(result.detected)


class SaveSoilDetectionTests(unittest.TestCase):
    def test_frame_fingerprint_accepts_save_soil_still(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "soil.jpg"
            _write_save_soil_still(path)
            self.assertTrue(frame_looks_like_save_soil(path))

    def test_frame_fingerprint_accepts_horizontal_save_soil_still(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "soil_video.jpg"
            _write_horizontal_save_soil_still(path)
            self.assertTrue(frame_looks_like_save_soil(path))

    def test_frame_fingerprint_rejects_content_still(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "talk.jpg"
            _write_content_still(path)
            self.assertFalse(frame_looks_like_save_soil(path))
            self.assertFalse(frame_looks_like_save_soil_lead_in(path))

    def test_lead_in_accepts_the_dim_blue_fade(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fade = Path(tmpdir) / "fade.jpg"
            settled = Path(tmpdir) / "soil.jpg"
            _write_save_soil_fade(fade)
            _write_save_soil_still(settled)
            self.assertTrue(frame_looks_like_save_soil_lead_in(fade))
            self.assertFalse(frame_looks_like_save_soil(fade))
            self.assertTrue(frame_looks_like_save_soil_lead_in(settled))

    def test_lead_in_on_local_fade_frames(self) -> None:
        fade = Path("_tmp_savesoil_detect/f_42.6.jpg")
        content = Path("_tmp_savesoil_detect/f_42.5.jpg")
        foods = Path("_tmp_endcard_fade/foods-ref_0.10.jpg")
        if not all(path.is_file() for path in (fade, content, foods)):
            self.skipTest("local SAVE SOIL fade frames are not present")
        self.assertTrue(frame_looks_like_save_soil_lead_in(fade))
        self.assertFalse(frame_looks_like_save_soil(fade))
        self.assertFalse(frame_looks_like_save_soil_lead_in(content))
        self.assertTrue(frame_looks_like_save_soil_lead_in(foods))
        self.assertFalse(frame_looks_like_save_soil(foods))

    def test_detection_starts_at_the_fade(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "clip.mp4"
            video.write_bytes(b"video")

            def fake_extract(video_path, timestamp, destination, *, ffmpeg):
                del video_path, ffmpeg
                if timestamp >= 8.0:
                    _write_save_soil_still(destination)
                elif timestamp >= 7.4:
                    _write_save_soil_fade(destination)
                else:
                    _write_content_still(destination)
                return destination

            with patch(
                "catalog_parser.save_soil._picture_duration_seconds",
                return_value=10.0,
            ), patch(
                "catalog_parser.save_soil._extract_frame",
                side_effect=fake_extract,
            ), patch(
                "catalog_parser.save_soil.resolve_ffmpeg_path",
                return_value="ffmpeg",
            ):
                start = detect_save_soil_end_card(video, work_dir=Path(tmpdir))
        self.assertIsNotNone(start)
        assert start is not None
        self.assertGreaterEqual(start, 7.35)
        self.assertLess(start, 7.45)

    def test_lead_in_search_starts_before_the_finished_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "clip.mp4"
            video.write_bytes(b"video")

            def fake_extract(video_path, timestamp, destination, *, ffmpeg):
                del video_path, ffmpeg
                if timestamp >= 8.0:
                    _write_save_soil_still(destination)
                elif timestamp >= 7.4:
                    _write_save_soil_fade(destination)
                else:
                    _write_content_still(destination)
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
                    frame_looks_like_save_soil,
                    frame_looks_like_save_soil_lead_in,
                    lookback_seconds=2.0,
                    work_dir=Path(tmpdir),
                )
        self.assertGreaterEqual(start, 7.35)
        self.assertLess(start, 7.45)

    def test_frame_fingerprint_on_superfood_sample_frames(self) -> None:
        soil = Path("_tmp_savesoil_end_frames/t_44.jpg")
        content = Path("_tmp_savesoil_end_frames/t_42.jpg")
        if not soil.is_file() or not content.is_file():
            self.skipTest("local Superfood SAVE SOIL frames are not present")
        self.assertTrue(frame_looks_like_save_soil(soil))
        self.assertFalse(frame_looks_like_save_soil(content))

    def test_frame_fingerprint_on_animated_horizontal_end_card(self) -> None:
        start = Path("_tmp_savesoil_animated/frames/t_922.7.jpg")
        mid = Path("_tmp_savesoil_animated/frames/t_924.7.jpg")
        end = Path("_tmp_savesoil_animated/frames/t_926.7.jpg")
        content = Path("_tmp_savesoil_animated/frames/t_921.7.jpg")
        if not all(path.is_file() for path in (start, mid, end, content)):
            self.skipTest("local animated SAVE SOIL frames are not present")
        self.assertTrue(frame_looks_like_save_soil(start))
        self.assertTrue(frame_looks_like_save_soil(mid))
        self.assertTrue(frame_looks_like_save_soil(end))
        self.assertFalse(frame_looks_like_save_soil(content))

    def test_end_card_start_uses_first_matching_sample(self) -> None:
        start = end_card_start_from_samples(
            [(40.0, False), (42.5, False), (43.0, True), (47.4, True)],
            duration=47.56,
        )
        self.assertEqual(start, 43.0)

    def test_end_card_start_none_when_ending_is_content(self) -> None:
        self.assertIsNone(
            end_card_start_from_samples(
                [(10.0, False), (18.0, False)],
                duration=18.4,
            )
        )

    def test_window_finds_card_before_a_trailing_thumbnail(self) -> None:
        start = end_card_start_from_window_samples(
            [
                (40.0, False),
                (40.5, True),
                (41.0, True),
                (41.5, True),
                (42.0, False),
                (42.5, False),
            ]
        )
        self.assertEqual(start, 40.5)

    def test_window_ignores_a_single_matching_frame(self) -> None:
        self.assertIsNone(
            end_card_start_from_window_samples(
                [(40.0, False), (40.5, True), (41.0, False), (41.5, False)]
            )
        )

    def test_window_uses_the_latest_long_run(self) -> None:
        start = end_card_start_from_window_samples(
            [
                (30.0, True),
                (30.5, True),
                (31.0, True),
                (31.5, False),
                (38.0, True),
                (38.5, True),
                (39.0, True),
                (39.5, False),
            ]
        )
        self.assertEqual(start, 38.0)

    def test_end_card_start_none_when_card_too_short(self) -> None:
        self.assertIsNone(
            end_card_start_from_samples(
                [(9.6, False), (9.8, True)],
                duration=10.0,
            )
        )


class SaveSoilOverlayCommandTests(unittest.TestCase):
    def test_overlay_command_enables_from_detected_start(self) -> None:
        command = overlay_end_card_command(
            ffmpeg="ffmpeg",
            video_path=Path("clip.mp4"),
            image_path=Path("SaveSoilReel.jpeg"),
            output_path=Path("out.mp4"),
            start_seconds=43.0,
            width=1080,
            height=1920,
        )
        self.assertEqual(command[0], "ffmpeg")
        self.assertIn("gte(t,43.000)", " ".join(command))
        self.assertIn("SaveSoilReel.jpeg", command)
        self.assertIn("libx264", command)
        self.assertIn("0:a:0?", command)


if __name__ == "__main__":
    unittest.main()
