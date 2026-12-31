from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from googleapiclient.discovery import Resource

from catalog_parser.drive_combine import (
    DriveCombineError,
    DriveMediaFile,
    audio_alignment_rank,
    combine_into_mp4,
    download_drive_file,
    resolve_ffmpeg_path,
    upload_drive_file,
    verify_drive_output_folder_access,
)
from catalog_parser.drive_docs import extract_drive_folder_id
from catalog_parser.drive_media import (
    FOLDER_MIME_TYPE,
    SHORTCUT_MIME_TYPE,
    is_audio_mime_type,
    is_video_mime_type,
    list_folder_children,
    resolve_drive_item,
)
from catalog_parser.parser import TYPE_VIDEO, parse_video_type
from catalog_parser.inner_engineering import replace_inner_engineering_end_card_if_present
from catalog_parser.maha_shivaratri import maha_shivaratri_end_card_if_present
from catalog_parser.miracle_of_mind import miracle_of_mind_end_card_if_present
from catalog_parser.new_year_offer import new_year_offer_end_card_if_present
from catalog_parser.playlists import (
    END_CARD_INNER_ENGINEERING,
    END_CARD_MAHA_SHIVARATRI,
    END_CARD_MIRACLE_OF_MIND,
    END_CARD_NEW_YEAR_OFFER,
    END_CARD_SADHGURU_APP,
    END_CARD_SAVE_SOIL,
    youtube_playlists,
)
from catalog_parser.sadhguru_app import sadhguru_app_end_card_if_present
from catalog_parser.save_soil import replace_save_soil_end_card_if_present

WINDOWS_RESERVED_CHARS = '<>:"/\\|?*'
VideoOrientation = Literal["horizontal", "vertical"]


@dataclass(frozen=True)
class MixedMediaInput:
    pkg_folder_id: str
    audio_folder_id: str
    video: DriveMediaFile
    audios: list[DriveMediaFile]


@dataclass(frozen=True)
class MixMediaCheck:
    ok: bool
    media: MixedMediaInput | None = None
    error: str | None = None


@dataclass(frozen=True)
class MixToDriveResult:
    uploaded: DriveMediaFile
    local_audio_paths: tuple[Path, ...] = ()
    playlists: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return self.uploaded.id

    @property
    def name(self) -> str:
        return self.uploaded.name

    @property
    def mime_type(self) -> str:
        return self.uploaded.mime_type

    @property
    def parent_id(self) -> str:
        return self.uploaded.parent_id


def _end_card_detected(result: object) -> bool:
    return getattr(result, "detected", False) is True


def _playlists_after_end_cards(
    drive_service: Resource,
    video_path: Path,
    *,
    work_dir: Path,
    ffmpeg_path: str | None,
    video_type: str | None,
    reference_path: Path | None,
) -> tuple[str, ...]:
    save_soil = replace_save_soil_end_card_if_present(
        drive_service,
        video_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )
    inner_engineering = replace_inner_engineering_end_card_if_present(
        drive_service,
        video_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )
    miracle_of_mind = miracle_of_mind_end_card_if_present(
        drive_service,
        video_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )
    sadhguru_app = sadhguru_app_end_card_if_present(
        drive_service,
        video_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )
    maha_shivaratri = maha_shivaratri_end_card_if_present(
        drive_service,
        video_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )
    new_year_offer = new_year_offer_end_card_if_present(
        drive_service,
        video_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )
    detected: list[str] = []
    if _end_card_detected(save_soil):
        detected.append(END_CARD_SAVE_SOIL)
    if _end_card_detected(inner_engineering):
        detected.append(END_CARD_INNER_ENGINEERING)
    if _end_card_detected(miracle_of_mind):
        detected.append(END_CARD_MIRACLE_OF_MIND)
    if _end_card_detected(sadhguru_app):
        detected.append(END_CARD_SADHGURU_APP)
    if _end_card_detected(maha_shivaratri):
        detected.append(END_CARD_MAHA_SHIVARATRI)
    if _end_card_detected(new_year_offer):
        detected.append(END_CARD_NEW_YEAR_OFFER)
    return tuple(youtube_playlists(detected))


def pick_dialogue_audio_path(paths: list[Path]) -> Path | None:
    """Pick the best on-disk stem for subtitle alignment.

    Prefers an All Dialogue file, then any dialogue or speech-like name, then
    any other stem. Music and effects are used only when nothing else is present.
    """
    existing = [path for path in paths if path.is_file()]
    if not existing:
        return None
    return min(existing, key=lambda path: audio_alignment_rank(path.name))


