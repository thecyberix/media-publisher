from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from catalog_parser.translation.aligned_subtitles import (
    apply_record_casing_to_cues,
    upload_aligned_bulgarian_srt,
)
from catalog_parser.translation.srt import Cue, parse_srt


EN_CUES = [
    Cue(index=1, start="00:00:01,000", end="00:00:02,000", text="Devotion is a tool."),
]
BG_SRT = """1
00:00:01,000 --> 00:00:02,000
Предаността е мощно средство
"""


class AlignedSubtitleCasingTests(unittest.TestCase):
    def test_reel_and_short_cues_are_uppercased(self) -> None:
        cues = parse_srt(BG_SRT)
        for record_type in ("Reel", "Short"):
            cased = apply_record_casing_to_cues(cues, record_type)
            self.assertEqual(cased[0].text, "ПРЕДАНОСТТА Е МОЩНО СРЕДСТВО")

    def test_video_cues_keep_sentence_case(self) -> None:
        cues = parse_srt(BG_SRT)
        cased = apply_record_casing_to_cues(cues, "Video")
        self.assertEqual(cased[0].text, "Предаността е мощно средство")

    def test_upload_writes_all_caps_reel_srt_before_drive(self) -> None:
        uploaded: dict[str, str] = {}

        class FakeDrive:
            def ensure_folder(self, parent_id: str, name: str) -> MagicMock:
                folder = MagicMock()
                folder.id = "folder1"
                return folder

            def upload_or_update_file(self, parent_id, path, *, name, mime_type):
                uploaded["text"] = Path(path).read_text(encoding="utf-8")
                result = MagicMock()
                result.file.id = "file1"
                return result

        airtable = MagicMock()
        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / "bulgarian.aligned.srt"
            with patch(
                "catalog_parser.translation.aligned_subtitles.ensure_named_folder",
                return_value="subs",
            ):
                upload_aligned_bulgarian_srt(
                    airtable=airtable,
                    record_id="rec1",
                    title="Bhairavi Sadhana",
                    retimed_cues=EN_CUES,
                    bulgarian_srt=BG_SRT,
                    srt_path=srt_path,
                    drive=FakeDrive(),  # type: ignore[arg-type]
                    original_cues=EN_CUES,
                    record_type="Reel",
                )
            written = srt_path.read_text(encoding="utf-8")

        self.assertIn("ПРЕДАНОСТТА Е МОЩНО СРЕДСТВО", written)
        self.assertNotIn("Предаността е мощно средство", written)
        self.assertEqual(uploaded["text"], written)
        airtable.update_record_fields.assert_called_once()


if __name__ == "__main__":
    unittest.main()
