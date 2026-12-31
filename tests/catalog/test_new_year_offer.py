from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from catalog_parser.drive_combine import DriveMediaFile
from catalog_parser.new_year_offer import (
    find_new_year_offer_image,
    frame_looks_like_new_year_offer,
    frame_looks_like_new_year_offer_lead_in,
    new_year_offer_end_card_if_present,
    new_year_offer_image_kind,
    pick_new_year_offer_image,
)
from catalog_parser.save_soil import EndCardOverlay


def _write_reel_card(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (16, 22, 30))
    pixels = image.load()
    for y in range(15, 27):
        for x in range(22, 68):
            pixels[x, y] = (245, 245, 245)
    for y in range(55, 67):
        for x in range(16, 74):
            pixels[x, y] = (228, 120, 40)
    for y in range(100, 150):
        for x in range(25, 65):
            pixels[x, y] = (210, 130, 80)
    image.save(path)


def _write_wide_card(path: Path) -> None:
    image = Image.new("RGB", (160, 90), (16, 22, 30))
    pixels = image.load()
    for y in range(12, 24):
        for x in range(20, 65):
            pixels[x, y] = (245, 245, 245)
    for y in range(34, 46):
        for x in range(20, 75):
            pixels[x, y] = (228, 120, 40)
    for y in range(7, 83):
        for x in range(88, 152):
            if ((x - 120) / 30) ** 2 + ((y - 45) / 38) ** 2 <= 1:
                pixels[x, y] = (210, 130, 80)
    image.save(path)


def _write_dim_copy(source: Path, destination: Path) -> None:
    Image.open(source).convert("RGB").point(lambda value: int(value * 0.4)).save(destination)


def _write_content(path: Path) -> None:
    image = Image.new("RGB", (90, 160), (165, 118, 82))
    pixels = image.load()
    for y in range(30, 140):
        for x in range(20, 70):
            pixels[x, y] = (195, 150, 105)
    image.save(path)


def _write_dark_plate(path: Path) -> None:
    Image.new("RGB", (90, 160), (14, 24, 40)).save(path)


class NewYearOfferFrameTests(unittest.TestCase):
    def test_finished_vertical_and_horizontal_cards_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            reel = root / "reel.jpg"
            wide = root / "wide.jpg"
            _write_reel_card(reel)
            _write_wide_card(wide)
            self.assertTrue(frame_looks_like_new_year_offer(reel))
            self.assertTrue(frame_looks_like_new_year_offer(wide))

    def test_content_and_dark_plates_do_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            content = root / "content.jpg"
            dark = root / "dark.jpg"
            _write_content(content)
            _write_dark_plate(dark)
            self.assertFalse(frame_looks_like_new_year_offer(content))
            self.assertFalse(frame_looks_like_new_year_offer(dark))
            self.assertFalse(frame_looks_like_new_year_offer_lead_in(content))
            self.assertFalse(frame_looks_like_new_year_offer_lead_in(dark))

    def test_dim_fade_matches_lead_in_but_not_finished_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            reel = root / "reel.jpg"
            wide = root / "wide.jpg"
            reel_fade = root / "reel-fade.jpg"
            wide_fade = root / "wide-fade.jpg"
            _write_reel_card(reel)
            _write_wide_card(wide)
            _write_dim_copy(reel, reel_fade)
            _write_dim_copy(wide, wide_fade)
            self.assertFalse(frame_looks_like_new_year_offer(reel_fade))
            self.assertFalse(frame_looks_like_new_year_offer(wide_fade))
            self.assertTrue(frame_looks_like_new_year_offer_lead_in(reel_fade))
            self.assertTrue(frame_looks_like_new_year_offer_lead_in(wide_fade))

    def test_lead_in_on_local_new_year_offer_frames(self) -> None:
        card = Path("_tmp_nyo/frames/comb_05.png")
        translated = Path("_tmp_nyo/NewYearOfferReel.jpeg")
        fade = Path("_tmp_nyo/fadetest/en_0.30.jpg")
        other_reel = Path("_tmp_mystery/end/last_combined.png")
        other_wide = Path("_tmp_mystery/end/last_ref.png")
        if not all(path.is_file() for path in (card, translated)):
            self.skipTest("local New Year Offer frames are not present")
        self.assertTrue(frame_looks_like_new_year_offer(card))
        self.assertTrue(frame_looks_like_new_year_offer(translated))
        if other_reel.is_file():
            self.assertFalse(frame_looks_like_new_year_offer(other_reel))
            self.assertFalse(frame_looks_like_new_year_offer_lead_in(other_reel))
        if other_wide.is_file():
            self.assertFalse(frame_looks_like_new_year_offer(other_wide))
            self.assertFalse(frame_looks_like_new_year_offer_lead_in(other_wide))
        if fade.is_file():
            self.assertFalse(frame_looks_like_new_year_offer(fade))
            self.assertTrue(frame_looks_like_new_year_offer_lead_in(fade))