def _drive_file(item: dict[str, Any], *, parent_id: str) -> DriveMediaFile | None:
    file_id = item.get("id")
    name = item.get("name")
    mime_type = item.get("mimeType")
    if not isinstance(file_id, str) or not file_id:
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(mime_type, str) or not mime_type:
        return None
    return DriveMediaFile(
        id=file_id,
        name=name,
        mime_type=mime_type,
        parent_id=parent_id,
    )


def _list_audio_files(
    drive_service: Resource,
    audio_folder_id: str,
) -> list[DriveMediaFile]:
    files: list[DriveMediaFile] = []
    for item in list_folder_children(drive_service, audio_folder_id):
        resolved = resolve_drive_item(drive_service, item)
        mime_type = resolved.get("mimeType")
        if not isinstance(mime_type, str) or not is_audio_mime_type(mime_type):
            continue
        media = _drive_file(resolved, parent_id=audio_folder_id)
        if media is not None:
            files.append(media)
    files.sort(key=lambda f: f.name.casefold())
    return files


def _is_stems_folder_name(name: str) -> bool:
    normalized = name.casefold().strip()
    if normalized == "stems":
        return True
    return (
        normalized.endswith("_stems")
        or normalized.endswith("-stems")
        or normalized.endswith(" stems")
    )


@dataclass(frozen=True)
class _AudioFolderCandidate:
    folder_id: str
    name: str
    depth: int


def _collect_folders_with_direct_audio(
    drive_service: Resource,
    folder_id: str,
    *,
    folder_name: str = "",
    max_depth: int = 3,
    depth: int = 0,
) -> list[_AudioFolderCandidate]:
    """Return folders (within max_depth) that contain direct audio file children."""
    found: list[_AudioFolderCandidate] = []
    if depth > 0 and _list_audio_files(drive_service, folder_id):
        found.append(
            _AudioFolderCandidate(
                folder_id=folder_id,
                name=folder_name or folder_id,
                depth=depth,
            )
        )

    if depth >= max_depth:
        return found

    for item in list_folder_children(drive_service, folder_id):
        resolved = resolve_drive_item(drive_service, item)
        if resolved.get("mimeType") != FOLDER_MIME_TYPE:
            continue
        child_id = resolved.get("id")
        child_name = resolved.get("name")
        if not isinstance(child_id, str) or not child_id:
            continue
        name = child_name if isinstance(child_name, str) else child_id
        found.extend(
            _collect_folders_with_direct_audio(
                drive_service,
                child_id,
                folder_name=name,
                max_depth=max_depth,
                depth=depth + 1,
            )
        )
    return found


def _pick_audio_folder(
    drive_service: Resource,
    pkg_folder_id: str,
) -> str:
    """Pick the folder that holds stem/audio files under a package.

    Real packages often have ``Stems`` plus a sibling ``TN`` folder, or nest
    ``Stems`` under an OCD working folder. Prefer the unique folder that
    contains audio files; if several do, prefer a Stems-named folder.
    """
    # Package root itself may hold audio (legacy layout).
    if _list_audio_files(drive_service, pkg_folder_id):
        return pkg_folder_id

    candidates = _collect_folders_with_direct_audio(drive_service, pkg_folder_id)
    if not candidates:
        raise DriveCombineError(
            f"No audio files found under package folder {pkg_folder_id!r}"
        )
    if len(candidates) == 1:
        return candidates[0].folder_id

    stems = [item for item in candidates if _is_stems_folder_name(item.name)]
    pool = stems or candidates
    min_depth = min(item.depth for item in pool)
    pool = [item for item in pool if item.depth == min_depth]
    if len(pool) == 1:
        return pool[0].folder_id

    names = sorted({item.name for item in pool}, key=str.casefold)
    raise DriveCombineError(
        f"Ambiguous audio folders under {pkg_folder_id!r}: {names}"
    )


def _is_ref_video_name(name: str) -> bool:
    stem = Path(name).stem.casefold()
    return stem.startswith("ref_") or stem.startswith("ref-")


def is_package_reference_name(name: str) -> bool:
    """True for a package reference video, including ``REF 720p …``.

    ``refresh`` and other words that merely start with those letters do not match.
    """
    stem = Path(name).stem.casefold().strip()
    if not stem.startswith("ref"):
        return False
    return len(stem) == 3 or not stem[3].isalpha()


