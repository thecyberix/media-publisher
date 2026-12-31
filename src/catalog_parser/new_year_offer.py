"""Replace English NewYearOffer end cards during Combined Media generation."""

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
    extend_to_end_card_lead_in,
    orientation_for_video_type,
    overlay_save_soil_end_card,
)
from media_publisher.sources.drive_layout import (
    FOLDER_IMAGES,
    resolve_save_soil_folder_id,
)
from media_publisher.video_duration import probe_local_video_size

NEW_YEAR_OFFER_REEL_STEM = "newyearofferreel"
NEW_YEAR_OFFER_VIDEO_STEM = "newyearoffervideo"
_STEM_RE = re.compile(r"[^a-z0-9]+")
_LEAD_IN_LOOKBACK_SECONDS = 3.0


def _normalize_stem(name: str) -> str:
    return _STEM_RE.sub("", Path(name).stem.casefold())


def new_year_offer_image_kind(name: str) -> VideoOrientation | None:
    """Return orientation encoded by NewYearOfferReel / NewYearOfferVideo."""
    stem = _normalize_stem(name)
    if stem == NEW_YEAR_OFFER_REEL_STEM or stem.startswith(NEW_YEAR_OFFER_REEL_STEM):
        return "vertical"
    if stem == NEW_YEAR_OFFER_VIDEO_STEM or stem.startswith(NEW_YEAR_OFFER_VIDEO_STEM):
        return "horizontal"
    return None


