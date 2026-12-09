"""Read-only async client for MyCourseVille Kaltura Media Gallery."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import BinaryIO, Protocol, cast
from urllib.parse import urljoin, urlparse

import httpx

from ...core.errors import (
    AuthenticationRequired,
    DownloadError,
    NotFoundError,
    ParseError,
    TransportError,
    UpstreamError,
    ValidationError,
)
from ...core.filesystem import set_private_fd, set_private_file
from ...core.progress import ProgressLike
from ...core.transport import MCVTransport
from ...core.types import JsonObject, JsonValue
from .._base import ResourceClient
from ..materials.models import DownloadResult
from .endpoints import (
    KAF_BASE_URL,
    KALTURA_DEFAULT_CDN_URL,
    comments_tab_url,
    dash_manifest_url,
    detail_url,
    entry_url,
    hls_manifest_url,
    lti_launch_url,
    multirequest_url,
    original_download_manifest_url,
    progressive_manifest_url,
    service_action_url,
    service_index_url,
    stats_url,
    thumbnail_url,
)
from .models import (
    MediaAttachment,
    MediaCaptionTrack,
    MediaCommentsResult,
    MediaEntry,
    MediaGalleryCollection,
    MediaStreamInfo,
    MediaTranscript,
    TranscriptFormat,
)
from .parser import (
    KalturaBootstrap,
    convert_caption,
    format_duration,
    parse_attachment,
    parse_caption,
    parse_channel_cards,
    parse_channel_page_info,
    parse_channel_path,
    parse_comments_stats,
    parse_comments_tabs_payload,
    parse_endless_scroller_response,
    parse_entry_player_config,
    parse_kaf_lti_redirect,
    parse_lti_launch_payload,
    parse_media_entry_from_kaltura,
    select_caption_track,
    select_flavor,
)

_KAF_HOST = urlparse(KAF_BASE_URL).hostname or "kaf.mycourseville.com"
_DEFAULT_PARTNER_ID = "2910381"
_ENTRY_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_TRANSCRIPT_FORMATS = frozenset({"srt", "vtt", "txt", "dfxp"})


class _Digest(Protocol):
    def update(self, data: bytes, /) -> None: ...


class _ChannelSession:
    def __init__(
        self,
        *,
        cv_cid: int,
        context_id: str | None,
        category_id: str,
        channel_url: str,
        first_page_html: str,
    ) -> None:
        self.cv_cid = cv_cid
        self.context_id = context_id
        self.category_id = category_id
        self.channel_url = channel_url
        self.first_page_html = first_page_html


class MediaGalleryClient(ResourceClient):
    """Read-only client for MCV LTI Media Gallery, KAF channels, and Kaltura ``api_v3``."""

    def __init__(
        self,
        transport: MCVTransport,
        http_client: httpx.AsyncClient,
        *,
        download_client: httpx.AsyncClient,
        cache_sink: Callable[[object, str], None] | None = None,
    ) -> None:
        super().__init__(transport, http_client, cache_sink=cache_sink)
        self.download_client = download_client
        self._kaf_cookies: dict[str, str] = {}
        self._bootstrap: KalturaBootstrap | None = None

    async def list(self, cv_cid: int, *, enrich: bool = True) -> MediaGalleryCollection:
        """List all Media Gallery entries for ``cv_cid`` across paginated channel pages."""

        _validate_cv_cid(cv_cid, operation="list")
        session = await self._launch_course_gallery(cv_cid)
        total_count, scroller_path = parse_channel_page_info(session.first_page_html)
        items = parse_channel_cards(
            session.first_page_html,
            cv_cid=cv_cid,
            category_id=session.category_id,
            context_id=session.context_id,
        )
        seen_ids = {item.entry_id for item in items}

        if scroller_path and items:
            scroller_base = urljoin(f"{KAF_BASE_URL}/", scroller_path)
            page = 2
            while page <= 100:
                page_resp = await self._kaf_request(
                    "GET",
                    scroller_base,
                    params={"format": "ajax", "page": str(page)},
                    operation="list",
                )
                if page_resp.status_code >= 400:
                    break
                try:
                    payload = cast(JsonValue, page_resp.json())
                except ValueError:
                    break
                fragments = parse_endless_scroller_response(payload)
                if not fragments:
                    break
                added = 0
                for fragment in fragments:
                    for card in parse_channel_cards(
                        fragment,
                        cv_cid=cv_cid,
                        category_id=session.category_id,
                        context_id=session.context_id,
                    ):
                        if card.entry_id not in seen_ids:
                            seen_ids.add(card.entry_id)
                            items.append(card)
                            added += 1
                if added == 0:
                    break
                page += 1

        if enrich and items:
            items = await self._enrich_list_with_kaltura(session.category_id, items)

        collection = MediaGalleryCollection(
            cv_cid=cv_cid,
            category_id=session.category_id,
            context_id=session.context_id,
            channel_url=session.channel_url,
            source_url=detail_url(cv_cid),
            available=True,
            total_count=total_count if total_count is not None else len(items),
            entries=items,
        )
        return self.record_result(collection, detail_level="detail" if enrich else "summary")

    async def get(
        self,
        cv_cid: int,
        entry_id: str,
        *,
        include_comments: bool = False,
    ) -> MediaEntry:
        """Fetch full metadata, flavors, captions, attachments, and optional comments."""

        _validate_cv_cid(cv_cid, operation="get")
        _validate_entry_id(entry_id, operation="get")
        session = await self._launch_course_gallery(cv_cid)
        bootstrap, entry_html = await self._ensure_bootstrap(
            entry_id, session.category_id, operation="get"
        )
        results = await self._multirequest(
            bootstrap,
            [
                {"service": "media", "action": "get", "entryId": entry_id},
                {
                    "service": "flavorAsset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                },
                {
                    "service": "caption_captionasset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                },
                {
                    "service": "attachment_attachmentasset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                },
            ],
            operation="get",
        )
        media_raw = _expect_kaltura_object(results[0], entry_id=entry_id, operation="get")
        flavors_raw = _kaltura_objects(results[1])
        captions_raw = _kaltura_objects(results[2])
        attachments_raw = _kaltura_objects(results[3])

        entry = parse_media_entry_from_kaltura(
            media_raw,
            flavors_raw=flavors_raw,
            captions_raw=captions_raw,
            attachments_raw=attachments_raw,
            cv_cid=cv_cid,
            entry_id=entry_id,
            category_id=session.category_id,
            context_id=session.context_id,
            bootstrap=bootstrap,
            entry_html=entry_html,
        )

        if include_comments:
            comments_result = await self._comments_for_session(
                session.category_id, entry_id
            )
            entry = entry.model_copy(
                update={
                    "comments_enabled": comments_result.comments_enabled,
                    "comment_count": comments_result.comment_count,
                    "comments": comments_result.comments,
                }
            )
        return self.record_result(entry, detail_level="detail")

    async def comments(self, cv_cid: int, entry_id: str) -> MediaCommentsResult:
        """Fetch comments and reply threads for a media entry."""

        _validate_cv_cid(cv_cid, operation="comments")
        _validate_entry_id(entry_id, operation="comments")
        session = await self._launch_course_gallery(cv_cid)
        return await self._comments_for_session(session.category_id, entry_id)

    async def transcript(
        self,
        cv_cid: int,
        entry_id: str,
        *,
        format: TranscriptFormat = "txt",
        language: str | None = None,
    ) -> MediaTranscript | None:
        """Fetch and format captions for ``entry_id``, or return ``None`` if none exist."""

        _validate_cv_cid(cv_cid, operation="transcript")
        _validate_entry_id(entry_id, operation="transcript")
        if format not in _TRANSCRIPT_FORMATS:
            raise ValidationError(
                f'Unsupported transcript format "{format}". Expected srt, vtt, txt, or dfxp.',
                resource="media_transcript",
                operation="transcript",
            )

        session = await self._launch_course_gallery(cv_cid)
        bootstrap, _ = await self._ensure_bootstrap(
            entry_id, session.category_id, operation="transcript"
        )
        results = await self._multirequest(
            bootstrap,
            [
                {
                    "service": "caption_captionasset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                },
                {
                    "service": "attachment_attachmentasset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                },
            ],
            operation="transcript",
        )
        tracks = [parse_caption(item) for item in _kaltura_objects(results[0])]
        attachments = [parse_attachment(item) for item in _kaltura_objects(results[1])]
        if not tracks:
            return None

        selected = select_caption_track(tracks, language=language)
        raw_content = await self._fetch_caption_content(bootstrap, selected)
        formatted = convert_caption(
            raw_content,
            source_format=selected.format_name,
            target_format=format,
        )
        return MediaTranscript(
            entry_id=entry_id,
            available=True,
            format=format,
            track=selected,
            content=formatted,
            attachments=attachments,
        )

    async def attachments(self, cv_cid: int, entry_id: str) -> list[MediaAttachment]:
        """List Kaltura attachment assets (such as Zoom chat transcripts) for ``entry_id``."""

        _validate_cv_cid(cv_cid, operation="attachments")
        _validate_entry_id(entry_id, operation="attachments")
        session = await self._launch_course_gallery(cv_cid)
        bootstrap, _ = await self._ensure_bootstrap(
            entry_id, session.category_id, operation="attachments"
        )
        results = await self._multirequest(
            bootstrap,
            [
                {
                    "service": "attachment_attachmentasset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                }
            ],
            operation="attachments",
        )
        return [parse_attachment(item) for item in _kaltura_objects(results[0])]

    async def stream_urls(
        self,
        cv_cid: int,
        entry_id: str,
        *,
        flavor: str | None = None,
    ) -> MediaStreamInfo:
        """Resolve progressive, original, HLS, DASH, and thumbnail URLs for ``entry_id``."""

        entry = await self.get(cv_cid, entry_id)
        selected = select_flavor(entry.flavors, flavor)
        partner_id = entry.partner_id or (
            self._bootstrap.partner_id if self._bootstrap is not None else _DEFAULT_PARTNER_ID
        )
        sub_partner_id = entry.sub_partner_id or f"{partner_id}00"
        cdn_url = entry.cdn_url or (
            self._bootstrap.cdn_url if self._bootstrap is not None else KALTURA_DEFAULT_CDN_URL
        )

        manifest_url = progressive_manifest_url(
            cdn_url, partner_id, sub_partner_id, entry_id, selected.id
        )
        progressive_url = await self._resolve_progressive_url(manifest_url, selected.id)
        web_flavor_ids = [item.id for item in entry.flavors if item.ready and item.is_web]
        if not web_flavor_ids:
            web_flavor_ids = [selected.id]

        return MediaStreamInfo(
            entry_id=entry_id,
            flavor=selected,
            progressive_url=progressive_url,
            original_download_url=original_download_manifest_url(
                cdn_url, partner_id, sub_partner_id, entry_id
            ),
            hls_url=hls_manifest_url(
                cdn_url,
                partner_id,
                sub_partner_id,
                entry_id,
                flavor_ids=web_flavor_ids,
            ),
            dash_url=dash_manifest_url(
                cdn_url,
                partner_id,
                sub_partner_id,
                entry_id,
                ks=self._bootstrap.ks if self._bootstrap is not None else None,
            ),
            thumbnail_url=entry.thumbnail_url,
        )

    async def download(
        self,
        cv_cid: int,
        entry_id: str,
        output: Path | None = None,
        *,
        flavor: str | None = None,
        force: bool = False,
        progress: ProgressLike | None = None,
    ) -> DownloadResult:
        """Download the selected progressive video/audio flavor to ``output``."""

        stream_info = await self.stream_urls(cv_cid, entry_id, flavor=flavor)
        selected = stream_info.flavor
        if selected is None or not stream_info.progressive_url:
            raise DownloadError(
                f"No downloadable stream URL available for entry {entry_id}.",
                operation="download",
            )
        ext = _safe_filename_part(selected.file_ext or "mp4")
        default_name = f"{_safe_filename_part(entry_id)}_{_safe_filename_part(selected.id)}.{ext}"
        dest = output or Path(default_name)
        return await self._download_to_path(
            stream_info.progressive_url,
            dest,
            force=force,
            progress=progress,
            expected_bytes=selected.size_bytes,
            progress_description=f"Downloading {entry_id}",
            operation="download",
        )

    async def download_thumbnail(
        self,
        cv_cid: int,
        entry_id: str,
        output: Path | None = None,
        *,
        width: int | None = None,
        height: int | None = None,
        second: int | None = None,
        slices: int | None = None,
        force: bool = False,
    ) -> DownloadResult:
        """Download a thumbnail JPEG (optionally resized, at a timestamp, or filmstrip)."""

        _validate_thumbnail_params(width=width, height=height, second=second, slices=slices)
        entry = await self.get(cv_cid, entry_id)
        partner_id = entry.partner_id or _DEFAULT_PARTNER_ID
        sub_partner_id = entry.sub_partner_id or f"{partner_id}00"

        if (
            any(param is not None for param in (width, height, second, slices))
            or not entry.thumbnail_url
        ):
            target_url = thumbnail_url(
                partner_id,
                sub_partner_id,
                entry_id,
                width=width,
                height=height,
                second=second,
                slices=slices,
            )
        else:
            target_url = entry.thumbnail_url

        dest = output or Path(f"{_safe_filename_part(entry_id)}_thumb.jpg")
        return await self._download_to_path(
            target_url,
            dest,
            force=force,
            operation="download_thumbnail",
        )

    async def download_attachment(
        self,
        cv_cid: int,
        entry_id: str,
        attachment_id: str,
        output: Path | None = None,
        *,
        force: bool = False,
    ) -> DownloadResult:
        """Download a Kaltura attachment asset (such as Zoom chat ``.txt``) to ``output``."""

        _validate_cv_cid(cv_cid, operation="download_attachment")
        _validate_entry_id(entry_id, operation="download_attachment")
        if not isinstance(attachment_id, str) or not attachment_id.strip():
            raise ValidationError(
                "Attachment id must be a non-empty string.",
                resource="media_attachment",
                operation="download_attachment",
            )

        session = await self._launch_course_gallery(cv_cid)
        bootstrap, _ = await self._ensure_bootstrap(
            entry_id, session.category_id, operation="download_attachment"
        )
        results = await self._multirequest(
            bootstrap,
            [
                {
                    "service": "attachment_attachmentasset",
                    "action": "list",
                    "filter:entryIdEqual": entry_id,
                }
            ],
            operation="download_attachment",
        )
        attachments = [parse_attachment(item) for item in _kaltura_objects(results[0])]
        selected = next(
            (item for item in attachments if item.id == attachment_id),
            None,
        )
        if selected is None:
            raise NotFoundError(
                f"Attachment {attachment_id} was not found for media entry {entry_id}.",
                resource="media_attachment",
                operation="download_attachment",
            )

        resp = await self._kaltura_request(
            "POST",
            service_action_url("attachment_attachmentasset", "getUrl", bootstrap.service_url),
            data={"format": "1", "ks": bootstrap.ks, "id": selected.id},
            operation="download_attachment",
        )
        if resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                "Kaltura session expired while resolving attachment URL.",
                operation="download_attachment",
            )
        if resp.status_code >= 400:
            raise DownloadError(
                f"Failed to resolve attachment URL (HTTP {resp.status_code}).",
                operation="download_attachment",
            )
        try:
            url_payload = cast(JsonValue, resp.json())
        except ValueError as exc:
            raise UpstreamError(
                "Kaltura returned non-JSON attachment URL payload.",
                resource="media_attachment",
                operation="download_attachment",
            ) from exc

        if isinstance(url_payload, dict) and url_payload.get("objectType") == "KalturaAPIException":
            raise UpstreamError(
                f"Kaltura API error ({url_payload.get('code')}): {url_payload.get('message')}",
                resource="media_attachment",
                operation="download_attachment",
            )
        if not isinstance(url_payload, str) or not url_payload.startswith(("http://", "https://")):
            raise DownloadError(
                f"Kaltura returned an invalid download URL for attachment {attachment_id}.",
                operation="download_attachment",
            )

        fallback_ext = selected.file_ext or "bin"
        default_name = _safe_filename_part(
            selected.filename or f"{entry_id}_{selected.id}.{fallback_ext}"
        )
        dest = output or Path(default_name)
        return await self._download_to_path(
            url_payload,
            dest,
            force=force,
            operation="download_attachment",
        )

    async def _launch_course_gallery(self, cv_cid: int) -> _ChannelSession:
        self._kaf_cookies.clear()
        self._bootstrap = None
        try:
            payload = await self.post_json(
                lti_launch_url(),
                data={"cid": str(cv_cid), "tool": "media_gallery", "toolparam": ""},
            )
        except UpstreamError as exc:
            if isinstance(exc.details, Mapping) and exc.details.get("status_code") in {401, 403}:
                raise AuthenticationRequired(
                    "The MyCourseVille session expired; run mcv auth login again.",
                    operation="launch",
                ) from exc
            raise

        form = parse_lti_launch_payload(payload, cv_cid=cv_cid)
        lti_resp = await self._kaf_request(
            "POST",
            form.action,
            data=form.fields,
            operation="launch",
        )
        if lti_resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                f"KAF LTI authentication failed for course {cv_cid}.",
                operation="launch",
            )
        if lti_resp.status_code >= 400:
            raise UpstreamError(
                f"KAF LTI handshake failed for course {cv_cid} (HTTP {lti_resp.status_code}).",
                details={"cv_cid": cv_cid, "status_code": lti_resp.status_code},
                resource="media_gallery",
                operation="launch",
            )

        channel_path = parse_kaf_lti_redirect(lti_resp.text, cv_cid=cv_cid)
        channel_url = urljoin(f"{KAF_BASE_URL}/", channel_path)
        chan_resp = await self._kaf_request("GET", channel_url, operation="launch")
        if chan_resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                f"KAF denied access to channel for course {cv_cid}.",
                operation="launch",
            )
        if chan_resp.status_code >= 400:
            raise UpstreamError(
                f"KAF failed to load channel for course {cv_cid} (HTTP {chan_resp.status_code}).",
                details={"cv_cid": cv_cid, "status_code": chan_resp.status_code},
                resource="media_gallery",
                operation="launch",
            )
        if "Access Denied" in chan_resp.text:
            raise AuthenticationRequired(
                f"KAF denied access to channel for course {cv_cid}.",
                operation="launch",
            )

        context_id, category_id = parse_channel_path(channel_path)
        return _ChannelSession(
            cv_cid=cv_cid,
            context_id=context_id,
            category_id=category_id,
            channel_url=channel_url,
            first_page_html=chan_resp.text,
        )

    async def _ensure_bootstrap(
        self,
        entry_id: str,
        category_id: str,
        *,
        operation: str,
    ) -> tuple[KalturaBootstrap, str]:
        url = entry_url(entry_id, category_id)
        resp = await self._kaf_request("GET", url, operation=operation)
        if resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                f"KAF denied access to media entry {entry_id}.",
                operation=operation,
            )
        if resp.status_code == 404:
            raise NotFoundError(
                f"Media entry {entry_id} was not found.",
                resource="media",
                operation=operation,
            )
        if resp.status_code >= 400:
            raise UpstreamError(
                f"Failed to load KAF entry {entry_id} (HTTP {resp.status_code}).",
                details={"entry_id": entry_id, "status_code": resp.status_code},
                resource="media",
                operation=operation,
            )

        bootstrap = parse_entry_player_config(resp.text, entry_id=entry_id)
        self._bootstrap = bootstrap
        return bootstrap, resp.text

    async def _multirequest(
        self,
        bootstrap: KalturaBootstrap,
        calls: Sequence[Mapping[str, str]],
        *,
        operation: str,
    ) -> list[JsonValue]:
        payload: dict[str, str] = {"format": "1", "ks": bootstrap.ks}
        for idx, call in enumerate(calls, start=1):
            for key, value in call.items():
                payload[f"{idx}[{key}]"] = value

        resp = await self._kaltura_request(
            "POST",
            multirequest_url(bootstrap.service_url),
            data=payload,
            operation=operation,
        )
        if resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                "Kaltura session rejected the API request.",
                operation=operation,
            )
        if resp.status_code >= 400:
            raise UpstreamError(
                f"Kaltura API multirequest failed (HTTP {resp.status_code}).",
                details={"status_code": resp.status_code},
                resource="kaltura",
                operation=operation,
            )
        try:
            data = cast(JsonValue, resp.json())
        except ValueError as exc:
            raise ParseError(
                "Kaltura API returned a non-JSON multirequest response.",
                resource="kaltura",
                operation=operation,
            ) from exc

        if isinstance(data, dict) and data.get("objectType") == "KalturaAPIException":
            code = str(data.get("code") or "")
            if code in {"INVALID_KS", "EXPIRED_KS"}:
                raise AuthenticationRequired(
                    f"Kaltura session expired ({code}).",
                    operation=operation,
                )
            raise UpstreamError(
                f"Kaltura API error ({code}): {data.get('message')}",
                details={"code": code},
                resource="kaltura",
                operation=operation,
            )
        if not isinstance(data, list) or len(data) < len(calls):
            raise ParseError(
                "Unexpected Kaltura multirequest response shape.",
                resource="kaltura",
                operation=operation,
            )
        return data

    async def _enrich_list_with_kaltura(
        self,
        category_id: str,
        items: list[MediaEntry],
    ) -> list[MediaEntry]:
        bootstrap = self._bootstrap
        if bootstrap is None:
            bootstrap, _ = await self._ensure_bootstrap(
                items[0].entry_id, category_id, operation="list"
            )

        media_map: dict[str, Mapping[str, object]] = {}
        caption_counts: dict[str, int] = {}

        chunk_size = 10
        for start in range(0, len(items), chunk_size):
            chunk = items[start : start + chunk_size]
            calls: list[dict[str, str]] = []
            for item in chunk:
                calls.append({"service": "media", "action": "get", "entryId": item.entry_id})
                calls.append(
                    {
                        "service": "caption_captionasset",
                        "action": "list",
                        "filter:entryIdEqual": item.entry_id,
                    }
                )
            results = await self._multirequest(bootstrap, calls, operation="list")
            for idx, item in enumerate(chunk):
                media_res = results[idx * 2]
                cap_res = results[idx * 2 + 1]
                if (
                    isinstance(media_res, dict)
                    and media_res.get("objectType") != "KalturaAPIException"
                    and "id" in media_res
                ):
                    media_map[item.entry_id] = media_res
                if isinstance(cap_res, dict):
                    objs = cap_res.get("objects")
                    raw_total = cap_res.get("totalCount")
                    if isinstance(raw_total, int) and not isinstance(raw_total, bool):
                        caption_counts[item.entry_id] = raw_total
                    elif isinstance(objs, list):
                        caption_counts[item.entry_id] = len(objs)

        enriched: list[MediaEntry] = []
        for item in items:
            raw_media = media_map.get(item.entry_id)
            if raw_media is None:
                enriched.append(
                    item.model_copy(
                        update={
                            "partner_id": bootstrap.partner_id,
                            "sub_partner_id": bootstrap.sub_partner_id,
                            "cdn_url": bootstrap.cdn_url,
                        }
                    )
                )
                continue
            cap_count = caption_counts.get(item.entry_id, 0)
            dur_val = raw_media.get("duration")
            dur_sec = (
                dur_val
                if isinstance(dur_val, int) and not isinstance(dur_val, bool)
                else item.duration_seconds
            )
            created_val = raw_media.get("createdAt")
            created_ts = (
                created_val
                if isinstance(created_val, int) and not isinstance(created_val, bool)
                else item.created_at
            )
            updated_val = raw_media.get("updatedAt")
            updated_ts = (
                updated_val
                if isinstance(updated_val, int) and not isinstance(updated_val, bool)
                else item.updated_at
            )
            creator_id = _str_or_none(raw_media.get("creatorId"))
            owner_user_id = _str_or_none(raw_media.get("userId"))
            enriched.append(
                item.model_copy(
                    update={
                        "title": _str_or_none(raw_media.get("name")) or item.title,
                        "description": _str_or_none(raw_media.get("description")),
                        "duration": item.duration or format_duration(dur_sec),
                        "duration_seconds": dur_sec,
                        "ms_duration": _int_or_none(raw_media.get("msDuration")),
                        "created_at": created_ts,
                        "updated_at": updated_ts,
                        "owner": item.owner or creator_id or owner_user_id,
                        "owner_user_id": owner_user_id,
                        "creator_id": creator_id,
                        "plays": _int_or_none(raw_media.get("plays")),
                        "views": _int_or_none(raw_media.get("views")),
                        "width": _int_or_none(raw_media.get("width")),
                        "height": _int_or_none(raw_media.get("height")),
                        "tags": _str_or_none(raw_media.get("tags")),
                        "categories": _str_or_none(raw_media.get("categories")),
                        "source_type": _str_or_none(raw_media.get("sourceType")),
                        "thumbnail_url": _str_or_none(raw_media.get("thumbnailUrl"))
                        or item.thumbnail_url,
                        "partner_id": bootstrap.partner_id,
                        "sub_partner_id": bootstrap.sub_partner_id,
                        "cdn_url": bootstrap.cdn_url,
                        "has_captions": cap_count > 0,
                        "caption_count": cap_count,
                    }
                )
            )
        return enriched

    async def _comments_for_session(
        self,
        category_id: str,
        entry_id: str,
    ) -> MediaCommentsResult:
        comment_count: int | None = None
        stats_resp = await self._kaf_request(
            "GET",
            stats_url(entry_id),
            params={"format": "ajax"},
            operation="comments",
        )
        if stats_resp.status_code == 200:
            comment_count = parse_comments_stats(stats_resp.text)

        tabs_resp = await self._kaf_request(
            "GET",
            comments_tab_url(entry_id, category_id),
            operation="comments",
        )
        if tabs_resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                f"KAF denied access to comments for entry {entry_id}.",
                operation="comments",
            )
        if tabs_resp.status_code == 404:
            raise NotFoundError(
                f"Media entry {entry_id} was not found.",
                resource="media_comments",
                operation="comments",
            )
        if tabs_resp.status_code >= 400:
            raise UpstreamError(
                f"Failed to fetch comments for {entry_id} (HTTP {tabs_resp.status_code}).",
                details={"entry_id": entry_id, "status_code": tabs_resp.status_code},
                resource="media_comments",
                operation="comments",
            )
        try:
            payload = cast(JsonValue, tabs_resp.json())
        except ValueError as exc:
            raise ParseError(
                f"KAF returned non-JSON comments response for {entry_id}.",
                resource="media_comments",
                operation="comments",
            ) from exc
        return parse_comments_tabs_payload(
            payload,
            entry_id=entry_id,
            comment_count=comment_count,
        )

    async def _fetch_caption_content(
        self,
        bootstrap: KalturaBootstrap,
        track: MediaCaptionTrack,
    ) -> str:
        url_resp = await self._kaltura_request(
            "POST",
            service_action_url("caption_captionasset", "getUrl", bootstrap.service_url),
            data={"format": "1", "ks": bootstrap.ks, "id": track.id},
            operation="transcript",
        )
        if url_resp.status_code == 200:
            try:
                caption_url = cast(JsonValue, url_resp.json())
            except ValueError:
                caption_url = None
            if isinstance(caption_url, str) and caption_url.startswith(("http://", "https://")):
                cap_resp = await self._download_get_following_redirects(
                    caption_url, operation="transcript"
                )
                if cap_resp.status_code == 200:
                    return cap_resp.text

        serve_resp = await self._kaltura_request(
            "GET",
            service_index_url(bootstrap.service_url),
            params={
                "service": "caption_captionasset",
                "action": "serve",
                "captionAssetId": track.id,
                "ks": bootstrap.ks,
            },
            operation="transcript",
        )
        if serve_resp.status_code in {401, 403}:
            raise AuthenticationRequired(
                f"Kaltura denied access to caption track {track.id}.",
                operation="transcript",
            )
        if serve_resp.status_code >= 400:
            raise UpstreamError(
                f"Failed to download caption track {track.id} (HTTP {serve_resp.status_code}).",
                details={"track_id": track.id, "status_code": serve_resp.status_code},
                resource="media_transcript",
                operation="transcript",
            )
        return serve_resp.text

    async def _resolve_progressive_url(self, manifest_url: str, flavor_id: str) -> str:
        try:
            response = await self.download_client.get(
                manifest_url,
                headers={"Referer": f"{KAF_BASE_URL}/"},
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise TransportError(
                f"Failed to resolve playManifest for flavor {flavor_id}: {exc}",
                resource="kaltura",
                operation="stream_urls",
                retryable=True,
            ) from exc

        if response.is_redirect:
            location = response.headers.get("location")
            if location:
                return urljoin(manifest_url, location)
        if response.status_code == 200:
            return manifest_url
        if response.status_code in {401, 403}:
            raise AuthenticationRequired(
                f"Kaltura denied access to playManifest for flavor {flavor_id}.",
                operation="stream_urls",
            )
        if response.status_code == 404:
            raise NotFoundError(
                f"Play manifest for flavor {flavor_id} was not found.",
                resource="media_flavor",
                operation="stream_urls",
            )
        raise UpstreamError(
            f"Failed to resolve playManifest for flavor {flavor_id} (HTTP {response.status_code}).",
            details={"flavor_id": flavor_id, "status_code": response.status_code},
            resource="kaltura",
            operation="stream_urls",
        )

    async def _download_to_path(
        self,
        url: str,
        output: Path,
        *,
        force: bool = False,
        progress: ProgressLike | None = None,
        expected_bytes: int | None = None,
        progress_description: str = "Downloading media",
        operation: str,
    ) -> DownloadResult:
        if output.exists() and not force:
            raise DownloadError(
                f"Refusing to overwrite existing file: {output}",
                operation=operation,
            )
        if not output.parent.exists():
            raise DownloadError(
                f"Output directory does not exist: {output.parent}",
                operation=operation,
            )

        temporary_path: Path | None = None
        digest = hashlib.sha256()
        try:
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{output.name}.", suffix=".part", dir=output.parent
            )
            set_private_fd(fd)
            temporary_path = Path(temporary_name)
            with os.fdopen(fd, "wb") as destination:
                total = await self._stream_to_file(
                    url,
                    destination,
                    digest,
                    progress=progress,
                    expected_bytes=expected_bytes,
                    progress_description=progress_description,
                    operation=operation,
                )
            os.replace(temporary_path, output)
            temporary_path = None
            set_private_file(output)
            return DownloadResult(path=str(output), bytes=total, sha256=digest.hexdigest())
        except (AuthenticationRequired, DownloadError):
            raise
        except httpx.HTTPError as exc:
            raise DownloadError(
                f"The media download request failed: {exc}",
                operation=operation,
            ) from exc
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    async def _stream_to_file(
        self,
        url: str,
        destination: BinaryIO,
        digest: _Digest,
        *,
        progress: ProgressLike | None,
        expected_bytes: int | None,
        progress_description: str,
        operation: str,
    ) -> int:
        current_url = url
        total = 0
        for _ in range(6):
            parsed = urlparse(current_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise DownloadError(
                    "Invalid media download URL returned upstream.",
                    operation=operation,
                )
            async with self.download_client.stream(
                "GET", current_url, follow_redirects=False
            ) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise DownloadError(
                            "The media download redirect had no location.",
                            operation=operation,
                        )
                    current_url = urljoin(current_url, location)
                    continue
                if response.status_code in {401, 403}:
                    raise AuthenticationRequired(
                        "Media download authorization failed or signed URL expired.",
                        operation=operation,
                    )
                if response.status_code >= 400:
                    raise DownloadError(
                        f"Media download failed with HTTP {response.status_code}.",
                        operation=operation,
                    )

                content_length = response.headers.get("content-length")
                task_total = (
                    int(content_length)
                    if content_length and content_length.isdigit()
                    else expected_bytes
                )
                task_id = (
                    progress.add_task(progress_description, total=task_total)
                    if progress is not None
                    else None
                )
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if not chunk:
                        continue
                    destination.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
                    if progress is not None:
                        progress.advance(task_id, len(chunk))
                return total
        raise DownloadError(
            "The media download exceeded the redirect limit.",
            operation=operation,
        )

    async def _kaf_request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        operation: str,
    ) -> httpx.Response:
        current_method = method.upper()
        current_url = url
        current_params = params
        current_data = data

        for _ in range(6):
            headers: dict[str, str] = {}
            parsed = urlparse(current_url)
            is_kaf = parsed.hostname == _KAF_HOST
            if is_kaf and self._kaf_cookies:
                headers["Cookie"] = "; ".join(
                    f"{key}={value}" for key, value in self._kaf_cookies.items()
                )
            try:
                response = await self.download_client.request(
                    current_method,
                    current_url,
                    params=current_params,
                    data=current_data,
                    headers=headers,
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                raise TransportError(
                    f"KAF request failed for {current_method} {parsed.path or '/'}: {exc}",
                    resource="kaf",
                    operation=operation,
                    retryable=True,
                ) from exc

            if is_kaf:
                self._capture_and_scrub_kaf_cookies(response)

            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    return response
                next_url = urljoin(current_url, location)
                if response.status_code in {301, 302, 303}:
                    current_method = "GET"
                    current_data = None
                    current_params = None
                current_url = next_url
                continue
            return response

        raise UpstreamError(
            "KAF request exceeded redirect limit.",
            resource="kaf",
            operation=operation,
        )

    async def _kaltura_request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        operation: str,
    ) -> httpx.Response:
        parsed = urlparse(url)
        try:
            return await self.download_client.request(
                method.upper(),
                url,
                params=params,
                data=data,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise TransportError(
                f"Kaltura request failed for {method.upper()} {parsed.path or '/'}: {exc}",
                resource="kaltura",
                operation=operation,
                retryable=True,
            ) from exc

    async def _download_get_following_redirects(
        self,
        url: str,
        *,
        operation: str,
    ) -> httpx.Response:
        current_url = url
        for _ in range(6):
            try:
                response = await self.download_client.get(
                    current_url, follow_redirects=False
                )
            except httpx.HTTPError as exc:
                raise TransportError(
                    f"Download GET failed: {exc}",
                    resource="kaltura",
                    operation=operation,
                    retryable=True,
                ) from exc
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    return response
                current_url = urljoin(current_url, location)
                continue
            return response
        raise UpstreamError(
            "Download GET exceeded redirect limit.",
            resource="kaltura",
            operation=operation,
        )

    def _capture_and_scrub_kaf_cookies(self, response: httpx.Response) -> None:
        temp_jar = httpx.Cookies()
        temp_jar.extract_cookies(response)
        for cookie in temp_jar.jar:
            if cookie.name and cookie.value is not None:
                self._kaf_cookies[cookie.name] = cookie.value
                try:
                    self.download_client.cookies.delete(
                        cookie.name, domain=cookie.domain, path=cookie.path
                    )
                except KeyError:
                    pass


def _expect_kaltura_object(
    value: JsonValue,
    *,
    entry_id: str,
    operation: str,
) -> JsonObject:
    if not isinstance(value, dict):
        raise ParseError(
            f"Unexpected Kaltura media response for entry {entry_id}.",
            resource="media",
            operation=operation,
        )
    if value.get("objectType") == "KalturaAPIException":
        code = str(value.get("code") or "")
        message = str(value.get("message") or "")
        if code in {"ENTRY_ID_NOT_FOUND", "INVALID_ENTRY_ID"} or "NOT_FOUND" in code:
            raise NotFoundError(
                f"Media entry {entry_id} was not found.",
                resource="media",
                operation=operation,
            )
        if code in {"INVALID_KS", "EXPIRED_KS"}:
            raise AuthenticationRequired(
                f"Kaltura session expired ({code}).",
                operation=operation,
            )
        raise UpstreamError(
            f"Media entry {entry_id} error ({code}): {message}",
            details={"entry_id": entry_id, "code": code},
            resource="media",
            operation=operation,
        )
    return value


def _kaltura_objects(value: JsonValue) -> list[JsonObject]:
    if not isinstance(value, dict):
        return []
    raw_objects = value.get("objects")
    if not isinstance(raw_objects, list):
        return []
    return [item for item in raw_objects if isinstance(item, dict)]


def _validate_cv_cid(cv_cid: int, *, operation: str) -> None:
    if isinstance(cv_cid, bool) or not isinstance(cv_cid, int) or cv_cid <= 0:
        raise ValidationError(
            "Course id must be a positive integer.",
            resource="media_gallery",
            operation=operation,
        )


def _validate_entry_id(entry_id: str, *, operation: str) -> None:
    if not isinstance(entry_id, str) or not _ENTRY_ID_RE.fullmatch(entry_id):
        raise ValidationError(
            "Media entry id must be a non-empty alphanumeric/underscore/hyphen string.",
            resource="media",
            operation=operation,
        )


def _validate_thumbnail_params(
    *,
    width: int | None,
    height: int | None,
    second: int | None,
    slices: int | None,
) -> None:
    for name, value in (("width", width), ("height", height), ("slices", slices)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
        ):
            raise ValidationError(
                f"Thumbnail {name} must be a positive integer.",
                resource="media",
                operation="download_thumbnail",
            )
    if second is not None and (
        isinstance(second, bool) or not isinstance(second, int) or second < 0
    ):
        raise ValidationError(
            "Thumbnail second must be a non-negative integer.",
            resource="media",
            operation="download_thumbnail",
        )


def _safe_filename_part(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    name = _INVALID_FILENAME_CHARS.sub("_", name).strip(" .")
    if not name or name in {".", ".."}:
        return "media"
    return name


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value
