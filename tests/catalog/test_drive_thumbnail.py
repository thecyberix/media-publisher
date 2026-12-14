from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

from catalog_parser.canva import is_canva_auth_error
from catalog_parser.drive_thumbnail import (
    DriveThumbnailError,
    build_airtable_attachment,
    download_canva_thumbnail,
    enrich_records_with_original_video_thumbnails,
    find_peer_youtube_ct_link,
    find_thumbnail_image_in_folder,
    image_looks_empty,
    resolve_canva_design_drive_url,
    resolve_original_video_thumbnail,
)


def _write_solid_jpeg(path: Path, color: tuple[int, int, int] = (0, 0, 0)) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (256, 256), color).save(path, "JPEG", quality=90)
    return path


def _write_noisy_jpeg(path: Path) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (128, 128))
    image.putdata(
        [(index % 256, (index * 3) % 256, (index * 7) % 256) for index in range(128 * 128)]
    )
    image.save(path, "JPEG", quality=90)
    return path


class DriveThumbnailTests(unittest.TestCase):
    def test_find_thumbnail_image_prefers_thumbnail_name(self) -> None:
        drive_service = MagicMock()
        with patch(
            "catalog_parser.drive_thumbnail.list_folder_children",
            return_value=[
                {"id": "img-1", "name": "cover.png", "mimeType": "image/png"},
                {"id": "img-2", "name": "yt_thumbnail.jpg", "mimeType": "image/jpeg"},
            ],
        ):
            with patch(
                "catalog_parser.drive_thumbnail.resolve_drive_item",
                side_effect=lambda _drive, item: item,
            ):
                image = find_thumbnail_image_in_folder(drive_service, "folder-id")

        self.assertIsNotNone(image)
        assert image is not None
        self.assertEqual(image["id"], "img-2")

    def test_resolve_original_video_thumbnail_ignores_drive_tn_without_canva(self) -> None:
        drive_service = MagicMock()
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value=None,
        ):
            attachment, source = resolve_original_video_thumbnail(
                drive_service,
                None,
                "folder-id",
                original_video_url="https://youtu.be/abc123",
            )
        self.assertIsNone(attachment)
        self.assertIsNone(source)

    def test_resolve_original_video_thumbnail_uses_canva_for_canva_link(self) -> None:
        drive_service = MagicMock()
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value="https://www.canva.com/design/abc/view",
        ):
            with patch(
                "catalog_parser.drive_thumbnail._resolve_canva_attachment",
                return_value=(
                    build_airtable_attachment(
                        "https://export.canva.com/thumb.jpg",
                        filename="canva-export.jpg",
                    ),
                    "canva-export",
                ),
            ) as canva_mock:
                attachment, source = resolve_original_video_thumbnail(
                    drive_service,
                    None,
                    "folder-id",
                    original_video_url="https://youtu.be/abc123",
                    canva_client=MagicMock(),
                )

        canva_mock.assert_called_once()
        self.assertEqual(source, "canva-export")
        self.assertEqual(attachment[0]["url"], "https://export.canva.com/thumb.jpg")

    def test_enrich_records_queues_review_even_when_drive_tn_present(self) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value=None,
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                side_effect=lambda _url, dest: dest.parent.mkdir(parents=True, exist_ok=True)
                or dest.write_bytes(b"jpg"),
            ):
                with patch(
                    "catalog_parser.drive_thumbnail._original_thumbnail_matches_video_aspect",
                    return_value=True,
                ):
                    enriched = enrich_records_with_original_video_thumbnails(
                        records,
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                    )

        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertNotIn("_originalThumbnailPath", enriched[0])
        self.assertIn("_thumbnailReviewPath", enriched[0])
        self.assertEqual(enriched[0]["ytThumbnailSource"], "original-platform:review-queue")

    def test_enrich_records_stages_drive_psd_after_canva_missing(self) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]

        def _stage_psd(
            _drive, _folder, *, destination, updated, thumbnail_field, video_type=None
        ):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"psd-jpeg")
            updated["_originalThumbnailPath"] = str(destination)
            updated.pop("_thumbnailReviewPath", None)
            updated[f"{thumbnail_field}Source"] = "drive-psd"
            return True

        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value=None,
        ):
            with patch(
                "catalog_parser.drive_thumbnail._try_stage_drive_psd_original",
                side_effect=_stage_psd,
            ):
                with patch(
                    "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                ) as platform_mock:
                    enriched = enrich_records_with_original_video_thumbnails(
                        records,
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                    )

        platform_mock.assert_not_called()
        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertIn("_originalThumbnailPath", enriched[0])
        self.assertNotIn("_thumbnailReviewPath", enriched[0])
        self.assertEqual(enriched[0]["ytThumbnailSource"], "drive-psd")

    def test_enrich_records_stages_canva_thumbnail_when_canva_link(self) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value="https://www.canva.com/design/abc/view",
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=lambda _url, dest, canva_client=None, canva_web_client=None: (
                    dest.parent.mkdir(parents=True, exist_ok=True),
                    dest.write_bytes(b"canva"),
                    "canva-export",
                )[-1],
            ):
                enriched = enrich_records_with_original_video_thumbnails(
                    records,
                    drive_service,
                    None,
                    staging_dir=staging_dir,
                    canva_client=MagicMock(),
                )

        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertIn("_originalThumbnailPath", enriched[0])
        self.assertEqual(enriched[0]["ytThumbnailSource"], "canva-export")
        self.assertNotIn("_canvaDesignUrl", enriched[0])

    def test_download_canva_thumbnail_raises_when_share_preview_fails(
        self,
    ) -> None:
        import tempfile

        from catalog_parser.canva import CanvaError

        destination = Path(tempfile.mkdtemp()) / "thumb.jpg"
        with patch(
            "catalog_parser.drive_thumbnail._resolve_canva_attachment",
            side_effect=CanvaError(
                'Canva POST /exports failed with HTTP 403: '
                '{"code":"permission_denied","message":'
                '"Not allowed to access design with id DAGa81rbUOw"}'
            ),
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_share_preview",
                side_effect=RuntimeError("no public preview"),
            ):
                with self.assertRaises(DriveThumbnailError) as ctx:
                    download_canva_thumbnail(
                        "https://www.canva.com/design/DAGa81rbUOw/view",
                        destination,
                        canva_client=MagicMock(),
                    )
        self.assertIn("share preview also failed", str(ctx.exception))
        self.assertFalse(is_canva_auth_error(ctx.exception))

    def test_download_canva_thumbnail_uses_public_share_preview(
        self,
    ) -> None:
        import tempfile

        from catalog_parser.canva import CanvaError

        destination = Path(tempfile.mkdtemp()) / "thumb.jpg"
        with patch(
            "catalog_parser.drive_thumbnail._resolve_canva_attachment",
            side_effect=CanvaError(
                'Canva POST /exports failed with HTTP 403: '
                '{"code":"permission_denied","message":'
                '"Not allowed to access design with id DAG_-usKEHQ"}'
            ),
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_share_preview",
                side_effect=lambda _url, dest: _write_noisy_jpeg(dest),
            ):
                source = download_canva_thumbnail(
                    "https://www.canva.com/design/DAG_-usKEHQ/Gf7htm9P2120Plv54YiiNw/view",
                    destination,
                    canva_client=MagicMock(),
                )
        self.assertEqual(source, "canva-share-preview")
        self.assertFalse(image_looks_empty(destination))

    def test_download_canva_thumbnail_uses_share_preview_on_auth_error(
        self,
    ) -> None:
        import tempfile

        from catalog_parser.canva import CanvaError

        destination = Path(tempfile.mkdtemp()) / "thumb.jpg"
        with patch(
            "catalog_parser.drive_thumbnail._resolve_canva_attachment",
            side_effect=CanvaError(
                'Canva token exchange failed with HTTP 400: '
                '{"error":"invalid_grant"}'
            ),
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_share_preview",
                side_effect=lambda _url, dest: _write_noisy_jpeg(dest),
            ) as preview_mock:
                source = download_canva_thumbnail(
                    "https://www.canva.com/design/DAGa81rbUOw/view",
                    destination,
                    canva_client=MagicMock(),
                )
        preview_mock.assert_called_once()
        self.assertEqual(source, "canva-share-preview")
        self.assertFalse(image_looks_empty(destination))

    def test_download_canva_thumbnail_raises_auth_error_when_share_preview_fails(
        self,
    ) -> None:
        import tempfile

        from catalog_parser.canva import CanvaError

        destination = Path(tempfile.mkdtemp()) / "thumb.jpg"
        with patch(
            "catalog_parser.drive_thumbnail._resolve_canva_attachment",
            side_effect=CanvaError(
                'Canva token exchange failed with HTTP 400: '
                '{"error":"invalid_grant"}'
            ),
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_share_preview",
                side_effect=RuntimeError("share preview unavailable"),
            ) as preview_mock:
                with self.assertRaises(DriveThumbnailError) as ctx:
                    download_canva_thumbnail(
                        "https://www.canva.com/design/DAGa81rbUOw/view",
                        destination,
                        canva_client=MagicMock(),
                    )
        preview_mock.assert_called_once()
        self.assertIn("invalid_grant", str(ctx.exception).casefold())
        self.assertTrue(is_canva_auth_error(ctx.exception))

    def test_download_canva_thumbnail_skips_blank_first_export_page(self) -> None:
        import tempfile

        destination = Path(tempfile.mkdtemp()) / "thumb.jpg"

        class FakeClient:
            def export_design_image_urls(self, design_id: str) -> list[str]:
                self.assertEqual(design_id, "DAGa81rbUOw")
                return [
                    "https://cdn.example/page1.jpg",
                    "https://cdn.example/page2.jpg",
                ]

        client = FakeClient()
        client.assertEqual = self.assertEqual

        def fake_download(url: str, dest: Path) -> None:
            if "page1" in url:
                _write_solid_jpeg(dest)
            else:
                _write_noisy_jpeg(dest)

        with patch(
            "catalog_parser.drive_thumbnail._download_http_url",
            side_effect=fake_download,
        ):
            source = download_canva_thumbnail(
                "https://www.canva.com/design/DAGa81rbUOw/view",
                destination,
                canva_client=client,
            )
        self.assertEqual(source, "canva-export")
        self.assertFalse(image_looks_empty(destination))

    def test_image_looks_empty_detects_solid_black(self) -> None:
        import tempfile

        empty = Path(tempfile.mkdtemp()) / "empty.jpg"
        noisy = Path(tempfile.mkdtemp()) / "noisy.jpg"
        _write_solid_jpeg(empty)
        _write_noisy_jpeg(noisy)
        self.assertTrue(image_looks_empty(empty))
        self.assertFalse(image_looks_empty(noisy))

    def test_image_looks_empty_detects_blank_center_cover(self) -> None:
        import tempfile
        from PIL import Image

        path = Path(tempfile.mkdtemp()) / "cover.jpg"
        image = Image.new("RGB", (256, 256), (40, 40, 40))
        for x in range(256):
            for y in range(256):
                if x < 16 or y < 16 or x >= 240 or y >= 240:
                    image.putpixel((x, y), ((x * 3) % 80, (y * 5) % 80, 30))
                else:
                    image.putpixel((x, y), (255, 255, 255))
        image.save(path, "JPEG", quality=90)
        self.assertTrue(image_looks_empty(path))

    def test_image_looks_empty_detects_gray_center_cover(self) -> None:
        import tempfile
        from PIL import Image

        path = Path(tempfile.mkdtemp()) / "gray-cover.jpg"
        image = Image.new("RGB", (256, 256), (54, 54, 54))
        for x in range(256):
            for y in range(256):
                if x < 16 or y < 16 or x >= 240 or y >= 240:
                    image.putpixel((x, y), ((x * 3) % 80, (y * 5) % 80, 30))
        image.save(path, "JPEG", quality=90)
        self.assertTrue(image_looks_empty(path))

    def test_enrich_records_uses_share_preview_when_download_succeeds(
        self,
    ) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value="https://www.canva.com/design/DAGa81rbUOw/view",
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=lambda _url, dest, canva_client=None, canva_web_client=None: (
                    dest.parent.mkdir(parents=True, exist_ok=True),
                    dest.write_bytes(b"share-preview"),
                    "canva-share-preview",
                )[-1],
            ):
                enriched = enrich_records_with_original_video_thumbnails(
                    records,
                    drive_service,
                    None,
                    staging_dir=staging_dir,
                    canva_client=MagicMock(),
                )

        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertIn("_originalThumbnailPath", enriched[0])
        self.assertNotIn("_thumbnailReviewPath", enriched[0])
        self.assertEqual(enriched[0]["ytThumbnailSource"], "canva-share-preview")

    def test_enrich_records_replaces_mismatched_share_preview_with_video_thumbnail(
        self,
    ) -> None:
        import tempfile
        from PIL import Image

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]

        def write_portrait_preview(_url, dest, canva_client=None, canva_web_client=None):
            del canva_client, canva_web_client
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (335, 596), (20, 40, 60)).save(dest, "JPEG", quality=90)
            return "canva-share-preview"

        def write_landscape_thumb(_url, dest):
            Image.new("RGB", (1280, 720), (10, 80, 20)).save(dest, "JPEG", quality=90)
            return dest

        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value="https://www.canva.com/design/DAHKeU3tjc0/view",
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=write_portrait_preview,
            ):
                with patch(
                    "catalog_parser.drive_thumbnail.video_size_from_pkg_folder",
                    return_value=(1920, 1080),
                ):
                    with patch(
                        "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                        side_effect=write_landscape_thumb,
                    ) as platform_mock:
                        enriched = enrich_records_with_original_video_thumbnails(
                            records,
                            drive_service,
                            None,
                            staging_dir=staging_dir,
                            canva_client=MagicMock(),
                        )

        platform_mock.assert_called_once()
        self.assertEqual(enriched[0]["ytThumbnailSource"], "original-platform")
        self.assertIn("_originalThumbnailPath", enriched[0])
        self.assertNotIn("_thumbnailReviewPath", enriched[0])
        with Image.open(enriched[0]["_originalThumbnailPath"]) as image:
            self.assertEqual(image.size, (1280, 720))

    def test_enrich_records_uses_matching_canva_before_original_thumbnail(
        self,
    ) -> None:
        import tempfile
        from PIL import Image

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        landscape = "https://www.canva.com/design/LAND/view"
        portrait = "https://www.canva.com/design/PORT/view"

        def write_preview(url, dest, canva_client=None, canva_web_client=None):
            del canva_client, canva_web_client
            dest.parent.mkdir(parents=True, exist_ok=True)
            size = (1280, 720) if url == landscape else (1080, 1920)
            Image.new("RGB", size, (20, 40, 60)).save(dest, "JPEG", quality=90)
            return "canva-share-preview"

        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_urls",
            return_value=[landscape, portrait],
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=write_preview,
            ) as canva_mock:
                with patch(
                    "catalog_parser.drive_thumbnail.video_size_from_pkg_folder",
                    return_value=(1080, 1920),
                ):
                    with patch(
                        "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                    ) as platform_mock:
                        enriched = enrich_records_with_original_video_thumbnails(
                            records,
                            drive_service,
                            None,
                            staging_dir=staging_dir,
                            canva_client=MagicMock(),
                        )

        self.assertEqual(canva_mock.call_count, 2)
        platform_mock.assert_not_called()
        self.assertEqual(enriched[0]["ytThumbnailSource"], "canva-share-preview")
        with Image.open(enriched[0]["_originalThumbnailPath"]) as image:
            self.assertEqual(image.size, (1080, 1920))

    def test_enrich_measures_the_vertical_export_for_a_reel(self) -> None:
        import tempfile

        records = [
            {
                "ctTitle": "Reel",
                "ctLink": "https://youtu.be/abc",
                "pkgLink": "https://drive.google.com/drive/folders/folder-reel",
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "catalog_parser.drive_thumbnail.read_drive_fields_from_folder",
                return_value={},
            ):
                with patch(
                    "catalog_parser.drive_thumbnail._discover_canva_urls",
                    return_value=[],
                ):
                    with patch(
                        "catalog_parser.drive_thumbnail._try_stage_drive_psd_original",
                        return_value=False,
                    ):
                        with patch(
                            "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                        ):
                            with patch(
                                "catalog_parser.drive_thumbnail._original_thumbnail_matches_video_aspect",
                                return_value=False,
                            ):
                                with patch(
                                    "catalog_parser.drive_thumbnail.video_size_from_pkg_folder",
                                    return_value=(1080, 1920),
                                ) as size_mock:
                                    enrich_records_with_original_video_thumbnails(
                                        records,
                                        MagicMock(),
                                        None,
                                        staging_dir=Path(tmp),
                                        video_type="Reel",
                                    )

        size_mock.assert_called_with(ANY, "folder-reel", video_type="Reel")

    def test_enrich_records_uses_original_when_every_canva_aspect_mismatches(
        self,
    ) -> None:
        import tempfile
        from PIL import Image

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        first = "https://www.canva.com/design/ONE/view"
        second = "https://www.canva.com/design/TWO/view"

        def write_landscape(_url, dest, canva_client=None, canva_web_client=None):
            del canva_client, canva_web_client
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1280, 720), (20, 40, 60)).save(dest, "JPEG", quality=90)
            return "canva-share-preview"

        def write_portrait(_url, dest):
            Image.new("RGB", (1080, 1920), (10, 80, 20)).save(dest, "JPEG", quality=90)
            return dest

        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_urls",
            return_value=[first, second],
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=write_landscape,
            ) as canva_mock:
                with patch(
                    "catalog_parser.drive_thumbnail.video_size_from_pkg_folder",
                    return_value=(1080, 1920),
                ):
                    with patch(
                        "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                        side_effect=write_portrait,
                    ) as platform_mock:
                        enriched = enrich_records_with_original_video_thumbnails(
                            records,
                            drive_service,
                            None,
                            staging_dir=staging_dir,
                            canva_client=MagicMock(),
                        )

        self.assertEqual(canva_mock.call_count, 2)
        platform_mock.assert_called_once()
        self.assertEqual(enriched[0]["ytThumbnailSource"], "original-platform")
        with Image.open(enriched[0]["_originalThumbnailPath"]) as image:
            self.assertEqual(image.size, (1080, 1920))

    def test_enrich_records_queues_manual_canva_placeholder_on_design_access_error(
        self,
    ) -> None:
        import tempfile

        from catalog_parser.canva import CanvaError

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value="https://www.canva.com/design/DAGa81rbUOw/view",
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=CanvaError(
                    'Canva POST /exports failed with HTTP 403: '
                    '{"code":"permission_denied","message":'
                    '"Not allowed to access design with id DAGa81rbUOw"}'
                ),
            ):
                with patch(
                    "catalog_parser.drive_thumbnail.video_size_from_pkg_folder",
                    return_value=(1280, 720),
                ):
                    enriched = enrich_records_with_original_video_thumbnails(
                        records,
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                        canva_client=MagicMock(),
                    )

        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertNotIn("_originalThumbnailPath", enriched[0])
        self.assertIn("_thumbnailReviewPath", enriched[0])
        self.assertEqual(enriched[0]["ytThumbnailSource"], "canva-manual:review-queue")
        review_path = Path(enriched[0]["_thumbnailReviewPath"])
        self.assertTrue(review_path.is_file())
        self.assertGreater(review_path.stat().st_size, 0)

    def test_enrich_records_raises_on_canva_auth_error(self) -> None:
        import tempfile

        from catalog_parser.canva import CanvaError
        from catalog_parser.drive_thumbnail import DriveThumbnailError

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value="https://www.canva.com/design/DAGa81rbUOw/view",
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_canva_thumbnail",
                side_effect=CanvaError(
                    'Canva token exchange failed with HTTP 400: '
                    '{"error":"invalid_grant","error_description":'
                    '"Token lineage has been revoked"}'
                ),
            ):
                with self.assertRaises(DriveThumbnailError):
                    enrich_records_with_original_video_thumbnails(
                        records,
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                        canva_client=MagicMock(),
                    )

    def test_enrich_records_stages_review_queue_without_canva(self) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value=None,
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                side_effect=lambda _url, dest: dest.parent.mkdir(parents=True, exist_ok=True)
                or dest.write_bytes(b"jpg"),
            ):
                with patch(
                    "catalog_parser.drive_thumbnail._original_thumbnail_matches_video_aspect",
                    return_value=True,
                ):
                    enriched = enrich_records_with_original_video_thumbnails(
                        records,
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                    )

        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertNotIn("_originalThumbnailPath", enriched[0])
        self.assertIn("_thumbnailReviewPath", enriched[0])
        self.assertEqual(enriched[0]["ytThumbnailSource"], "original-platform:review-queue")

    def test_enrich_records_skips_review_when_aspect_mismatches(self) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        records = [
            {
                "ctTitle": "Sample",
                "ctLink": "https://youtu.be/abc123",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            }
        ]
        with patch(
            "catalog_parser.drive_thumbnail._discover_canva_url",
            return_value=None,
        ):
            with patch(
                "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
                side_effect=lambda _url, dest: dest.parent.mkdir(parents=True, exist_ok=True)
                or dest.write_bytes(b"jpg"),
            ):
                with patch(
                    "catalog_parser.drive_thumbnail._original_thumbnail_matches_video_aspect",
                    return_value=False,
                ):
                    enriched = enrich_records_with_original_video_thumbnails(
                        records,
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                    )

        self.assertIsNone(enriched[0]["ytThumbnail"])
        self.assertNotIn("_originalThumbnailPath", enriched[0])
        self.assertNotIn("_thumbnailReviewPath", enriched[0])
        self.assertIsNone(enriched[0]["ytThumbnailSource"])

    def test_find_peer_youtube_ct_link_same_drive_folder(self) -> None:
        peers = [
            {
                "ctTitle": "IG copy",
                "ctLink": "https://www.instagram.com/reel/abc/",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            },
            {
                "ctTitle": "YT copy",
                "ctLink": "https://youtu.be/abc123XYZ01",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            },
            {
                "ctTitle": "Other folder",
                "ctLink": "https://youtu.be/other123456",
                "pkgLink": "https://drive.google.com/drive/folders/folder-2",
            },
        ]
        found = find_peer_youtube_ct_link(
            "folder-1",
            peers,
            exclude_ct_link="https://www.instagram.com/reel/abc/",
        )
        self.assertEqual(found, "https://youtu.be/abc123XYZ01")

    def test_enrich_falls_back_to_peer_youtube_when_instagram_fails(self) -> None:
        import tempfile

        drive_service = MagicMock()
        staging_dir = Path(tempfile.mkdtemp())
        ig_record = {
            "ctTitle": "FIFA IG",
            "ctLink": "https://www.instagram.com/reel/igcode/",
            "pkgLink": "https://drive.google.com/drive/folders/folder-1",
        }
        peers = [
            ig_record,
            {
                "ctTitle": "FIFA YT",
                "ctLink": "https://youtu.be/abc123XYZ01",
                "pkgLink": "https://drive.google.com/drive/folders/folder-1",
            },
        ]

        def fake_download(url: str, dest: Path) -> Path:
            if "instagram" in url:
                raise DriveThumbnailError("IG fetch failed")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"jpg")
            return dest

        with patch(
            "catalog_parser.drive_thumbnail.download_original_platform_thumbnail",
            side_effect=fake_download,
        ):
            with patch(
                "catalog_parser.drive_thumbnail._discover_canva_url",
                return_value=None,
            ):
                with patch(
                    "catalog_parser.drive_thumbnail._original_thumbnail_matches_video_aspect",
                    return_value=True,
                ):
                    enriched = enrich_records_with_original_video_thumbnails(
                        [ig_record],
                        drive_service,
                        None,
                        staging_dir=staging_dir,
                        catalog_peers=peers,
                    )

        self.assertIn("_thumbnailReviewPath", enriched[0])
        self.assertNotIn("_originalThumbnailPath", enriched[0])
        self.assertEqual(
            enriched[0]["_originalThumbnailFallbackCtLink"],
            "https://youtu.be/abc123XYZ01",
        )
        self.assertEqual(
            enriched[0]["ytThumbnailSource"],
            "original-platform:review-queue:peer-youtube",
        )

    def test_resolve_canva_design_drive_url_from_folder_docs(self) -> None:
        fields = {
            "Video Folder": "https://drive.google.com/drive/folders/folder123",
            "Original Video": "https://youtu.be/abc123XYZ01",
        }
        with patch(
            "catalog_parser.drive_thumbnail._collect_canva_urls_from_folder_documents",
            return_value=["https://www.canva.com/design/DAGabc/view"],
        ) as collect_mock:
            with patch(
                "catalog_parser.drive_thumbnail._package_video_size",
                return_value=(1080, 1920),
            ):
                with patch(
                    "catalog_parser.drive_thumbnail.select_canva_url",
                    return_value="https://www.canva.com/design/DAGabc/view",
                ) as select_mock:
                    url = resolve_canva_design_drive_url(MagicMock(), fields)

        self.assertEqual(url, "https://www.canva.com/design/DAGabc/view")
        collect_mock.assert_called_once()
        select_mock.assert_called_once_with(
            ["https://www.canva.com/design/DAGabc/view"],
            target_size=(1080, 1920),
            original_video_url="https://youtu.be/abc123XYZ01",
        )

    def test_resolve_canva_design_drive_url_without_folder(self) -> None:
        self.assertIsNone(resolve_canva_design_drive_url(MagicMock(), {}))


if __name__ == "__main__":
    unittest.main()