def _is_ocd_video_name(name: str) -> bool:
    stem = Path(name).stem.casefold()
    return stem.startswith("ocd") or stem.startswith("ocd-")


def _is_all_video_name(name: str) -> bool:
    return "all video" in Path(name).stem.casefold()


_TITLES_VIDEO_TOKEN = re.compile(r"(?:^|[_\s-])titles(?:$|[_\s-])")
_VIDEO_TOKEN = re.compile(r"(?:^|[_\s-])video(?:$|[_\s-])")


def _is_titles_video_name(name: str) -> bool:
    """True for stem files with burned-in English titles (``… Titles.mp4``)."""
    stem = Path(name).stem.casefold().strip()
    return bool(stem and _TITLES_VIDEO_TOKEN.search(stem))


def _has_video_token(name: str) -> bool:
    stem = Path(name).stem.casefold().strip()
    return bool(stem and _VIDEO_TOKEN.search(stem))


def _is_copy_video_name(name: str) -> bool:
    """True for Drive duplicate-style names (often English burned-in exports).

    Matches ``Copy of …``, ``… copy``, and common ``_copy`` / ``-copy`` stems.
    """
    stem = Path(name).stem.casefold().strip()
    if not stem:
        return False
    if stem.startswith("copy of ") or stem.startswith("copy_of_"):
        return True
    if stem.startswith("copy-") or stem.startswith("copy_"):
        return True
    if stem.endswith(" copy") or stem.endswith("_copy") or stem.endswith("-copy"):
        return True
    return False


def _has_reel_in_name(name: str) -> bool:
    return "reel" in name.casefold()


def required_orientation_for_video_type(video_type: str) -> VideoOrientation:
    """Videos are horizontal; Reels and Shorts are vertical."""
    if parse_video_type(video_type) == TYPE_VIDEO:
        return "horizontal"
    return "vertical"


def orientation_from_size(width: int, height: int) -> VideoOrientation | None:
    if width > height:
        return "horizontal"
    if height > width:
        return "vertical"
    return None


def _video_orientation(
    drive_service: Resource,
    video: DriveMediaFile,
) -> VideoOrientation | None:
    # Lazy import avoids a circular dependency with drive_video_size.
    # Prefer Drive videoMediaMetadata; if missing, download and ffprobe
    # (shared by ingest eligibility and combine).
    from catalog_parser.drive_video_size import video_size_from_drive_file

    size = video_size_from_drive_file(
        drive_service,
        video.id,
        file_name=video.name,
    )
    if size is None:
        return None
    return orientation_from_size(*size)


def _filter_videos_by_orientation(
    drive_service: Resource,
    videos: list[DriveMediaFile],
    required_orientation: VideoOrientation,
) -> list[DriveMediaFile]:
    from catalog_parser.drive_video_crop import drive_video_has_orientation_crop

    native: list[DriveMediaFile] = []
    croppable: list[DriveMediaFile] = []
    for video in videos:
        if _video_orientation(drive_service, video) == required_orientation:
            native.append(video)
            continue
        try:
            if drive_video_has_orientation_crop(
                drive_service,
                video,
                required_orientation,
            ):
                croppable.append(video)
        except Exception:
            continue
    return native or croppable


def _pick_preferred_video(
    candidates: list[DriveMediaFile],
    *,
    prefer_reel_name: bool = True,
) -> DriveMediaFile:
    if len(candidates) == 1:
        return candidates[0]
    if prefer_reel_name:
        preferred = [video for video in candidates if _has_reel_in_name(video.name)]
    else:
        preferred = [video for video in candidates if not _has_reel_in_name(video.name)]
    pool = preferred or candidates
    # Prefer originals over Drive "copy" duplicates when both exist (copies often
    # carry burned-in English captions). If every candidate is a copy, keep them.
    non_copy = [video for video in pool if not _is_copy_video_name(video.name)]
    pool = non_copy or pool
    # Prefer clean picture over ``Titles`` / English-title burns when both exist.
    non_titles = [video for video in pool if not _is_titles_video_name(video.name)]
    pool = non_titles or pool
    with_video_token = [video for video in pool if _has_video_token(video.name)]
    pool = with_video_token or pool
    return sorted(pool, key=lambda video: video.name.casefold())[0]


