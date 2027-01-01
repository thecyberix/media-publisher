from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from catalog_parser.playlists import PlaylistConfig
from media_publisher.ekadashi import EkadashiEntry
from media_publisher.ekadashi_pipeline import (
    load_publish_state,
    pending_platforms,
    publish_ekadashi_to_youtube,
    run_ekadashi_publish,
)
from media_publisher.post_templates import (
    build_ekadashi_youtube_title,
    is_published_youtube_quote,
)


def _entry() -> EkadashiEntry:
    return EkadashiEntry(
        year=2026,
        month=10,
        day=22,
        name="Ekadashi",
        caption="Пост на Екадаши. #Екадаши",
        page_number=4,
    )


class EkadashiPublishTests(unittest.TestCase):
    def test_quiet_day_does_not_publish(self) -> None:
        with patch(
            "media_publisher.ekadashi_pipeline.publish_local_quote_to_facebook"
        ) as facebook:
            code = run_ekadashi_publish(
                project_root=Path("."),
                publish_timezone="Europe/Sofia",
                canva_client=MagicMock(),
                page_id="page",
                instagram_account_id="ig",
                access_token="token",
                today=date(2026, 10, 20),
                entries=(_entry(),),
                print_line=lambda _message: None,
            )
        self.assertEqual(code, 0)
        facebook.assert_not_called()

    def test_due_post_is_published_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            image = root / "page.jpg"
            image.write_bytes(b"jpg")
            state_path = root / "state.json"
            design = MagicMock(design_id="design", is_fallback=False, title="Ekadashi 2026")
            with (
                patch(
                    "media_publisher.ekadashi_pipeline.remember_facebook_prompt_post",
                ) as facebook_watch,
                patch(
                    "media_publisher.ekadashi_pipeline.resolve_canva_ekadashi_folder",
                    return_value=MagicMock(id="FAHEkadashi"),
                ) as resolve_folder,
            ):
                with patch(
                    "media_publisher.ekadashi_pipeline.find_ekadashi_design",
                    return_value=design,
                ) as find_design:
                    with patch(
                        "media_publisher.ekadashi_pipeline.export_ekadashi_page",
                        return_value=image,
                    ) as export:
                        with patch(
                            "media_publisher.ekadashi_pipeline.publish_local_quote_to_facebook",
                            return_value="https://facebook.example/1",
                        ) as facebook:
                            with patch(
                                "media_publisher.ekadashi_pipeline.publish_local_quote_to_instagram",
                                return_value="ig-media-1",
                            ) as instagram:
                                with patch(
                                    "media_publisher.ekadashi_pipeline.publish_ekadashi_instagram_comment",
                                ) as instagram_comment:
                                    with patch(
                                        "media_publisher.ekadashi_pipeline.publish_ekadashi_to_youtube",
                                        return_value="https://youtube.example/1",
                                    ) as youtube:
                                        code = run_ekadashi_publish(
                                            project_root=root,
                                            publish_timezone="Europe/Sofia",
                                            canva_client=MagicMock(),
                                            page_id="page",
                                            instagram_account_id="ig",
                                            access_token="token",
                                            youtube_client_secrets=root / "client.json",
                                            youtube_token=root / "token.json",
                                            today=date(2026, 10, 21),
                                            entries=(_entry(),),
                                            state_path=state_path,
                                            canva_url="https://www.canva.com/folder/parent",
                                            print_line=lambda _message: None,
                                        )
                                        again = run_ekadashi_publish(
                                            project_root=root,
                                            publish_timezone="Europe/Sofia",
                                            canva_client=MagicMock(),
                                            page_id="page",
                                            instagram_account_id="ig",
                                            access_token="token",
                                            youtube_client_secrets=root / "client.json",
                                            youtube_token=root / "token.json",
                                            today=date(2026, 10, 21),
                                            entries=(_entry(),),
                                            state_path=state_path,
                                            canva_url="https://www.canva.com/folder/parent",
                                            print_line=lambda _message: None,
                                        )

            resolve_folder.assert_called_once()
            facebook_watch.assert_called_once()
            self.assertEqual(
                facebook_watch.call_args.args[0],
                root / "data" / "facebook_comment_responses.json",
            )
            self.assertEqual(facebook_watch.call_args.kwargs["post_id"], "https://facebook.example/1")
            self.assertEqual(facebook_watch.call_args.kwargs["end_cards"], ["ekadashi"])
            self.assertIn("Календар", facebook_watch.call_args.kwargs["comments"][0])
            instagram_comment.assert_called_once()
            self.assertEqual(instagram_comment.call_args.args[1], "ig-media-1")
            self.assertEqual(
                instagram_comment.call_args.kwargs["state_path"],
                root / "data" / "instagram_comment_responses.json",
            )
            self.assertEqual(
                find_design.call_args.kwargs["folder_id"],
                "FAHEkadashi",
            )
            self.assertEqual(code, 0)
            self.assertEqual(again, 0)
            export.assert_called_once()
            facebook.assert_called_once()
            instagram.assert_called_once()
            youtube.assert_called_once()
            state = load_publish_state(state_path)
            self.assertEqual(
                pending_platforms(
                    state, "2026-10-22", ("facebook", "instagram", "youtube")
                ),
                [],
            )
            self.assertEqual(
                state["2026-10-22"]["platforms"]["facebook"]["permalink"],
                "https://facebook.example/1",
            )

    def test_dry_run_does_not_export_or_post(self) -> None:
        with patch(
            "media_publisher.ekadashi_pipeline.find_ekadashi_design"
        ) as design:
            with patch(
                "media_publisher.ekadashi_pipeline.publish_local_quote_to_facebook"
            ) as facebook:
                code = run_ekadashi_publish(
                    project_root=Path("."),
                    publish_timezone="Europe/Sofia",
                    canva_client=MagicMock(),
                    page_id="page",
                    instagram_account_id="ig",
                    access_token="token",
                    today=date(2026, 10, 21),
                    entries=(_entry(),),
                    dry_run=True,
                    print_line=lambda _message: None,
                )
        self.assertEqual(code, 0)
        design.assert_not_called()
        facebook.assert_not_called()

    def test_due_day_exports_from_the_year_design_when_counts_differ(self) -> None:
        ics = "\n".join(
            [
                "BEGIN:VCALENDAR",
                *[
                    "\n".join(
                        [
                            "BEGIN:VEVENT",
                            f"DTSTART;VALUE=DATE:2027{month:02d}{day:02d}",
                            "SUMMARY:Ekadashi",
                            "END:VEVENT",
                        ]
                    )
                    for month, day in (
                        (1, 3),
                        (1, 18),
                        (2, 2),
                        (2, 17),
                        (3, 3),
                        (3, 18),
                        (4, 2),
                        (4, 16),
                        (5, 2),
                        (5, 16),
                        (5, 31),
                        (6, 14),
                        (6, 30),
                        (7, 14),
                        (7, 29),
                        (8, 12),
                        (8, 28),
                        (9, 11),
                        (9, 26),
                        (10, 11),
                        (10, 25),
                        (11, 9),
                        (11, 24),
                        (12, 9),
                        (12, 23),
                    )
                ],
                "END:VCALENDAR",
            ]
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            image = root / "page.jpg"
            image.write_bytes(b"jpg")
            design = MagicMock(
                design_id="d27",
                is_fallback=False,
                title="Ekadashi 2027",
            )
            with (
                patch(
                    "media_publisher.ekadashi_pipeline.resolve_canva_ekadashi_folder",
                    return_value=MagicMock(id="FAHEkadashi"),
                ),
                patch(
                    "media_publisher.ekadashi_pipeline.find_ekadashi_design",
                    return_value=design,
                ) as find_design,
                patch(
                    "media_publisher.ekadashi_pipeline.export_ekadashi_page",
                    return_value=image,
                ) as export,
                patch(
                    "media_publisher.ekadashi_pipeline.publish_local_quote_to_facebook",
                    return_value="https://facebook.example/1",
                ),
                patch(
                    "media_publisher.ekadashi_pipeline.remember_facebook_prompt_post",
                ),
                patch(
                    "media_publisher.ekadashi_pipeline.publish_local_quote_to_instagram",
                    return_value="ig-media-1",
                ),
                patch(
                    "media_publisher.ekadashi_pipeline.publish_ekadashi_instagram_comment",
                ),
                patch(
                    "media_publisher.ekadashi_pipeline.publish_ekadashi_to_youtube",
                    return_value="https://youtube.example/1",
                ),
            ):
                quiet = run_ekadashi_publish(
                    project_root=root,
                    publish_timezone="Europe/Sofia",
                    canva_client=MagicMock(),
                    page_id="page",
                    instagram_account_id="ig",
                    access_token="token",
                    today=date(2027, 1, 1),
                    ics_text=ics,
                    platforms=("facebook",),
                    print_line=lambda _message: None,
                )
                due = run_ekadashi_publish(
                    project_root=root,
                    publish_timezone="Europe/Sofia",
                    canva_client=MagicMock(),
                    page_id="page",
                    instagram_account_id="ig",
                    access_token="token",
                    today=date(2027, 1, 2),
                    ics_text=ics,
                    state_path=root / "state.json",
                    platforms=("facebook",),
                    print_line=lambda _message: None,
                )
        self.assertEqual(quiet, 0)
        self.assertEqual(due, 0)
        find_design.assert_called_once()
        self.assertEqual(find_design.call_args.kwargs["year"], 2027)
        export.assert_called_once()
        self.assertEqual(export.call_args.kwargs["design_id"], "d27")
        self.assertEqual(export.call_args.kwargs["page_number"], 1)

    def test_youtube_uses_the_quote_video_and_ekadashi_playlist(self) -> None:
        caption = "Утре си вземете почивка от храната. #Екадаши"
        title = build_ekadashi_youtube_title(caption)
        self.assertTrue(title.endswith("#Екадаши"))
        self.assertNotIn("#Садгуру", title)
        self.assertFalse(is_published_youtube_quote(title, caption))
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            image = root / "still.jpg"
            video = root / "still.mp4"
            image.write_bytes(b"jpg")
            video.write_bytes(b"mp4")
            secrets = root / "client.json"
            token = root / "token.json"
            secrets.write_text("{}", encoding="utf-8")
            token.write_text("{}", encoding="utf-8")
            with patch(
                "media_publisher.ekadashi_pipeline.ensure_quote_video",
                return_value=video,
            ) as ensure:
                with patch(
                    "media_publisher.ekadashi_pipeline.publish_to_youtube",
                    return_value="vid123",
                ) as publish:
                    url = publish_ekadashi_to_youtube(
                        image_path=image,
                        caption=caption,
                        client_secrets_path=secrets,
                        token_path=token,
                        expected_channel_handle="@channel",
                        work_dir=root,
                    )
        self.assertEqual(url, "https://www.youtube.com/watch?v=vid123")
        ensure.assert_called_once()
        self.assertIsNone(ensure.call_args.kwargs.get("duration_seconds"))
        self.assertEqual(publish.call_args.kwargs["quote_playlist_title"], "Екадаши")
        self.assertIsNone(publish.call_args.kwargs.get("daily_playlist_id"))
        job = publish.call_args.args[0]
        self.assertEqual(job.video_format, "short_form")
        self.assertEqual(job.content_kind, "image")
        self.assertEqual(job.title, title)

    def test_youtube_publishes_when_no_ekadashi_playlist_is_configured(self) -> None:
        caption = "Утре си вземете почивка от храната. #Екадаши"
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            image = root / "still.jpg"
            video = root / "still.mp4"
            image.write_bytes(b"jpg")
            video.write_bytes(b"mp4")
            secrets = root / "client.json"
            token = root / "token.json"
            secrets.write_text("{}", encoding="utf-8")
            token.write_text("{}", encoding="utf-8")
            with patch(
                "media_publisher.ekadashi_pipeline.ensure_quote_video",
                return_value=video,
            ), patch(
                "media_publisher.ekadashi_pipeline.load_playlist_config",
                return_value=PlaylistConfig(rules=(), ekadashi_playlist=None),
            ), patch(
                "media_publisher.ekadashi_pipeline.publish_to_youtube",
                return_value="vid123",
            ) as publish:
                url = publish_ekadashi_to_youtube(
                    image_path=image,
                    caption=caption,
                    client_secrets_path=secrets,
                    token_path=token,
                    expected_channel_handle="@channel",
                    work_dir=root,
                )
        self.assertEqual(url, "https://www.youtube.com/watch?v=vid123")
        self.assertIsNone(publish.call_args.kwargs["quote_playlist_title"])
