from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from catalog_parser.airtable import (
    FIELD_STATUS,
    FIELD_TITLE,
    FIELD_TYPE,
    FIELD_VIDEO_CAPTION_TRANSLATED,
    STATUS_EDITING_DONE,
    STATUS_TODO,
    STATUS_TRANSLATION_DONE,
)
from catalog_parser.parser import TYPE_REEL, TYPE_VIDEO
from catalog_parser.workflow.translation_done_captions import (
    TranslationDoneCaption,
    detect_newly_translation_done_records,
    format_translation_done_captions_email,
    notify_translation_done_captions,
)


class TranslationDoneCaptionsTests(unittest.TestCase):
    def test_detects_moved_and_directly_created_rows(self) -> None:
        previous = [
            {
                "id": "rec_moved",
                "fields": {
                    FIELD_STATUS: STATUS_TODO,
                    FIELD_TYPE: TYPE_REEL,
                    FIELD_TITLE: "Moved",
                },
            },
            {
                "id": "rec_already",
                "fields": {
                    FIELD_STATUS: STATUS_TRANSLATION_DONE,
                    FIELD_TYPE: TYPE_VIDEO,
                    FIELD_TITLE: "Already",
                },
            },
        ]
        current = [
            {
                "id": "rec_moved",
                "fields": {
                    FIELD_STATUS: STATUS_TRANSLATION_DONE,
                    FIELD_TYPE: TYPE_REEL,
                    FIELD_TITLE: "Moved",
                },
            },
            {
                "id": "rec_already",
                "fields": {
                    FIELD_STATUS: STATUS_TRANSLATION_DONE,
                    FIELD_TYPE: TYPE_VIDEO,
                    FIELD_TITLE: "Already",
                },
            },
            {
                "id": "rec_created",
                "fields": {
                    FIELD_STATUS: STATUS_TRANSLATION_DONE,
                    FIELD_TYPE: TYPE_VIDEO,
                    FIELD_TITLE: "Created",
                },
            },
            {
                "id": "rec_editing",
                "fields": {
                    FIELD_STATUS: STATUS_EDITING_DONE,
                    FIELD_TYPE: TYPE_REEL,
                    FIELD_TITLE: "Editing",
                },
            },
        ]
        newly = detect_newly_translation_done_records(previous, current)
        self.assertEqual([row["id"] for row in newly], ["rec_moved", "rec_created"])

    def test_email_includes_original_and_translated_lines(self) -> None:
        subject, body = format_translation_done_captions_email(
            [
                TranslationDoneCaption(
                    record_id="rec1",
                    title="Can Sex be Used to Raise Consciousness?",
                    original_caption="Can Sex\nbe Used\nto Raise\nConsciousness?",
                    translated_caption="Може ли Сексът\nда бъде използван\nЗа Издигане на\nСъзнанието?",
                )
            ]
        )
        self.assertIn("1 video caption(s)", subject)
        self.assertIn("Can Sex be Used to Raise Consciousness?", body)
        self.assertIn("Original: Can Sex", body)
        self.assertIn("be Used", body)
        self.assertIn("Translated: Може ли Сексът", body)
        self.assertIn("да бъде използван", body)

    def test_notify_emails_digest(self) -> None:
        previous = [
            {
                "id": "rec1",
                "fields": {
                    FIELD_STATUS: STATUS_TODO,
                    FIELD_TYPE: TYPE_REEL,
                    FIELD_TITLE: "Moved",
                },
            }
        ]
        current = [
            {
                "id": "rec1",
                "fields": {
                    FIELD_STATUS: STATUS_TRANSLATION_DONE,
                    FIELD_TYPE: TYPE_REEL,
                    FIELD_TITLE: "Moved",
                    FIELD_VIDEO_CAPTION_TRANSLATED: "Превод",
                },
            },
            {
                "id": "rec2",
                "fields": {
                    FIELD_STATUS: STATUS_TRANSLATION_DONE,
                    FIELD_TYPE: TYPE_VIDEO,
                    FIELD_TITLE: "Created",
                    FIELD_VIDEO_CAPTION_TRANSLATED: "Нов\nред",
                },
            },
        ]

        def original_caption_for(fields: dict) -> str:
            title = fields.get(FIELD_TITLE)
            return "Created original" if title == "Created" else "Moved original"

        with patch(
            "catalog_parser.workflow.translation_done_captions.send_translation_done_captions_email",
            return_value=True,
        ) as send_mock:
            result = notify_translation_done_captions(
                project_root=Path("."),
                current_records=current,
                previous_records=previous,
                original_caption_for=original_caption_for,
            )
        self.assertTrue(result.emailed)
        self.assertEqual(result.checked, 2)
        items = send_mock.call_args.args[0]
        self.assertEqual(
            [(item.title, item.original_caption, item.translated_caption) for item in items],
            [
                ("Moved", "Moved original", "Превод"),
                ("Created", "Created original", "Нов\nред"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
