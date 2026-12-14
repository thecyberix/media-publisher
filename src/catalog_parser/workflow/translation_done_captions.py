"""Email original and translated captions when videos enter Translation done."""
from __future__ import annotations

import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from catalog_parser.airtable import (
    FIELD_ORIGINAL_VIDEO_THUMBNAIL,
    FIELD_STATUS,
    FIELD_TITLE,
    FIELD_TYPE,
    FIELD_VIDEO_CAPTION_TRANSLATED,
    STATUS_TRANSLATION_DONE,
)
from catalog_parser.parser import TYPE_REEL, TYPE_VIDEO
from catalog_parser.workflow.table_cache import DEFAULT_BACKUP_DIR, TableCache


def _field_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    text = value.strip()
    return text or None


@dataclass(frozen=True)
class TranslationDoneCaption:
    record_id: str
    title: str
    original_caption: str | None
    translated_caption: str | None


@dataclass(frozen=True)
class TranslationDoneCaptionNotifyResult:
    checked: int
    emailed: bool
    message: str


def is_translation_done_status(value: Any) -> bool:
    return _field_text(value) == STATUS_TRANSLATION_DONE


def detect_newly_translation_done_records(
    previous_records: list[dict[str, Any]],
    current_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return videos that entered Translation done since the previous snapshot.

    A video counts when its status changed to Translation done, and when it was
    created already in that status.
    """
    previous_by_id = {
        record_id: record
        for record in previous_records
        if isinstance((record_id := record.get("id")), str)
    }
    newly_done: list[dict[str, Any]] = []
    for current in current_records:
        record_id = current.get("id")
        fields = current.get("fields")
        if not isinstance(record_id, str) or not isinstance(fields, dict):
            continue
        if fields.get(FIELD_TYPE) not in {TYPE_VIDEO, TYPE_REEL}:
            continue
        if not is_translation_done_status(fields.get(FIELD_STATUS)):
            continue
        previous = previous_by_id.get(record_id)
        previous_fields = previous.get("fields") if isinstance(previous, dict) else None
        if not isinstance(previous_fields, dict):
            previous_fields = {}
        if is_translation_done_status(previous_fields.get(FIELD_STATUS)):
            continue
        newly_done.append(current)
    return newly_done


def _labeled_caption_lines(label: str, caption: str | None) -> list[str]:
    prefix = f"   {label}: "
    parts = [part.strip() for part in (caption or "").splitlines() if part.strip()]
    if not parts:
        return [f"{prefix}(none)"]
    pad = " " * len(prefix)
    lines = [f"{prefix}{parts[0]}"]
    lines.extend(f"{pad}{part}" for part in parts[1:])
    return lines


def format_translation_done_captions_email(
    items: list[TranslationDoneCaption],
) -> tuple[str, str]:
    count = len(items)
    subject = f"Translation done — {count} video caption(s)"
    lines = [
        "These videos were moved to Translation done, or created directly in that status.",
        "Each entry shows the original caption and the translated caption.",
        "",
        f"Count: {count}",
        "",
    ]
    for index, item in enumerate(items, start=1):
        lines.append(f"{index}. {item.title}")
        lines.extend(_labeled_caption_lines("Original", item.original_caption))
        lines.extend(_labeled_caption_lines("Translated", item.translated_caption))
        lines.append("")
    return subject, "\n".join(lines).rstrip() + "\n"


def send_translation_done_captions_email(
    items: list[TranslationDoneCaption],
) -> bool:
    if not items:
        return False

    scripts_dir = Path(__file__).resolve().parents[3] / "scripts" / "catalog"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    from send_notification_email import send_email

    smtp_user = os.getenv("GMAIL_SMTP_USER", "").strip()
    smtp_password = os.getenv("GMAIL_SMTP_APP_PASSWORD", "").strip()
    notify_email = os.getenv("NOTIFY_EMAIL", "").strip()
    if not smtp_user or not smtp_password or not notify_email:
        return False

    subject, body = format_translation_done_captions_email(items)
    send_email(
        smtp_user=smtp_user,
        smtp_password=smtp_password,
        to_address=notify_email,
        subject=subject,
        body=body,
    )
    return True


def _thumbnail_url(fields: dict[str, Any]) -> str | None:
    attachments = fields.get(FIELD_ORIGINAL_VIDEO_THUMBNAIL)
    if not isinstance(attachments, list):
        return None
    for item in attachments:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    return None


def original_caption_from_thumbnail(fields: dict[str, Any]) -> str | None:
    """Read the English caption from the Original Video Thumbnail."""
    from catalog_parser.translation.rag_translate import (
        _guess_image_media_type,
        chat_config_from_env,
        extract_caption_lines_from_image,
        translation_api_key_configured,
        translation_provider_disabled,
    )

    if translation_provider_disabled() or not translation_api_key_configured():
        return None
    url = _thumbnail_url(fields)
    if url is None:
        return None
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "media-publisher/1.0"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    if not raw:
        return None
    lines = extract_caption_lines_from_image(
        raw,
        chat_config_from_env(),
        media_type=_guess_image_media_type(None, raw),
    )
    text = "\n".join(line.strip() for line in lines if line and line.strip())
    return text or None


def _caption_items(
    records: list[dict[str, Any]],
    *,
    original_caption_for: Callable[[dict[str, Any]], str | None],
    log: Callable[[str], None],
) -> list[TranslationDoneCaption]:
    items: list[TranslationDoneCaption] = []
    for record in records:
        fields = record.get("fields")
        record_id = record.get("id")
        if not isinstance(fields, dict) or not isinstance(record_id, str):
            continue
        title = _field_text(fields.get(FIELD_TITLE)) or record_id
        try:
            original = original_caption_for(fields)
        except Exception as exc:
            log(f"  -> original caption unreadable for {title!r}: {exc}")
            original = None
        items.append(
            TranslationDoneCaption(
                record_id=record_id,
                title=title,
                original_caption=_field_text(original),
                translated_caption=_field_text(fields.get(FIELD_VIDEO_CAPTION_TRANSLATED)),
            )
        )
    return items


def notify_translation_done_captions(
    *,
    project_root: Path,
    current_records: list[dict[str, Any]],
    dry_run: bool = False,
    log: Callable[[str], None] = print,
    previous_records: list[dict[str, Any]] | None = None,
    original_caption_for: Callable[[dict[str, Any]], str | None] | None = None,
) -> TranslationDoneCaptionNotifyResult:
    """Email original and translated captions for videos newly in Translation done."""
    if previous_records is None:
        previous_path = project_root / DEFAULT_BACKUP_DIR / "airtable-previous.json"
        if not previous_path.is_file():
            return TranslationDoneCaptionNotifyResult(
                checked=0,
                emailed=False,
                message="No previous Airtable backup; skipped Translation-done caption notify",
            )
        try:
            previous_records = TableCache.from_backup_file(previous_path).records
        except ValueError as exc:
            return TranslationDoneCaptionNotifyResult(
                checked=0,
                emailed=False,
                message=f"Could not load previous Airtable backup: {exc}",
            )

    newly_done = detect_newly_translation_done_records(previous_records, current_records)
    if not newly_done:
        return TranslationDoneCaptionNotifyResult(
            checked=0,
            emailed=False,
            message="No videos newly in Translation done",
        )

    log(f"Translation-done captions: {len(newly_done)} video(s)")
    reader = original_caption_for or original_caption_from_thumbnail
    items = _caption_items(newly_done, original_caption_for=reader, log=log)
    if dry_run:
        return TranslationDoneCaptionNotifyResult(
            checked=len(newly_done),
            emailed=False,
            message=(
                f"Would email captions for {len(items)} Translation-done video(s) (dry-run)"
            ),
        )

    sent = send_translation_done_captions_email(items)
    if sent:
        return TranslationDoneCaptionNotifyResult(
            checked=len(newly_done),
            emailed=True,
            message=f"Emailed captions for {len(items)} Translation-done video(s)",
        )
    return TranslationDoneCaptionNotifyResult(
        checked=len(newly_done),
        emailed=False,
        message=(
            f"Found {len(items)} Translation-done video(s), "
            "but email was not sent (check GMAIL_SMTP_* / NOTIFY_EMAIL)"
        ),
    )
