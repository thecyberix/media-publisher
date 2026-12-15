"""Replace English MahaShivRatri end cards during Combined Media generation."""

from __future__ import annotations

import re
from pathlib import Path

from googleapiclient.discovery import Resource
from PIL import Image

from catalog_parser.drive_combine import DriveMediaFile, download_drive_file
from catalog_parser.drive_media import (
    FOLDER_MIME_TYPE,
    list_folder_children,
    resolve_drive_item,
)
from catalog_parser.save_soil import (
    EndCardOverlay,
    VideoOrientation,
    detect_ending_card,
    orientation_for_video_type,
    overlay_save_soil_end_card,
)
from media_publisher.sources.drive_layout import (
    FOLDER_IMAGES,
    resolve_save_soil_folder_id,
)
from media_publisher.video_duration import probe_local_video_size

MAHA_SHIVARATRI_REEL_STEM = "mahashivaratrireel"
MAHA_SHIVARATRI_VIDEO_STEM = "mahashivaratri" + "video"
_STEM_RE = re.compile(r"[^a-z0-9]+")


def _normalize_stem(name: str) -> str:
    return _STEM_RE.sub("", Path(name).stem.casefold())


def maha_shivaratri_image_kind(name: str) -> VideoOrientation | None:
    """Return orientation encoded by MahaShivaRatriReel / MahaShivaRatriVideo."""
    stem = _normalize_stem(name)
    if stem == MAHA_SHIVARATRI_REEL_STEM or stem.startswith(MAHA_SHIVARATRI_REEL_STEM):
        return "vertical"
    if stem == MAHA_SHIVARATRI_VIDEO_STEM or stem.startswith(MAHA_SHIVARATRI_VIDEO_STEM):
        return "horizontal"
    return None


def pick_maha_shivaratri_image(
    images: list[DriveMediaFile],
    *,
    orientation: VideoOrientation,
) -> DriveMediaFile | None:
    matching = [
        image for image in images if maha_shivaratri_image_kind(image.name) == orientation
    ]
    if not matching:
        return None
    return sorted(matching, key=lambda item: item.name.casefold())[0]


def _drive_image(item: dict, *, parent_id: str) -> DriveMediaFile | None:
    file_id = item.get("id")
    name = item.get("name")
    mime_type = item.get("mimeType")
    if not isinstance(file_id, str) or not file_id:
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(mime_type, str) or not mime_type.startswith("image/"):
        return None
    return DriveMediaFile(
        id=file_id,
        name=name,
        mime_type=mime_type,
        parent_id=parent_id,
    )


def _orientation_from_video_file(video_path: Path) -> VideoOrientation | None:
    size = probe_local_video_size(video_path)
    if size is None:
        return None
    width, height = size
    if width > height:
        return "horizontal"
    if height > width:
        return "vertical"
    return None


def list_maha_shivaratri_images(
    drive_service: Resource,
    folder_id: str,
) -> list[DriveMediaFile]:
    images: list[DriveMediaFile] = []
    for item in list_folder_children(drive_service, folder_id):
        resolved = resolve_drive_item(drive_service, item)
        mime_type = resolved.get("mimeType")
        if not isinstance(mime_type, str) or mime_type == FOLDER_MIME_TYPE:
            continue
        if not mime_type.startswith("image/"):
            continue
        media = _drive_image(resolved, parent_id=folder_id)
        if media is not None and maha_shivaratri_image_kind(media.name) is not None:
            images.append(media)
    return images


def find_maha_shivaratri_image(
    drive_service: Resource,
    *,
    orientation: VideoOrientation,
    folder_id: str | None = None,
) -> DriveMediaFile | None:
    target_folder = folder_id or resolve_save_soil_folder_id(drive_service)
    images = list_maha_shivaratri_images(drive_service, target_folder)
    return pick_maha_shivaratri_image(images, orientation=orientation)


