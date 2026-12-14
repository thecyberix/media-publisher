from __future__ import annotations

import re
from typing import Any

from urllib.parse import urlparse

from catalog_parser.canva import extract_canva_design_url, parse_canva_design_url
from media_publisher.sources.canva_share_preview import probe_canva_design_dimensions
from media_publisher.sources.source_thumbnail import (
    SourceThumbnailError,
    aspects_match,
    video_size_from_source_url,
)

CANVA_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:canva\.com/design/[A-Za-z0-9_-]+(?:/[^\s\"'<>]*)?|canva\.link/[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
# Classic Word field codes: HYPERLINK "url" or HYPERLINK url
HYPERLINK_FIELD_RE = re.compile(
    r'HYPERLINK\s+(?:\\[lL]\s+)?"([^"]+)"|HYPERLINK\s+(?:\\[lL]\s+)?(\S+)',
    re.IGNORECASE,
)
_A_HLINK_CLICK = "{http://schemas.openxmlformats.org/drawingml/2006/main}hlinkClick"
_R_EMBED_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


_SHARE_PATH_STOP = {"view", "edit", "screen"}


def _canva_open_url_score(url: str) -> tuple[int, int, int]:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    has_share_token = (
        1
        if (
            len(parts) >= 3
            and parts[0].casefold() == "design"
            and parts[2].casefold() not in _SHARE_PATH_STOP
        )
        else 0
    )
    has_view_or_edit = 1 if re.search(r"/(?:view|edit)(?:/|$)", parsed.path, re.I) else 0
    return (has_share_token, has_view_or_edit, len(url))


def dedupe_canva_urls(urls: list[str]) -> list[str]:
    best: dict[str, str] = {}
    order: list[str] = []
    for raw in urls:
        normalized = extract_canva_design_url(raw)
        if not normalized:
            continue
        design_id = parse_canva_design_url(normalized)
        key = (design_id or normalized).casefold()
        current = best.get(key)
        if current is None:
            best[key] = normalized
            order.append(key)
            continue
        if _canva_open_url_score(normalized) > _canva_open_url_score(current):
            best[key] = normalized
    return [best[key] for key in order]


def collect_canva_urls_from_values(values: list[str | None]) -> list[str]:
    urls: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        direct = extract_canva_design_url(value)
        if direct:
            urls.append(direct)
            continue
        urls.extend(
            match
            for match in (extract_canva_design_url(item) for item in CANVA_URL_RE.findall(value))
            if match
        )
    return dedupe_canva_urls(urls)


def _urls_from_hyperlink_field_text(text: str) -> list[str]:
    urls: list[str] = []
    for match in HYPERLINK_FIELD_RE.finditer(text):
        candidate = match.group(1) or match.group(2)
        if candidate:
            urls.append(candidate.strip())
    urls.extend(CANVA_URL_RE.findall(text))
    return urls


def _field_code_hyperlink_urls(element: Any) -> list[str]:
    """Collect URLs from Word HYPERLINK field instructions (w:instrText)."""
    chunks: list[str] = []
    for node in element.xpath(".//*[local-name()='instrText']"):
        text = getattr(node, "text", None)
        if isinstance(text, str) and text:
            chunks.append(text)
    if not chunks:
        return []
    return _urls_from_hyperlink_field_text("".join(chunks))


def _relationship_target(part: Any, relationship_id: str | None) -> str | None:
    if not relationship_id:
        return None
    relationship = part.rels.get(relationship_id)
    if relationship is None:
        return None
    target = getattr(relationship, "target_ref", None)
    if isinstance(target, str) and target.strip():
        return target.strip()
    return None


def _drawing_hyperlink_urls(paragraph: Any) -> list[str]:
    urls: list[str] = []
    for click in paragraph._element.iter(_A_HLINK_CLICK):
        target = _relationship_target(paragraph.part, click.get(_R_EMBED_ID))
        if target:
            urls.append(target)
    return urls


def _external_canva_urls_from_part(part: Any) -> list[str]:
    urls: list[str] = []
    rels = getattr(part, "rels", None)
    if rels is None:
        return urls
    for relationship in rels.values():
        target = getattr(relationship, "target_ref", None)
        if isinstance(target, str) and extract_canva_design_url(target):
            urls.append(target.strip())
    return urls


def _paragraph_hyperlink_urls(paragraph: Any, qn: Any) -> list[str]:
    urls: list[str] = []
    for hyperlink in paragraph._element.xpath(".//w:hyperlink"):
        target = _relationship_target(paragraph.part, hyperlink.get(qn("r:id")))
        if target:
            urls.append(target)
    urls.extend(_drawing_hyperlink_urls(paragraph))
    urls.extend(_field_code_hyperlink_urls(paragraph._element))
    urls.extend(CANVA_URL_RE.findall(paragraph.text))
    return urls


def _iter_table_paragraphs(table: Any, *, visited: set[int] | None = None):
    """Yield paragraphs from a table, including nested tables (deduped cells)."""
    seen = visited if visited is not None else set()
    for row in table.rows:
        for cell in row.cells:
            tc_id = id(cell._tc)
            if tc_id in seen:
                continue
            seen.add(tc_id)
            yield from cell.paragraphs
            for nested in cell.tables:
                yield from _iter_table_paragraphs(nested, visited=seen)


def _canva_urls_from_paragraphs(paragraphs: Any, qn: Any) -> list[str]:
    urls: list[str] = []
    for paragraph in paragraphs:
        urls.extend(
            url
            for url in _paragraph_hyperlink_urls(paragraph, qn)
            if extract_canva_design_url(url)
        )
    return urls


def extract_canva_links_from_docx(document: Any) -> tuple[list[str], list[str]]:
    from docx.oxml.ns import qn
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    all_urls: list[str] = []
    below_tn_urls: list[str] = []
    blocks: list[tuple[str, Any]] = []

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            blocks.append(("p", Paragraph(child, document)))
        elif isinstance(child, CT_Tbl):
            blocks.append(("t", Table(child, document)))

    # Field codes / drawings can sit anywhere under body (not only paragraph walks).
    all_urls.extend(
        url
        for url in _field_code_hyperlink_urls(document.element.body)
        if extract_canva_design_url(url)
    )
    all_urls.extend(_external_canva_urls_from_part(document.part))

    for index, (kind, payload) in enumerate(blocks):
        if kind == "p":
            paragraph = payload
            urls = _canva_urls_from_paragraphs([paragraph], qn)
            all_urls.extend(urls)
            if paragraph.text.strip() == "TN":
                for next_index in range(index + 1, len(blocks)):
                    next_kind, next_payload = blocks[next_index]
                    if next_kind == "t":
                        break
                    below_tn_urls.extend(
                        _canva_urls_from_paragraphs([next_payload], qn)
                    )
            continue

        table = payload
        for paragraph in _iter_table_paragraphs(table):
            all_urls.extend(_canva_urls_from_paragraphs([paragraph], qn))
        all_urls.extend(
            match
            for match in (
                extract_canva_design_url(item)
                for item in CANVA_URL_RE.findall(table._tbl.xml)
            )
            if match
        )

    for section in document.sections:
        for header_footer in (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        ):
            try:
                part = header_footer.part
            except Exception:
                continue
            all_urls.extend(_external_canva_urls_from_part(part))
            try:
                element = header_footer._element
            except Exception:
                continue
            all_urls.extend(
                url
                for url in _field_code_hyperlink_urls(element)
                if extract_canva_design_url(url)
            )

    return dedupe_canva_urls(all_urls), dedupe_canva_urls(below_tn_urls)


def _google_paragraph_text_and_urls(paragraph: dict[str, Any]) -> tuple[str, list[str]]:
    text_parts: list[str] = []
    urls: list[str] = []
    for element in paragraph.get("elements", []):
        if not isinstance(element, dict):
            continue
        text_run = element.get("textRun")
        if not isinstance(text_run, dict):
            continue
        text_parts.append(str(text_run.get("content", "")))
        text_style = text_run.get("textStyle")
        if not isinstance(text_style, dict):
            continue
        link = text_style.get("link")
        if not isinstance(link, dict):
            continue
        url = link.get("url")
        if isinstance(url, str) and url.strip():
            urls.append(url.strip())
    text = "".join(text_parts).strip()
    urls.extend(CANVA_URL_RE.findall(text))
    return text, urls


def _google_table_canva_urls(table: dict[str, Any]) -> list[str]:
    """Collect Canva URLs from Google Doc table cell text and hyperlinks."""
    from catalog_parser.drive_docs import table_to_grid

    urls: list[str] = []
    for row in table.get("tableRows", []):
        if not isinstance(row, dict):
            continue
        for cell in row.get("tableCells", []):
            if not isinstance(cell, dict):
                continue
            for content in cell.get("content", []):
                if not isinstance(content, dict):
                    continue
                paragraph = content.get("paragraph")
                if isinstance(paragraph, dict):
                    _text, paragraph_urls = _google_paragraph_text_and_urls(paragraph)
                    urls.extend(paragraph_urls)
    for row in table_to_grid(table):
        for cell in row:
            urls.extend(CANVA_URL_RE.findall(cell))
    return [
        match
        for match in (extract_canva_design_url(url) for url in urls)
        if match
    ]


def extract_canva_links_from_google_document(
    document: dict[str, Any],
) -> tuple[list[str], list[str]]:
    content = document.get("body", {}).get("content", [])
    if not isinstance(content, list):
        return [], []

    all_urls: list[str] = []
    below_tn_urls: list[str] = []
    blocks: list[tuple[str, Any]] = []

    for element in content:
        if not isinstance(element, dict):
            continue
        if "paragraph" in element:
            paragraph = element["paragraph"]
            if isinstance(paragraph, dict):
                blocks.append(("p", paragraph))
            continue
        table = element.get("table")
        if isinstance(table, dict):
            blocks.append(("t", table))

    for index, (kind, payload) in enumerate(blocks):
        if kind == "p":
            text, urls = _google_paragraph_text_and_urls(payload)
            canva_urls = [
                match
                for match in (extract_canva_design_url(url) for url in urls)
                if match
            ]
            all_urls.extend(canva_urls)
            if text == "TN":
                for next_index in range(index + 1, len(blocks)):
                    next_kind, next_payload = blocks[next_index]
                    if next_kind == "t":
                        break
                    next_text, next_urls = _google_paragraph_text_and_urls(next_payload)
                    below_tn_urls.extend(
                        match
                        for match in (extract_canva_design_url(url) for url in next_urls)
                        if match
                    )
            continue

        all_urls.extend(_google_table_canva_urls(payload))

    return dedupe_canva_urls(all_urls), dedupe_canva_urls(below_tn_urls)


def _resolved_target_size(
    target_size: tuple[int, int] | None,
    original_video_url: str | None,
) -> tuple[int, int] | None:
    if target_size is not None:
        return target_size
    source_url = str(original_video_url or "").strip()
    if not source_url:
        return None
    try:
        return video_size_from_source_url(source_url)
    except SourceThumbnailError:
        return None


def _split_canva_urls_by_aspect(
    candidates: list[str],
    target_size: tuple[int, int],
) -> tuple[list[str], list[str], list[str]]:
    """Split designs into orientation matches, unknown sizes, and mismatches.

    Matches are ordered by how close they are to ``target_size``. A known
    opposite orientation is never treated as close enough.
    """
    target_width, target_height = target_size
    dimension_cache: dict[str, tuple[int, int] | None] = {}

    def design_size(url: str) -> tuple[int, int] | None:
        if url not in dimension_cache:
            try:
                dimension_cache[url] = probe_canva_design_dimensions(
                    url,
                    target_size=target_size,
                )
            except Exception:
                dimension_cache[url] = None
        return dimension_cache[url]

    matching: list[str] = []
    unknown: list[str] = []
    mismatched: list[str] = []
    for url in candidates:
        size = design_size(url)
        if size is None:
            unknown.append(url)
        elif aspects_match(target_width, target_height, size[0], size[1]):
            matching.append(url)
        else:
            mismatched.append(url)
    matching.sort(key=lambda url: _aspect_distance(target_size, design_size(url)))
    return matching, unknown, mismatched


def ordered_canva_urls(
    urls: list[str],
    *,
    target_size: tuple[int, int] | None = None,
    original_video_url: str | None = None,
) -> list[str]:
    """Canva URLs to try, matching aspect first.

    Known mismatches stay in the list so a downloaded image can still be
    checked, but they are attempted only after matches and unknown sizes.
    """
    candidates = dedupe_canva_urls(urls)
    if not candidates:
        return []
    resolved_size = _resolved_target_size(target_size, original_video_url)
    if resolved_size is None:
        return candidates
    matching, unknown, mismatched = _split_canva_urls_by_aspect(
        candidates,
        resolved_size,
    )
    return matching + unknown + mismatched


def select_canva_url(
    urls: list[str],
    *,
    target_size: tuple[int, int] | None = None,
    original_video_url: str | None = None,
) -> str | None:
    candidates = dedupe_canva_urls(urls)
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    resolved_size = _resolved_target_size(target_size, original_video_url)
    if resolved_size is None:
        return candidates[0]

    matching, unknown, _mismatched = _split_canva_urls_by_aspect(
        candidates,
        resolved_size,
    )
    if matching:
        return matching[0]
    if unknown:
        return unknown[0]
    return None


def _aspect_distance(
    target_size: tuple[int, int],
    candidate_size: tuple[int, int] | None,
) -> float:
    if candidate_size is None:
        return float("inf")
    target_width, target_height = target_size
    candidate_width, candidate_height = candidate_size
    if target_height <= 0 or candidate_height <= 0:
        return float("inf")
    return abs((target_width / target_height) - (candidate_width / candidate_height))