def _pick_merge_video(
    videos: list[DriveMediaFile],
    *,
    drive_service: Resource | None = None,
    required_orientation: VideoOrientation | None = None,
) -> DriveMediaFile:
    if not videos:
        raise DriveCombineError("No video files found in audio subfolder")

    all_video_candidates = [video for video in videos if _is_all_video_name(video.name)]
    if all_video_candidates:
        candidates = all_video_candidates
    else:
        candidates = [
            video
            for video in videos
            if not _is_ref_video_name(video.name) and not _is_ocd_video_name(video.name)
        ]
        if not candidates:
            raise DriveCombineError("No suitable video file found for merge")

    if required_orientation is not None:
        if drive_service is None:
            raise DriveCombineError(
                "Drive service is required to select video by orientation"
            )
        oriented = _filter_videos_by_orientation(
            drive_service,
            candidates,
            required_orientation,
        )
        if not oriented:
            raise DriveCombineError(
                f"No suitable {required_orientation} video file found for merge"
            )
        candidates = oriented

    prefer_reel_name = required_orientation != "horizontal"
    return _pick_preferred_video(candidates, prefer_reel_name=prefer_reel_name)


def _list_videos_in_folder_tree(
    drive_service: Resource,
    folder_id: str,
    *,
    max_depth: int = 3,
    depth: int = 0,
) -> list[DriveMediaFile]:
    videos: list[DriveMediaFile] = []
    for item in list_folder_children(drive_service, folder_id):
        resolved = resolve_drive_item(drive_service, item)
        mime_type = resolved.get("mimeType")
        if not isinstance(mime_type, str):
            continue
        if is_video_mime_type(mime_type):
            media = _drive_file(resolved, parent_id=folder_id)
            if media is not None:
                videos.append(media)
            continue
        if mime_type == FOLDER_MIME_TYPE and depth < max_depth:
            child_id = resolved.get("id")
            if isinstance(child_id, str) and child_id:
                videos.extend(
                    _list_videos_in_folder_tree(
                        drive_service,
                        child_id,
                        max_depth=max_depth,
                        depth=depth + 1,
                    )
                )
    return videos


def find_package_reference_video(
    drive_service: Resource,
    pkg_folder_id: str,
) -> DriveMediaFile | None:
    """Return the package REF video used to see end cards removed from the mix."""
    try:
        videos = _list_videos_in_folder_tree(drive_service, pkg_folder_id)
    except Exception as exc:
        print(f"Reference video lookup failed: {exc}")
        return None
    references = [video for video in videos if is_package_reference_name(video.name)]
    if not references:
        return None
    return sorted(references, key=lambda video: video.name.casefold())[0]


def local_package_reference(
    drive_service: Resource,
    pkg_folder_id: str,
    work_dir: Path,
) -> Path | None:
    reference = find_package_reference_video(drive_service, pkg_folder_id)
    if reference is None:
        return None
    print(f"Checking end cards on reference video {reference.name!r}")
    return download_drive_file(
        drive_service,
        reference.id,
        work_dir / _sanitize_local_filename(reference.name),
    )


def _find_video_file(
    drive_service: Resource,
    audio_folder_id: str,
    *,
    video_type: str | None = None,
) -> DriveMediaFile:
    videos = _list_videos_in_folder_tree(drive_service, audio_folder_id)
    required_orientation = (
        required_orientation_for_video_type(video_type) if video_type else None
    )
    return _pick_merge_video(
        videos,
        drive_service=drive_service,
        required_orientation=required_orientation,
    )


def find_video_and_audio_subfolder(
    drive_service: Resource,
    pkg_folder_id: str,
    *,
    video_type: str | None = None,
) -> MixedMediaInput:
    audio_folder_id = _pick_audio_folder(drive_service, pkg_folder_id)
    audios = _list_audio_files(drive_service, audio_folder_id)
    if not audios:
        raise DriveCombineError(f"No audio files found in audio subfolder {audio_folder_id!r}")
    video = _find_video_file(drive_service, audio_folder_id, video_type=video_type)
    return MixedMediaInput(
        pkg_folder_id=pkg_folder_id,
        audio_folder_id=audio_folder_id,
        video=video,
        audios=audios,
    )


def check_mixable_media(
    drive_service: Resource,
    pkg_folder_id: str,
    *,
    video_type: str | None = None,
) -> MixMediaCheck:
    try:
        media = find_video_and_audio_subfolder(
            drive_service,
            pkg_folder_id,
            video_type=video_type,
        )
    except DriveCombineError as exc:
        return MixMediaCheck(ok=False, error=str(exc))
    except Exception as exc:
        return MixMediaCheck(ok=False, error=str(exc))
    return MixMediaCheck(ok=True, media=media)