class NewYearOfferImageSelectionTests(unittest.TestCase):
    def test_image_names_encode_orientation(self) -> None:
        self.assertEqual(new_year_offer_image_kind("NewYearOfferReel.jpeg"), "vertical")
        self.assertEqual(new_year_offer_image_kind("new_year_offer_reel.PNG"), "vertical")
        self.assertEqual(new_year_offer_image_kind("NewYearOfferVideo.jpeg"), "horizontal")
        self.assertEqual(new_year_offer_image_kind("new-year-offer-video.jpg"), "horizontal")
        self.assertIsNone(new_year_offer_image_kind("SaveSoilReel.jpeg"))

    def test_pick_image_by_orientation(self) -> None:
        reel = DriveMediaFile("reel", "NewYearOfferReel.jpeg", "image/jpeg", "folder")
        video = DriveMediaFile("video", "NewYearOfferVideo.jpeg", "image/jpeg", "folder")
        self.assertEqual(
            pick_new_year_offer_image([video, reel], orientation="vertical"),
            reel,
        )
        self.assertEqual(
            pick_new_year_offer_image([reel, video], orientation="horizontal"),
            video,
        )
        self.assertIsNone(
            pick_new_year_offer_image([reel], orientation="horizontal"),
        )

    def test_find_image_reads_override_folder(self) -> None:
        drive = MagicMock()
        with patch(
            "catalog_parser.new_year_offer.list_folder_children",
            return_value=[
                {
                    "id": "other",
                    "name": "SaveSoilReel.jpeg",
                    "mimeType": "image/jpeg",
                },
                {
                    "id": "reel-img",
                    "name": "NewYearOfferReel.jpeg",
                    "mimeType": "image/jpeg",
                },
                {
                    "id": "video-img",
                    "name": "NewYearOfferVideo.jpeg",
                    "mimeType": "image/jpeg",
                },
            ],
        ), patch(
            "catalog_parser.new_year_offer.resolve_drive_item",
            side_effect=lambda _drive, item: item,
        ):
            picked = find_new_year_offer_image(
                drive, orientation="horizontal", folder_id="images-id"
            )
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.id, "video-img")


class NewYearOfferReplaceTests(unittest.TestCase):
    def test_detects_on_reference_when_given(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            video = root / "mixed.mp4"
            reference = root / "REF 720p.mp4"
            video.write_bytes(b"video")
            reference.write_bytes(b"ref")
            with patch(
                "catalog_parser.new_year_offer.detect_ending_card",
                return_value=None,
            ) as detect:
                result = new_year_offer_end_card_if_present(
                    MagicMock(),
                    video,
                    work_dir=root,
                    video_type="Reel",
                    reference_path=reference,
                )
        self.assertFalse(result.detected)
        detect.assert_called_once()
        self.assertEqual(detect.call_args.args[0], reference)

    def test_replace_overlays_from_the_fade_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            video = root / "clip.mp4"
            video.write_bytes(b"original")
            reference = root / "REF.mp4"
            reference.write_bytes(b"reference")
            image = root / "NewYearOfferReel.jpeg"
            image.write_bytes(b"image")

            def download(_drive, _file_id, dest: Path) -> Path:
                dest.write_bytes(b"image")
                return dest

            def overlay(_video, _image, _start, replaced: Path, ffmpeg_path=None) -> Path:
                del ffmpeg_path
                replaced.write_bytes(b"replaced")
                return replaced

            with (
                patch(
                    "catalog_parser.new_year_offer.detect_ending_card",
                    return_value=8.0,
                ) as detect,
                patch(
                    "catalog_parser.new_year_offer.extend_to_end_card_lead_in",
                    return_value=7.5,
                ) as extend,
                patch(
                    "catalog_parser.new_year_offer.find_new_year_offer_image",
                    return_value=DriveMediaFile(
                        id="nyo",
                        name="NewYearOfferReel.jpeg",
                        mime_type="image/jpeg",
                        parent_id="folder",
                    ),
                ) as find,
                patch(
                    "catalog_parser.new_year_offer.download_drive_file",
                    side_effect=download,
                ),
                patch(
                    "catalog_parser.new_year_offer.overlay_save_soil_end_card",
                    side_effect=overlay,
                ) as overlay_mock,
            ):
                result = new_year_offer_end_card_if_present(
                    object(),
                    video,
                    work_dir=root,
                    video_type="Reel",
                    reference_path=reference,
                )
            self.assertEqual(result, EndCardOverlay(video, True))
            self.assertEqual(video.read_bytes(), b"replaced")
            detect.assert_called_once()
            self.assertEqual(detect.call_args.args[0], reference)
            extend.assert_called_once()
            self.assertEqual(extend.call_args.args[1], 8.0)
            find.assert_called_once()
            self.assertEqual(find.call_args.kwargs["orientation"], "vertical")
            overlay_mock.assert_called_once()
            self.assertEqual(overlay_mock.call_args.args[2], 7.5)

    def test_missing_translated_still_leaves_the_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            video = root / "clip.mp4"
            video.write_bytes(b"original")
            with (
                patch(
                    "catalog_parser.new_year_offer.detect_ending_card",
                    return_value=12.0,
                ),
                patch(
                    "catalog_parser.new_year_offer.extend_to_end_card_lead_in",
                    return_value=12.0,
                ),
                patch(
                    "catalog_parser.new_year_offer.find_new_year_offer_image",
                    return_value=None,
                ),
            ):
                result = new_year_offer_end_card_if_present(
                    object(),
                    video,
                    work_dir=root,
                    video_type="Reel",
                )
            self.assertEqual(result, EndCardOverlay(video, True))
            self.assertEqual(video.read_bytes(), b"original")

    def test_missing_video_is_not_detected(self) -> None:
        result = new_year_offer_end_card_if_present(
            object(),
            Path("missing.mp4"),
            work_dir=Path("tmp"),
        )
        self.assertFalse(result.detected)


if __name__ == "__main__":
    unittest.main()