def pick_new_year_offer_image(
    images: list[DriveMediaFile],
    *,
    orientation: VideoOrientation,
) -> DriveMediaFile | None:
    matching = [
        image for image in images if new_year_offer_image_kind(image.name) == orientation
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


def list_new_year_offer_images(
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
        if media is not None and new_year_offer_image_kind(media.name) is not None:
            images.append(media)
    return images


def find_new_year_offer_image(
    drive_service: Resource,
    *,
    orientation: VideoOrientation,
    folder_id: str | None = None,
) -> DriveMediaFile | None:
    target_folder = folder_id or resolve_save_soil_folder_id(drive_service)
    images = list_new_year_offer_images(drive_service, target_folder)
    return pick_new_year_offer_image(images, orientation=orientation)


def _samples(pixels, left: int, top: int, right: int, bottom: int):
    step_x = max(1, (right - left) // 48)
    step_y = max(1, (bottom - top) // 32)
    for y in range(top, bottom, step_y):
        for x in range(left, right, step_x):
            yield pixels[x, y]


def _fraction(pixels, left: int, top: int, right: int, bottom: int, match) -> float:
    if right <= left or bottom <= top:
        return 0.0
    samples = list(_samples(pixels, left, top, right, bottom))
    if not samples:
        return 0.0
    return sum(1 for pixel in samples if match(pixel)) / len(samples)


def _mean_brightness(pixels, left: int, top: int, right: int, bottom: int) -> float:
    if right <= left or bottom <= top:
        return 0.0
    samples = list(_samples(pixels, left, top, right, bottom))
    if not samples:
        return 0.0
    return sum((pixel[0] + pixel[1] + pixel[2]) / 3 for pixel in samples) / len(samples)


def _is_dark(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red < 55 and green < 55 and blue < 70


def _is_orange(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red > 120 and red > blue + 45 and red > green * 1.35 and green > 35


def _is_white(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red > 150 and green > 150 and blue > 140


def _is_warm(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red > 70 and red > blue + 15 and red > green * 0.95


def _is_dim_orange(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red > 28 and red > blue + 12 and red > green * 1.45 and green > 8


def _is_dim_white(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return (
        red > 28
        and green > 28
        and blue > 24
        and abs(red - green) < 35
        and abs(green - blue) < 45
    )


def _is_dim_warm(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return red > 20 and red > blue + 5 and red > green * 0.88 and green > 8


def _portrait_regions(width: int, height: int) -> tuple[int, int, int, int]:
    return (
        int(width * 0.48),
        int(height * 0.08),
        max(int(width * 0.48) + 1, int(width * 0.98)),
        max(int(height * 0.08) + 1, int(height * 0.98)),
    )


def frame_looks_like_new_year_offer(image_path: Path) -> bool:
    """True for the finished New Year Offer card.

    Both orientations share the dark background, bright orange script and
    white type, plus the warm Sadhguru portrait on the lower half of a reel
    or the right half of a landscape card. Other dark cards do not have all
    of these fields.
    """
    try:
        with Image.open(image_path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            if width < 8 or height < 8:
                return False
            pixels = rgb.load()
    except OSError:
        return False

    if height > width:
        dark_top = _fraction(
            pixels, 0, 0, width, max(1, height // 2), _is_dark
        )
        dark_all = _fraction(pixels, 0, 0, width, height, _is_dark)
        orange_mid = _fraction(
            pixels,
            int(width * 0.05),
            int(height * 0.25),
            max(int(width * 0.05) + 1, int(width * 0.95)),
            max(int(height * 0.25) + 1, int(height * 0.50)),
            _is_orange,
        )
        white_top = _fraction(
            pixels,
            int(width * 0.10),
            int(height * 0.05),
            max(int(width * 0.10) + 1, int(width * 0.90)),
            max(int(height * 0.05) + 1, int(height * 0.32)),
            _is_white,
        )
        low_left = int(width * 0.15)
        low_top = int(height * 0.55)
        low_right = max(low_left + 1, int(width * 0.85))
        low_bottom = max(low_top + 1, int(height * 0.95))
        warm_low = _fraction(
            pixels, low_left, low_top, low_right, low_bottom, _is_warm
        )
        bright_low = _mean_brightness(
            pixels, low_left, low_top, low_right, low_bottom
        )
        return (
            dark_top >= 0.70
            and dark_all >= 0.50
            and orange_mid >= 0.018
            and white_top >= 0.010
            and warm_low >= 0.35
            and bright_low >= 60
        )

    dark_all = _fraction(pixels, 0, 0, width, height, _is_dark)
    dark_left = _fraction(
        pixels, 0, 0, max(1, width // 2), height, _is_dark
    )
    orange_left = _fraction(
        pixels,
        int(width * 0.04),
        int(height * 0.30),
        max(int(width * 0.04) + 1, int(width * 0.52)),
        max(int(height * 0.30) + 1, int(height * 0.55)),
        _is_orange,
    )
    white_left = _fraction(
        pixels,
        int(width * 0.05),
        int(height * 0.08),
        max(int(width * 0.05) + 1, int(width * 0.50)),
        max(int(height * 0.08) + 1, int(height * 0.32)),
        _is_white,
    )
    right_left, right_top, right_right, right_bottom = _portrait_regions(width, height)
    warm_right = _fraction(
        pixels, right_left, right_top, right_right, right_bottom, _is_warm
    )
    bright_right = _mean_brightness(
        pixels, right_left, right_top, right_right, right_bottom
    )
    return (
        dark_all >= 0.35
        and dark_left >= 0.45
        and orange_left >= 0.020
        and white_left >= 0.008
        and warm_right >= 0.25
        and bright_right >= 50
    )


def frame_looks_like_new_year_offer_lead_in(image_path: Path) -> bool:
    """True for the dim fade or crossfade before the New Year Offer card settles.

    The finished fingerprint waits for bright orange, white and portrait
    colors. The fade already has the same dark layout and hue separation in
    dimmer colors, so the overlay has to start on those frames too.
    """
    try:
        with Image.open(image_path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            if width < 8 or height < 8:
                return False
            pixels = rgb.load()
    except OSError:
        return False

    if height > width:
        dark_top = _fraction(
            pixels, 0, 0, width, max(1, height // 2), _is_dark
        )
        orange_mid = _fraction(
            pixels,
            int(width * 0.05),
            int(height * 0.22),
            max(int(width * 0.05) + 1, int(width * 0.95)),
            max(int(height * 0.22) + 1, int(height * 0.55)),
            _is_dim_orange,
        )
        white_top = _fraction(
            pixels,
            int(width * 0.08),
            int(height * 0.05),
            max(int(width * 0.08) + 1, int(width * 0.92)),
            max(int(height * 0.05) + 1, int(height * 0.40)),
            _is_dim_white,
        )
        low_left = int(width * 0.12)
        low_top = int(height * 0.52)
        low_right = max(low_left + 1, int(width * 0.88))
        low_bottom = max(low_top + 1, int(height * 0.98))
        warm_low = _fraction(
            pixels, low_left, low_top, low_right, low_bottom, _is_dim_warm
        )
        warm_top = _fraction(
            pixels,
            int(width * 0.05),
            0,
            max(int(width * 0.05) + 1, int(width * 0.95)),
            max(1, int(height * 0.45)),
            _is_dim_warm,
        )
        bright_low = _mean_brightness(
            pixels, low_left, low_top, low_right, low_bottom
        )
        return (
            dark_top >= 0.55
            and orange_mid >= 0.008
            and white_top >= 0.004
            and warm_low >= 0.18
            and warm_top <= 0.20
            and warm_low > warm_top + 0.08
            and bright_low >= 8
        )

    dark_all = _fraction(pixels, 0, 0, width, height, _is_dark)
    dark_left = _fraction(
        pixels, 0, 0, max(1, width // 2), height, _is_dark
    )
    orange_left = _fraction(
        pixels,
        int(width * 0.04),
        int(height * 0.28),
        max(int(width * 0.04) + 1, int(width * 0.52)),
        max(int(height * 0.28) + 1, int(height * 0.58)),
        _is_dim_orange,
    )
    white_left = _fraction(
        pixels,
        int(width * 0.05),
        int(height * 0.06),
        max(int(width * 0.05) + 1, int(width * 0.50)),
        max(int(height * 0.06) + 1, int(height * 0.34)),
        _is_dim_white,
    )
    right_left, right_top, right_right, right_bottom = _portrait_regions(width, height)
    warm_right = _fraction(
        pixels, right_left, right_top, right_right, right_bottom, _is_dim_warm
    )
    bright_right = _mean_brightness(
        pixels, right_left, right_top, right_right, right_bottom
    )
    return (
        dark_all >= 0.25
        and dark_left >= 0.45
        and orange_left >= 0.018
        and white_left >= 0.004
        and warm_right >= 0.18
        and bright_right >= 8
    )


def new_year_offer_end_card_if_present(
    drive_service: Resource,
    video_path: Path,
    *,
    work_dir: Path,
    ffmpeg_path: str | None = None,
    video_type: str | None = None,
    reference_path: Path | None = None,
) -> EndCardOverlay:
    """Overlay the translated New Year Offer still when the video ends on that card.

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
    settled = detect_ending_card(
        detect_on,
        frame_looks_like_new_year_offer,
        ffmpeg_path=ffmpeg_path,
        work_dir=work_dir,
        temp_prefix="new-year-offer-",
    )
    if settled is None:
        return EndCardOverlay(video_path, False)
    start = extend_to_end_card_lead_in(
        detect_on,
        settled,
        frame_looks_like_new_year_offer,
        frame_looks_like_new_year_offer_lead_in,
        lookback_seconds=_LEAD_IN_LOOKBACK_SECONDS,
        ffmpeg_path=ffmpeg_path,
        work_dir=work_dir,
        frame_name="new-year-offer-lead-in.jpg",
    )

    orientation = orientation_for_video_type(video_type) or _orientation_from_video_file(
        video_path
    )
    if orientation is None:
        print(
            "New Year Offer end card found, but video orientation is unknown; "
            "leaving English card"
        )
        return EndCardOverlay(video_path, True)

    try:
        image = find_new_year_offer_image(drive_service, orientation=orientation)
    except Exception as exc:
        print(f"New Year Offer image lookup failed: {exc}")
        return EndCardOverlay(video_path, True)
    if image is None:
        needed = (
            "NewYearOfferVideo.jpeg"
            if orientation == "horizontal"
            else "NewYearOfferReel.jpeg"
        )
        print(
            "New Year Offer end card found, but no translated image "
            f"(need {needed}) in Overrides/{FOLDER_IMAGES!r}"
        )
        return EndCardOverlay(video_path, True)

    image_path = download_drive_file(
        drive_service,
        image.id,
        work_dir / image.name,
    )
    replaced = work_dir / f"{video_path.stem}.new-year-offer{video_path.suffix}"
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
        f"Replaced New Year Offer end card from {start:.2f}s using {image.name!r} "
        f"({orientation}, detected on {detect_on.name})"
    )
    return EndCardOverlay(video_path, True)