def record_has_mixable_media(
    drive_service: Resource,
    record: dict,
    *,
    folder_link_field: str = "pkgLink",
    video_type: str | None = None,
) -> bool:
    folder_link = record.get(folder_link_field)
    if not isinstance(folder_link, str) or not folder_link.strip():
        return False
    folder_id = extract_drive_folder_id(folder_link)
    if folder_id is None:
        return False
    return check_mixable_media(
        drive_service,
        folder_id,
        video_type=video_type,
    ).ok


def format_mix_media_check(check: MixMediaCheck) -> str:
    if not check.ok:
        return f"Not mixable: {check.error or 'unknown error'}"
    if check.media is None:
        return "Mixable: ok (no details)"
    audio_names = ", ".join(item.name for item in check.media.audios)
    return (
        f"Mixable: video={check.media.video.name!r}, "
        f"audios ({len(check.media.audios)}): {audio_names}"
    )


def _sanitize_local_filename(name: str) -> str:
    cleaned = "".join("_" if ch in WINDOWS_RESERVED_CHARS or ord(ch) < 32 else ch for ch in name)
    cleaned = cleaned.rstrip(" .")
    if not cleaned:
        return "unnamed"
    return cleaned


def combine_video_with_mixed_audios(
    video_path: Path,
    audio_paths: list[Path],
    output_path: Path,
    *,
    ffmpeg_path: str | None = None,
    audio_bitrate: str = "192k",
) -> Path:
    if not audio_paths:
        raise DriveCombineError("No audio inputs provided for mix")
    ffmpeg = resolve_ffmpeg_path(ffmpeg_path)

    # Build: ffmpeg -i video -i a1 -i a2 ... -filter_complex "[1:a][2:a]...amix=inputs=N:duration=longest"
    # Map video from input 0, audio from the amix output.
    inputs: list[str] = ["-i", str(video_path)]
    for audio in audio_paths:
        inputs += ["-i", str(audio)]

    mix_inputs = "".join(f"[{idx}:a:0]" for idx in range(1, 1 + len(audio_paths)))
    filter_complex = (
        f"{mix_inputs}amix=inputs={len(audio_paths)}:duration=longest:dropout_transition=0[aout]"
    )

    return combine_into_mp4(
        ffmpeg=ffmpeg,
        before_video_codec=[
            *inputs,
            "-filter_complex",
            filter_complex,
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
        ],
        after_video_codec=[
            "-c:a",
            "aac",
            "-b:a",
            audio_bitrate,
            "-shortest",
        ],
        output_path=output_path,
        video_path=video_path,
        failure_label="ffmpeg mix failed",
    )


def mix_folder_media_to_drive(
    drive_service: Resource,
    *,
    pkg_folder_id: str,
    output_parent_id: str,
    output_name: str,
    work_dir: Path,
    ffmpeg_path: str | None = None,
    dry_run: bool = False,
    video_type: str | None = None,
) -> MixToDriveResult:
    if dry_run:
        check = check_mixable_media(
            drive_service,
            pkg_folder_id,
            video_type=video_type,
        )
        if not check.ok:
            raise DriveCombineError(check.error or "Folder is not mixable")
        media = check.media
        if media is None:
            raise DriveCombineError("Folder is not mixable")
        return MixToDriveResult(
            uploaded=DriveMediaFile(
                id="dry-run",
                name=output_name,
                mime_type="video/mp4",
                parent_id=output_parent_id,
            )
        )

    work_dir.mkdir(parents=True, exist_ok=True)

    inputs = find_video_and_audio_subfolder(
        drive_service,
        pkg_folder_id,
        video_type=video_type,
    )
    video_path = download_drive_file(
        drive_service,
        inputs.video.id,
        work_dir / _sanitize_local_filename(inputs.video.name),
    )
    required_orientation = (
        required_orientation_for_video_type(video_type) if video_type else None
    )
    from catalog_parser.drive_video_crop import prepare_merge_video_orientation

    video_path, crop = prepare_merge_video_orientation(
        video_path,
        required_orientation,
        work_dir,
        ffmpeg_path=ffmpeg_path,
    )
    if crop is not None:
        print(
            f"Cropped encoded bars {crop.ffmpeg_filter()} to {required_orientation} "
            f"for {inputs.video.name!r}"
        )

    audio_paths: list[Path] = []
    for audio in inputs.audios:
        audio_paths.append(
            download_drive_file(
                drive_service,
                audio.id,
                work_dir / _sanitize_local_filename(audio.name),
            )
        )

    output_path = work_dir / _sanitize_local_filename(output_name)
    combine_video_with_mixed_audios(
        video_path,
        audio_paths,
        output_path,
        ffmpeg_path=ffmpeg_path,
    )
    reference_path = (
        local_package_reference(drive_service, inputs.pkg_folder_id, work_dir)
        if output_path.is_file()
        else None
    )
    playlists = _playlists_after_end_cards(
        drive_service,
        output_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )

    verify_drive_output_folder_access(drive_service, output_parent_id)
    uploaded = upload_drive_file(
        drive_service,
        output_parent_id,
        output_path,
        name=output_name,
        mime_type="video/mp4",
    )
    return MixToDriveResult(
        uploaded=uploaded,
        local_audio_paths=tuple(audio_paths),
        playlists=playlists,
    )