def _samples(pixels, left: int, top: int, right: int, bottom: int):
    step_x = max(1, (right - left) // 24)
    step_y = max(1, (bottom - top) // 16)
    for y in range(top, bottom, step_y):
        for x in range(left, right, step_x):
            yield pixels[x, y]


def _mean(pixels, left: int, top: int, right: int, bottom: int) -> tuple[float, float, float]:
    samples = list(_samples(pixels, left, top, right, bottom))
    if not samples:
        return 0.0, 0.0, 0.0
    count = len(samples)
    return (
        sum(pixel[0] for pixel in samples) / count,
        sum(pixel[1] for pixel in samples) / count,
        sum(pixel[2] for pixel in samples) / count,
    )


def _fraction(pixels, left: int, top: int, right: int, bottom: int, match) -> float:
    samples = list(_samples(pixels, left, top, right, bottom))
    if not samples:
        return 0.0
    return sum(1 for pixel in samples if match(pixel)) / len(samples)


def _is_white(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red > 180 and green > 180 and blue > 180


def _is_dark(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red < 45 and green < 45 and blue < 55


def frame_looks_like_maha_shivaratri(image_path: Path) -> bool:
    """True for the portrait MahaShivRatri night card.

    The English card and the Bulgarian still share a deep-blue sky, a white
    title across the middle, and a near-black lower half. A bright sky, a
    talking-head frame, and the yellow Sadhguru App card do not.
    """
    try:
        with Image.open(image_path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            if width < 8 or height < 8 or height <= width:
                return False
            pixels = rgb.load()
    except OSError:
        return False

    sky_top = max(1, int(height * 0.16))
    red, green, blue = _mean(pixels, 0, 0, width, sky_top)
    if blue < 80 or blue < red + 45 or blue < green + 40:
        return False
    if (red + green + blue) / 3 > 130:
        return False

    title_top = int(height * 0.42)
    title_bottom = max(title_top + 1, int(height * 0.58))
    title_left = int(width * 0.08)
    title_right = max(title_left + 1, int(width * 0.92))
    if _fraction(pixels, title_left, title_top, title_right, title_bottom, _is_white) < 0.05:
        return False

    lower_top = int(height * 0.58)
    lower_bottom = max(lower_top + 1, int(height * 0.88))
    lower_left = int(width * 0.12)
    lower_right = max(lower_left + 1, int(width * 0.88))
    if _fraction(pixels, lower_left, lower_top, lower_right, lower_bottom, _is_dark) < 0.70:
        return False

    foot_top = int(height * 0.90)
    if _fraction(pixels, 0, foot_top, width, height, _is_dark) < 0.75:
        return False
    return True


def maha_shivaratri_end_card_if_present(
    drive_service: Resource,
    video_path: Path,
    *,
    work_dir: Path,
    ffmpeg_path: str | None = None,
    video_type: str | None = None,
    reference_path: Path | None = None,
) -> EndCardOverlay:
    """Overlay the translated MahaShivRatri still when the video ends on that card.

    Detection uses ``reference_path`` when a package REF video is available,
    because the mixed file often has that card removed. The still is placed on
    ``video_path``. Missing image / no end card leaves ``video_path`` unchanged.
    ``detected`` is true when the card is found, even if the translated still
    is missing. Overlay ffmpeg failures raise so Combined Media generation
    does not silently keep English.
    """
    if not video_path.is_file():
        return EndCardOverlay(video_path, False)

    detect_on = (
        reference_path
        if reference_path is not None and reference_path.is_file()
        else video_path
    )
    start = detect_ending_card(
        detect_on,
        frame_looks_like_maha_shivaratri,
        ffmpeg_path=ffmpeg_path,
        work_dir=work_dir,
        temp_prefix="maha-shivaratri-",
    )
    if start is None:
        return EndCardOverlay(video_path, False)

    orientation = orientation_for_video_type(video_type) or _orientation_from_video_file(
        video_path
    )
    if orientation is None:
        print(
            "MahaShivRatri end card found, but video orientation is unknown; "
            "leaving English card"
        )
        return EndCardOverlay(video_path, True)

    try:
        image = find_maha_shivaratri_image(drive_service, orientation=orientation)
    except Exception as exc:
        print(f"MahaShivRatri image lookup failed: {exc}")
        return EndCardOverlay(video_path, True)
    if image is None:
        needed = (
            "MahaShivaRatriVideo.jpg"
            if orientation == "horizontal"
            else "MahaShivaRatriReel.jpeg"
        )
        print(
            "MahaShivRatri end card found, but no translated image "
            f"(need {needed}) in Overrides/{FOLDER_IMAGES!r}"
        )
        return EndCardOverlay(video_path, True)

    image_path = download_drive_file(
        drive_service,
        image.id,
        work_dir / image.name,
    )
    replaced = work_dir / f"{video_path.stem}.maha-shivaratri{video_path.suffix}"
    overlay_save_soil_end_card(
        video_path,
        image_path,
        start,
        replaced,
        ffmpeg_path=ffmpeg_path,
    )
    video_path.unlink()
    replaced.replace(video_path)
    print(
        f"Replaced MahaShivRatri end card from {start:.2f}s using {image.name!r} "
        f"({orientation}, detected on {detect_on.name})"
    )
    return EndCardOverlay(video_path, True)
