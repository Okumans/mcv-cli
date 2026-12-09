"""HTML, JavaScript, and Kaltura API parsers for Media Gallery."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from ...core.errors import (
    AuthenticationRequired,
    NotFoundError,
    ParseError,
    UpstreamError,
)
from ...core.types import JsonValue
from .endpoints import (
    KAF_BASE_URL,
    KALTURA_DEFAULT_CDN_URL,
    KALTURA_DEFAULT_SERVICE_URL,
)
from .endpoints import (
    entry_url as build_entry_url,
)
from .models import (
    MediaAttachment,
    MediaCaptionTrack,
    MediaComment,
    MediaCommentsResult,
    MediaEntry,
    MediaFlavor,
    TranscriptFormat,
)

_MEDIA_TYPE_LABELS: dict[int, str] = {1: "Video", 2: "Image", 5: "Audio"}
_CAPTION_FORMAT_NAMES: dict[int, str] = {1: "srt", 2: "dfxp", 3: "vtt"}
_ENTRY_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")
_VAR_CONFIG_RE = re.compile(r"var\s+config\s*=\s*\{")


@dataclass(frozen=True)
class LtiLaunchForm:
    """Parsed LTI 1.1 auto-submit form returned by MyCourseVille."""

    action: str
    fields: dict[str, str]


@dataclass(frozen=True)
class KalturaBootstrap:
    """Kaltura player/API bootstrap configuration extracted from a KAF entry page."""

    partner_id: str
    sub_partner_id: str
    ui_conf_id: str | None
    service_url: str
    cdn_url: str
    ks: str


def format_duration(seconds: int | None) -> str | None:
    if seconds is None or seconds < 0:
        return None
    hrs, rem = divmod(seconds, 3600)
    mins, secs = divmod(rem, 60)
    if hrs:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def parse_duration_str(text: str | None) -> int | None:
    if not text:
        return None
    parts = text.strip().split(":")
    if not all(part.isdigit() for part in parts):
        return None
    nums = [int(part) for part in parts]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None


def parse_lti_launch_payload(payload: JsonValue, *, cv_cid: int) -> LtiLaunchForm:
    """Parse MCV ``cvlti_launch`` AJAX JSON into an LTI 1.1 POST form."""

    if not isinstance(payload, dict):
        raise ParseError(
            f"Unexpected LTI launch payload for course {cv_cid}.",
            resource="media_gallery",
            operation="launch",
        )
    status = payload.get("status")
    html_fragment = payload.get("html")
    if status != 1 or not isinstance(html_fragment, str) or not html_fragment.strip():
        msg = _as_str(payload.get("msg")) or "Access denied or Media Gallery unavailable"
        lowered = msg.casefold()
        if "login" in lowered or "session" in lowered or "unauthenticated" in lowered:
            raise AuthenticationRequired(
                "The MyCourseVille session expired; run mcv auth login again.",
                operation="launch",
            )
        raise UpstreamError(
            f"Media Gallery unavailable for course {cv_cid}: {msg}",
            details={"cv_cid": cv_cid},
            resource="media_gallery",
            operation="launch",
        )

    soup = BeautifulSoup(html_fragment, "html.parser")
    form = soup.find("form", id="ltiLaunchForm")
    if not isinstance(form, Tag):
        raise ParseError(
            f"LTI launch form missing for course {cv_cid}.",
            resource="media_gallery",
            operation="launch",
        )
    action = form.get("action")
    if not isinstance(action, str) or not action.strip():
        raise ParseError(
            f"LTI launch form action missing for course {cv_cid}.",
            resource="media_gallery",
            operation="launch",
        )

    fields: dict[str, str] = {}
    for inp in form.find_all("input"):
        if not isinstance(inp, Tag):
            continue
        name = inp.get("name")
        if isinstance(name, str) and name:
            raw_val = inp.get("value")
            fields[name] = str(raw_val) if raw_val is not None else ""
    return LtiLaunchForm(action=action.strip(), fields=fields)


def parse_kaf_lti_redirect(html_doc: str, *, cv_cid: int) -> str:
    """Extract and unescape the KAF channel redirect path from the LTI interstitial."""

    match = re.search(
        r"""window\.location\.href\s*=\s*["']([^"']+)["']""",
        html_doc,
    )
    if match is None:
        if "Access Denied" in html_doc:
            raise AuthenticationRequired(
                f"KAF denied access during LTI launch for course {cv_cid}.",
                operation="launch",
            )
        raise ParseError(
            f"KAF LTI handshake did not return a channel redirect for course {cv_cid}.",
            resource="media_gallery",
            operation="launch",
        )
    return match.group(1).replace(r"\/", "/").strip()


def parse_channel_path(channel_path_or_url: str) -> tuple[str | None, str]:
    """Return ``(context_id, category_id)`` from a KAF channel URL or path."""

    parsed_path = urlparse(channel_path_or_url).path
    parts = [part for part in parsed_path.strip("/").split("/") if part]
    if not parts:
        raise ParseError(
            f"Could not determine KAF category ID from {channel_path_or_url!r}.",
            resource="media_gallery",
            operation="launch",
        )
    context_id = parts[1] if len(parts) >= 3 and parts[0] == "channel" else None
    category_id = parts[-1]
    return context_id, category_id


def parse_channel_page_info(html_doc: str) -> tuple[int | None, str | None]:
    """Extract ``(total_count, endless_scroller_path)`` from a KAF channel page."""

    soup = BeautifulSoup(html_doc, "html.parser")
    total_count: int | None = None
    tab = soup.select_one("#channelTabs a#media-tab")
    if tab is not None:
        count_match = re.search(r"(\d+)", tab.get_text(" ", strip=True))
        if count_match is not None:
            total_count = int(count_match.group(1))

    scroller_path: str | None = None
    scroller_match = re.search(
        r"startEndlessScroller\([^,]+,\s*['\"]([^'\"]+)['\"]",
        html_doc,
    )
    if scroller_match is not None:
        scroller_path = scroller_match.group(1).replace(r"\/", "/").strip() or None
    return total_count, scroller_path


def parse_channel_cards(
    html_doc: str,
    *,
    cv_cid: int,
    category_id: str,
    context_id: str | None = None,
) -> list[MediaEntry]:
    """Parse ``li.galleryItem`` cards from a KAF channel page or AJAX fragment."""

    soup = BeautifulSoup(html_doc, "html.parser")
    dates: dict[str, int] = {}
    for match in re.finditer(
        r"js-entry-date_([A-Za-z0-9_-]+).*?date:\s*(\d+)",
        html_doc,
        re.S,
    ):
        dates[match.group(1)] = int(match.group(2))

    items: list[MediaEntry] = []
    for li in soup.select("li.galleryItem"):
        link = li.select_one("a.item_link[href]")
        if link is None:
            continue
        href = link.get("href")
        if not isinstance(href, str):
            continue
        entry_match = re.search(r"/media/t/([^/?#]+)", href)
        if entry_match is None:
            continue
        entry_id = entry_match.group(1).strip()
        if not _ENTRY_ID_RE.fullmatch(entry_id):
            continue

        wrapper = li.select_one(".photo-group.thumb_wrapper")
        title_el = li.select_one(".thumb_name_content_link a.item_link")
        wrapper_title = wrapper.get("title") if wrapper is not None else None
        if isinstance(wrapper_title, str) and wrapper_title.strip():
            title = wrapper_title.strip()
        elif title_el is not None and title_el.get_text(strip=True):
            title = title_el.get_text(strip=True)
        else:
            title = entry_id

        dur_el = li.select_one("span.duration")
        duration_str = dur_el.get_text(strip=True) if dur_el is not None else None
        duration_str = duration_str or None
        duration_sec = parse_duration_str(duration_str)

        thumb_el = li.select_one("img.thumb_img[src]")
        thumb_src = thumb_el.get("src") if thumb_el is not None else None
        thumb_url = thumb_src.strip() if isinstance(thumb_src, str) and thumb_src.strip() else None

        icon_el = li.select_one(".thumb_icon[aria-label]")
        icon_label = icon_el.get("aria-label") if icon_el is not None else None
        media_type = (
            icon_label.strip() if isinstance(icon_label, str) and icon_label.strip() else None
        )

        owner_el = li.select_one(".userLink")
        owner = owner_el.get_text(strip=True) if owner_el is not None else None
        owner = owner or None

        comment_el = li.select_one('.stat_data a[href*="#bottom_tabs_anchor"]')
        comments_enabled = comment_el is not None
        comment_count: int | None = None
        if comment_el is not None:
            c_text = comment_el.get_text(strip=True)
            if c_text.isdigit():
                comment_count = int(c_text)

        items.append(
            MediaEntry(
                cv_cid=cv_cid,
                entry_id=entry_id,
                category_id=category_id,
                context_id=context_id,
                title=title,
                media_type=media_type,
                duration=duration_str,
                duration_seconds=duration_sec,
                created_at=dates.get(entry_id),
                owner=owner,
                thumbnail_url=thumb_url,
                entry_url=urljoin(f"{KAF_BASE_URL}/", href),
                comments_enabled=comments_enabled,
                comment_count=comment_count,
            )
        )
    return items


def parse_endless_scroller_response(payload: JsonValue) -> list[str]:
    """Extract HTML card fragments from a KAF endless scroller AJAX JSON payload."""

    if not isinstance(payload, dict):
        return []
    chunks = payload.get("content")
    if not isinstance(chunks, list):
        return []
    fragments: list[str] = []
    for chunk in chunks:
        if isinstance(chunk, dict):
            html_fragment = chunk.get("content")
            if isinstance(html_fragment, str) and html_fragment:
                fragments.append(html_fragment)
    return fragments


def parse_entry_player_config(html_doc: str, *, entry_id: str) -> KalturaBootstrap:
    """Extract Kaltura ``var config = {...}`` credentials from a KAF entry page."""

    if "Access Denied" in html_doc and "var config" not in html_doc:
        raise AuthenticationRequired(
            f"Access denied to KAF entry {entry_id}.",
            operation="get",
        )
    if "Page not found" in html_doc and "var config" not in html_doc:
        raise NotFoundError(
            f"Media entry {entry_id} was not found.",
            resource="media",
            operation="get",
        )

    match = _VAR_CONFIG_RE.search(html_doc)
    if match is None:
        raise ParseError(
            f"Player config missing on KAF entry page {entry_id}.",
            resource="media",
            operation="get",
        )
    try:
        cfg_obj, _ = json.JSONDecoder().raw_decode(html_doc, match.end() - 1)
    except ValueError as exc:
        raise ParseError(
            f"Invalid player config JSON on KAF entry page {entry_id}.",
            resource="media",
            operation="get",
        ) from exc

    if not isinstance(cfg_obj, dict):
        raise ParseError(
            f"Unexpected player config structure on KAF entry page {entry_id}.",
            resource="media",
            operation="get",
        )

    provider = cfg_obj.get("provider")
    if not isinstance(provider, dict):
        raise ParseError(
            f"Kaltura provider block missing on entry {entry_id}.",
            resource="media",
            operation="get",
        )
    env = provider.get("env")
    env_dict: Mapping[str, object] = env if isinstance(env, dict) else {}
    partner_id = _as_str(provider.get("partnerId")) or ""
    ks = _as_str(provider.get("ks")) or ""
    if not partner_id or not ks:
        raise ParseError(
            f"Kaltura provider credentials missing on entry {entry_id}.",
            resource="media",
            operation="get",
        )

    return KalturaBootstrap(
        partner_id=partner_id,
        sub_partner_id=f"{partner_id}00",
        ui_conf_id=_as_str(provider.get("uiConfId")),
        service_url=(_as_str(env_dict.get("serviceUrl")) or KALTURA_DEFAULT_SERVICE_URL).rstrip(
            "/"
        ),
        cdn_url=(_as_str(env_dict.get("cdnUrl")) or KALTURA_DEFAULT_CDN_URL).rstrip("/"),
        ks=ks,
    )


def parse_entry_html_metadata(html_doc: str) -> tuple[str | None, str | None]:
    """Extract fallback ``(title, description)`` from a KAF entry page."""

    soup = BeautifulSoup(html_doc, "html.parser")
    title_el = soup.select_one("h1.entryTitle")
    title = title_el.get_text(strip=True) if title_el is not None else None
    title = title or None

    desc_el = soup.select_one("#Details .expandable .normalWordBreak")
    desc = desc_el.get_text(" ", strip=True) if desc_el is not None else None
    if desc and desc.casefold() == "no description provided":
        desc = None
    return title, desc or None


def parse_flavor(raw: Mapping[str, object]) -> MediaFlavor:
    """Parse one ``KalturaFlavorAsset`` JSON object."""

    size_bytes = _as_int(raw.get("sizeInBytes"))
    if size_bytes is None:
        size_kb = _as_int(raw.get("size"))
        if size_kb is not None:
            size_bytes = size_kb * 1024
    return MediaFlavor(
        id=_as_str(raw.get("id")) or "",
        flavor_params_id=_as_int(raw.get("flavorParamsId")),
        width=_as_int(raw.get("width")),
        height=_as_int(raw.get("height")),
        bitrate_kbps=_as_int(raw.get("bitrate")),
        frame_rate=_as_float(raw.get("frameRate")),
        file_ext=_as_str(raw.get("fileExt")),
        container_format=_as_str(raw.get("containerFormat")),
        video_codec_id=_as_str(raw.get("videoCodecId")),
        size_bytes=size_bytes,
        is_original=_as_bool(raw.get("isOriginal")),
        is_web=_as_bool(raw.get("isWeb")),
        status=_as_int(raw.get("status")),
        tags=_as_str(raw.get("tags")),
    )


def parse_caption(raw: Mapping[str, object]) -> MediaCaptionTrack:
    """Parse one ``KalturaCaptionAsset`` JSON object."""

    fmt_code = _as_int(raw.get("format"))
    fmt_name = (
        _CAPTION_FORMAT_NAMES.get(fmt_code, str(fmt_code))
        if fmt_code is not None
        else "unknown"
    )
    return MediaCaptionTrack(
        id=_as_str(raw.get("id")) or "",
        label=_as_str(raw.get("label")),
        language=_as_str(raw.get("language")),
        language_code=_as_str(raw.get("languageCode")),
        format_code=fmt_code,
        format_name=fmt_name,
        is_default=_as_bool(raw.get("isDefault")),
        status=_as_int(raw.get("status")),
        file_ext=_as_str(raw.get("fileExt")),
        size_bytes=_as_int(raw.get("size")),
    )


def parse_attachment(raw: Mapping[str, object]) -> MediaAttachment:
    """Parse one ``KalturaAttachmentAsset`` JSON object."""

    return MediaAttachment(
        id=_as_str(raw.get("id")) or "",
        filename=_as_str(raw.get("filename")),
        title=_as_str(raw.get("title")),
        file_ext=_as_str(raw.get("fileExt")),
        format_type=_as_int(raw.get("format")),
        size_bytes=_as_int(raw.get("size")),
        status=_as_int(raw.get("status")),
    )


def parse_media_entry_from_kaltura(
    media_raw: Mapping[str, object],
    *,
    flavors_raw: Sequence[Mapping[str, object]] = (),
    captions_raw: Sequence[Mapping[str, object]] = (),
    attachments_raw: Sequence[Mapping[str, object]] = (),
    cv_cid: int,
    entry_id: str,
    category_id: str,
    context_id: str | None = None,
    bootstrap: KalturaBootstrap | None = None,
    entry_html: str | None = None,
) -> MediaEntry:
    """Build a detailed :class:`MediaEntry` from Kaltura ``api_v3`` objects and KAF HTML."""

    html_title, html_desc = (
        parse_entry_html_metadata(entry_html) if entry_html else (None, None)
    )
    flavors = [parse_flavor(item) for item in flavors_raw]
    captions = [parse_caption(item) for item in captions_raw]
    attachments = [parse_attachment(item) for item in attachments_raw]

    media_type_code = _as_int(media_raw.get("mediaType"))
    media_type = (
        _MEDIA_TYPE_LABELS.get(media_type_code, str(media_type_code))
        if media_type_code is not None
        else None
    )
    duration_sec = _as_int(media_raw.get("duration"))
    owner_user_id = _as_str(media_raw.get("userId"))
    creator_id = _as_str(media_raw.get("creatorId"))
    raw_desc = media_raw.get("description")
    description = raw_desc if isinstance(raw_desc, str) else html_desc

    return MediaEntry(
        cv_cid=cv_cid,
        entry_id=entry_id,
        category_id=category_id,
        context_id=context_id,
        title=_as_str(media_raw.get("name")) or html_title or entry_id,
        description=description,
        media_type=media_type,
        media_type_code=media_type_code,
        duration=format_duration(duration_sec),
        duration_seconds=duration_sec,
        ms_duration=_as_int(media_raw.get("msDuration")),
        created_at=_as_int(media_raw.get("createdAt")),
        updated_at=_as_int(media_raw.get("updatedAt")),
        owner=creator_id or owner_user_id,
        owner_user_id=owner_user_id,
        creator_id=creator_id,
        plays=_as_int(media_raw.get("plays")),
        views=_as_int(media_raw.get("views")),
        width=_as_int(media_raw.get("width")),
        height=_as_int(media_raw.get("height")),
        tags=_as_str(media_raw.get("tags")),
        categories=_as_str(media_raw.get("categories")),
        source_type=_as_str(media_raw.get("sourceType")),
        thumbnail_url=_as_str(media_raw.get("thumbnailUrl")),
        entry_url=build_entry_url(entry_id, category_id),
        partner_id=bootstrap.partner_id if bootstrap is not None else None,
        sub_partner_id=bootstrap.sub_partner_id if bootstrap is not None else None,
        cdn_url=bootstrap.cdn_url if bootstrap is not None else None,
        has_captions=bool(captions),
        caption_count=len(captions),
        flavors=flavors,
        captions=captions,
        attachments=attachments,
    )


def parse_comments_stats(text: str) -> int | None:
    """Parse the comment count from KAF ``get-stats`` JavaScript."""

    if not text.strip():
        return None
    match = re.search(r"#comments[^;]*?\.html\(['\"](\d+)['\"]\)", text)
    return int(match.group(1)) if match is not None else None


def parse_comments_tabs_payload(
    payload: JsonValue,
    *,
    entry_id: str,
    comment_count: int | None = None,
) -> MediaCommentsResult:
    """Parse KAF ``get-tabs`` JSON response into :class:`MediaCommentsResult`."""

    if not isinstance(payload, dict):
        raise ParseError(
            f"Unexpected comments response for media entry {entry_id}.",
            resource="media_comments",
            operation="comments",
        )
    html_parts: list[str] = []
    content_list = payload.get("content")
    if isinstance(content_list, list):
        for chunk in content_list:
            if isinstance(chunk, dict):
                fragment = chunk.get("content")
                if isinstance(fragment, str) and fragment:
                    html_parts.append(fragment)
    html_doc = "".join(html_parts)

    if "Comments are not allowed" in html_doc:
        return MediaCommentsResult(
            entry_id=entry_id,
            comments_enabled=False,
            comment_count=None,
            comments=[],
        )

    soup = BeautifulSoup(html_doc, "html.parser")
    wrapper = soup.select_one("#commentsWrapper")
    comments = _parse_comments_wrapper(wrapper) if wrapper is not None else []
    resolved_count = (
        comment_count if comment_count is not None else _count_comment_nodes(comments)
    )
    return MediaCommentsResult(
        entry_id=entry_id,
        comments_enabled=True,
        comment_count=resolved_count,
        comments=comments,
    )


def _parse_comments_wrapper(wrapper: Tag) -> list[MediaComment]:
    nodes: list[MediaComment] = []
    seen: set[int] = set()
    containers = wrapper.select(
        ":scope > div.comment, :scope > li.comment, "
        ":scope > .commentWrapper, :scope > [data-comment-id]"
    )
    if not containers:
        containers = wrapper.select("[data-comment-id], .commentWrapper, .comment-item")

    for el in containers:
        if id(el) in seen:
            continue
        seen.add(id(el))
        cid = _as_str(el.get("data-comment-id")) or _as_str(el.get("id"))
        author_el = el.select_one(".commentAuthor, .userLink, .author, .comment-author")
        date_el = el.select_one(".commentDate, .date, time, .comment-date")
        body_el = el.select_one(".commentText, .comment-body, .commentContent, p")
        body = (
            body_el.get_text(" ", strip=True)
            if body_el is not None
            else el.get_text(" ", strip=True)
        )
        if not body:
            continue

        replies: list[MediaComment] = []
        for rep in el.select(".replies > div, .commentReplies > div, .reply"):
            if id(rep) in seen:
                continue
            seen.add(id(rep))
            r_author = rep.select_one(".commentAuthor, .userLink, .author")
            r_date = rep.select_one(".commentDate, .date, time")
            r_body = rep.select_one(".commentText, .comment-body, p")
            r_text = (
                r_body.get_text(" ", strip=True)
                if r_body is not None
                else rep.get_text(" ", strip=True)
            )
            if r_text:
                replies.append(
                    MediaComment(
                        comment_id=_as_str(rep.get("data-comment-id"))
                        or _as_str(rep.get("id")),
                        author=r_author.get_text(strip=True) if r_author is not None else None,
                        created_text=(
                            r_date.get_text(strip=True) if r_date is not None else None
                        ),
                        body=r_text,
                    )
                )

        nodes.append(
            MediaComment(
                comment_id=cid,
                author=author_el.get_text(strip=True) if author_el is not None else None,
                created_text=date_el.get_text(strip=True) if date_el is not None else None,
                body=body,
                replies=replies,
            )
        )
    return nodes


def _count_comment_nodes(nodes: Iterable[MediaComment]) -> int:
    return sum(1 + _count_comment_nodes(node.replies) for node in nodes)


def select_caption_track(
    tracks: Sequence[MediaCaptionTrack],
    *,
    language: str | None = None,
) -> MediaCaptionTrack:
    """Select the requested (or default/first ready) caption track."""

    ready = [track for track in tracks if track.ready]
    candidates = ready or list(tracks)
    if not candidates:
        raise NotFoundError(
            "No caption tracks found.",
            resource="media_transcript",
            operation="transcript",
        )
    if language:
        needle = language.strip().casefold()
        for track in candidates:
            if (track.language_code or "").casefold() == needle or (
                track.language or ""
            ).casefold() == needle:
                return track
        available = ", ".join(
            f"{track.language or track.label or track.id} ({track.language_code or '?'})"
            for track in candidates
        )
        raise NotFoundError(
            f'No caption track matched language "{language}". Available: {available}',
            resource="media_transcript",
            operation="transcript",
        )
    for track in candidates:
        if track.is_default:
            return track
    return candidates[0]


def convert_caption(
    raw: str,
    *,
    source_format: str,
    target_format: TranscriptFormat,
) -> str:
    """Convert raw SRT/VTT/DFXP subtitle text to the requested output format."""

    text = raw.replace("\r\n", "\n").lstrip("\ufeff")
    if target_format == source_format:
        return text
    if target_format == "vtt":
        if source_format == "srt":
            converted = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", text)
            return "WEBVTT\n\n" + converted
        return text
    if target_format == "srt":
        if source_format == "vtt":
            lines = text.splitlines()
            if lines and lines[0].startswith("WEBVTT"):
                lines = lines[1:]
            body = "\n".join(lines).lstrip("\n")
            return re.sub(r"(\d{2}:\d{2}:\d{2})\.(\d{3})", r"\1,\2", body)
        return text
    if target_format == "txt":
        out_lines: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped == "WEBVTT" or stripped.startswith("NOTE "):
                continue
            if stripped.isdigit():
                continue
            if re.match(
                r"^\d{2}:\d{2}:\d{2}[.,]\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}[.,]\d{3}",
                stripped,
            ):
                continue
            cleaned = re.sub(r"<[^>]+>", "", stripped).strip()
            if cleaned:
                out_lines.append(cleaned)
        return "\n".join(out_lines) + ("\n" if out_lines else "")
    return text


def select_flavor(
    flavors: Sequence[MediaFlavor],
    query: str | None = None,
) -> MediaFlavor:
    """Choose a ready media flavor matching ``query`` or the highest-quality web flavor."""

    ready = [flavor for flavor in flavors if flavor.ready]
    if not ready:
        raise NotFoundError(
            "No ready media flavors found.",
            resource="media_flavor",
            operation="select_flavor",
        )
    if not query:
        web_flavors = [flavor for flavor in ready if flavor.is_web and not flavor.is_original]
        pool = web_flavors or ready
        return max(
            pool,
            key=lambda flavor: (
                flavor.height or 0,
                flavor.bitrate_kbps or 0,
                flavor.size_bytes or 0,
            ),
        )

    needle = query.strip().casefold()
    for flavor in ready:
        if flavor.id.casefold() == needle or (
            flavor.flavor_params_id is not None and str(flavor.flavor_params_id) == needle
        ):
            return flavor
    if needle in {"original", "source"}:
        for flavor in ready:
            if flavor.is_original or flavor.flavor_params_id == 0:
                return flavor
    height_match = re.fullmatch(r"(\d+)p?", needle)
    if height_match is not None:
        target_height = int(height_match.group(1))
        for flavor in ready:
            if flavor.height == target_height:
                return flavor
    for flavor in ready:
        if flavor.file_ext and flavor.file_ext.casefold() == needle:
            return flavor

    available = ", ".join(
        f"{flavor.id} ({flavor.height}p {flavor.file_ext})"
        if flavor.height
        else f"{flavor.id} ({flavor.file_ext})"
        for flavor in ready
    )
    raise NotFoundError(
        f'Flavor "{query}" not found among ready flavors: {available}',
        resource="media_flavor",
        operation="select_flavor",
    )


def _as_str(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes"}
    return False