def _pick_publishable_package_video(
    drive_service: Resource,
    pkg_folder_id: str,
    *,
    video_type: str | None = None,
) -> DriveMediaFile:
    """Pick a package video for Combined Media when stem audio is unavailable."""
    required_orientation = (
        required_orientation_for_video_type(video_type) if video_type else None
    )
    videos = _list_videos_in_folder_tree(drive_service, pkg_folder_id)
    if not videos:
        raise DriveCombineError(
            f"No video files found under package folder {pkg_folder_id!r}"
        )
    try:
        return _pick_merge_video(
            videos,
            drive_service=drive_service,
            required_orientation=required_orientation,
        )
    except DriveCombineError:
        pass

    # Finished single-file packages often keep only an OCD/export name.
    non_ref = [video for video in videos if not _is_ref_video_name(video.name)]
    pool = non_ref or list(videos)
    if required_orientation is not None:
        oriented = _filter_videos_by_orientation(
            drive_service,
            pool,
            required_orientation,
        )
        if oriented:
            pool = oriented
    return _pick_preferred_video(
        pool,
        prefer_reel_name=required_orientation != "horizontal",
    )


def upload_package_video_to_drive(
    drive_service: Resource,
    *,
    pkg_folder_id: str,
    output_parent_id: str,
    output_name: str,
    work_dir: Path,
    dry_run: bool = False,
    video_type: str | None = None,
    ffmpeg_path: str | None = None,
) -> MixToDriveResult:
    """Upload the selected package video as Combined Media (no audio mix).

    Used for packages that already ship a finished video and have no stem audio.
    """
    video = _pick_publishable_package_video(
        drive_service,
        pkg_folder_id,
        video_type=video_type,
    )
    if dry_run:
        return MixToDriveResult(
            uploaded=DriveMediaFile(
                id="dry-run",
                name=output_name,
                mime_type=video.mime_type or "video/mp4",
                parent_id=output_parent_id,
            )
        )

    work_dir.mkdir(parents=True, exist_ok=True)
    local_source = download_drive_file(
        drive_service,
        video.id,
        work_dir / _sanitize_local_filename(video.name),
    )
    required_orientation = (
        required_orientation_for_video_type(video_type) if video_type else None
    )
    from catalog_parser.drive_video_crop import prepare_merge_video_orientation

    local_source, crop = prepare_merge_video_orientation(
        local_source,
        required_orientation,
        work_dir,
        ffmpeg_path=ffmpeg_path,
    )
    if crop is not None:
        print(
            f"Cropped encoded bars {crop.ffmpeg_filter()} to {required_orientation} "
            f"for {video.name!r}"
        )
    output_path = work_dir / _sanitize_local_filename(output_name)
    if output_path.resolve() != local_source.resolve():
        output_path.write_bytes(local_source.read_bytes())
    reference_path = local_package_reference(drive_service, pkg_folder_id, work_dir)
    playlists = _playlists_after_end_cards(
        drive_service,
        output_path,
        work_dir=work_dir,
        ffmpeg_path=ffmpeg_path,
        video_type=video_type,
        reference_path=reference_path,
    )

    verify_drive_output_folder_access(drive_service, output_parent_id)
    uploaded = upload_drive_file(
        drive_service,
        output_parent_id,
        output_path,
        name=output_name,
        mime_type="video/mp4",
    )
    return MixToDriveResult(uploaded=uploaded, playlists=playlists)

