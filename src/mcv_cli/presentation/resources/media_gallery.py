from __future__ import annotations

from collections.abc import Iterable

from mcv_api.resources.media_gallery.models import (
    MediaAttachment,
    MediaCaptionTrack,
    MediaComment,
    MediaCommentsResult,
    MediaEntry,
    MediaFlavor,
    MediaGalleryCollection,
    MediaStreamInfo,
    MediaTranscript,
)
from rich.console import Group, RenderableType
from rich.text import Text

from ..common import fields_table, resource_ref
from ..tables import table_for


def render_media_entries(
    entries: Iterable[MediaEntry], *, detail: bool = False
) -> RenderableType:
    columns = ["Entry ID", "Title", "Type", "Duration", "Owner"]
    if detail:
        columns = ["Entry ID", "Ref", "Title", "Type", "Duration", "Owner", "Plays", "Caps", "Com"]
    rows = []
    for item in entries:
        caps = (
            str(item.caption_count)
            if item.caption_count > 0 or not item.has_captions
            else "yes"
        )
        com = (
            str(item.comment_count)
            if item.comment_count is not None
            else ("off" if not item.comments_enabled else "")
        )
        if detail:
            rows.append(
                (
                    item.entry_id,
                    resource_ref(item) or "",
                    item.title or "",
                    item.media_type or "",
                    item.duration or "",
                    item.owner or item.creator_id or "",
                    "" if item.plays is None else item.plays,
                    caps,
                    com,
                )
            )
        else:
            rows.append(
                (
                    item.entry_id,
                    item.title or "",
                    item.media_type or "",
                    item.duration or "",
                    item.owner or item.creator_id or "",
                )
            )
    return table_for(
        columns,
        rows,
        overflow_columns={"Ref"} if detail else None,
        no_wrap_columns={"Ref"} if detail else None,
    )


def render_media_entry(entry: MediaEntry, *, detail: bool = False) -> RenderableType:
    del detail
    dimensions = f"{entry.width}x{entry.height}" if entry.width and entry.height else None
    parts: list[RenderableType] = [
        fields_table(
            [
                ("ref", resource_ref(entry)),
                ("entry id", entry.entry_id),
                ("course", entry.cv_cid),
                ("title", entry.title),
                ("type", entry.media_type),
                ("duration", entry.duration),
                ("owner", entry.owner or entry.creator_id),
                ("created", entry.created_datetime or entry.created_at),
                ("updated", entry.updated_datetime or entry.updated_at),
                ("plays", entry.plays),
                ("views", entry.views),
                ("dimensions", dimensions),
                ("tags", entry.tags),
                ("description", entry.description),
                ("thumbnail", entry.thumbnail_url),
                ("entry url", entry.entry_url),
            ]
        )
    ]
    if entry.flavors:
        parts.extend(("", Text("Flavors", style="bold cyan"), _render_flavors(entry.flavors)))
    if entry.captions:
        parts.extend(("", Text("Captions", style="bold cyan"), _render_captions(entry.captions)))
    if entry.attachments:
        parts.extend(
            ("", Text("Attachments", style="bold cyan"), _render_attachments(entry.attachments))
        )
    if entry.comments or entry.comment_count is not None or not entry.comments_enabled:
        parts.extend(
            (
                "",
                Text("Comments", style="bold cyan"),
                *_comment_section(
                    comments_enabled=entry.comments_enabled,
                    comment_count=entry.comment_count,
                    comments=entry.comments,
                ),
            )
        )
    return Group(*parts)


def render_media_gallery_collections(
    items: Iterable[MediaGalleryCollection], *, detail: bool = False
) -> RenderableType:
    del detail
    return table_for(
        ("Course", "Title", "Entries", "Available"),
        (
            (
                item.cv_cid,
                item.title or "",
                len(item.entries),
                "yes" if item.available else "no",
            )
            for item in items
        ),
    )


def render_media_gallery_collection(
    collection: MediaGalleryCollection, *, detail: bool = False
) -> RenderableType:
    parts: list[RenderableType] = [
        fields_table(
            [
                ("ref", resource_ref(collection)),
                ("course", collection.cv_cid),
                ("title", collection.title),
                ("category id", collection.category_id),
                ("channel url", collection.channel_url),
                ("available", collection.available),
                ("total count", collection.total_count),
                ("entries", len(collection.entries)),
            ]
        )
    ]
    if not collection.available:
        parts.append("No media gallery is available for this course.")
    elif collection.entries:
        parts.append(render_media_entries(collection.entries, detail=detail))
    else:
        parts.append("No media entries.")
    return Group(*parts)


def render_media_transcript(
    transcript: MediaTranscript, *, detail: bool = False
) -> RenderableType:
    del detail
    track_label = None
    if transcript.track is not None:
        track_bits = [
            value
            for value in (
                transcript.track.label,
                transcript.track.language,
                transcript.track.id,
            )
            if value
        ]
        track_label = " | ".join(track_bits)
    parts: list[RenderableType] = [
        fields_table(
            [
                ("entry id", transcript.entry_id),
                ("available", transcript.available),
                ("format", transcript.format),
                ("track", track_label),
            ]
        )
    ]
    if not transcript.available or transcript.content is None:
        parts.append("No captions/transcripts available for this media entry.")
        if transcript.attachments:
            parts.extend(
                (
                    "",
                    Text(
                        "Attachments available (download with --attachment <id>):",
                        style="bold cyan",
                    ),
                    _render_attachments(transcript.attachments),
                )
            )
        return Group(*parts)
    parts.extend(("", Text(transcript.content)))
    return Group(*parts)


def render_media_comments(
    result: MediaCommentsResult, *, detail: bool = False
) -> RenderableType:
    del detail
    parts: list[RenderableType] = [
        fields_table(
            [
                ("entry id", result.entry_id),
                ("comments enabled", result.comments_enabled),
                ("comment count", result.comment_count),
            ]
        ),
        *_comment_section(
            comments_enabled=result.comments_enabled,
            comment_count=result.comment_count,
            comments=result.comments,
        ),
    ]
    return Group(*parts)


def render_media_stream_info(
    info: MediaStreamInfo, *, detail: bool = False
) -> RenderableType:
    del detail
    flavor_summary: str | None = None
    if info.flavor is not None:
        flavor_parts = [info.flavor.id]
        if info.flavor.width and info.flavor.height:
            flavor_parts.append(f"{info.flavor.width}x{info.flavor.height}")
        if info.flavor.file_ext:
            flavor_parts.append(info.flavor.file_ext)
        flavor_summary = " | ".join(flavor_parts)
    return fields_table(
        [
            ("entry id", info.entry_id),
            ("flavor", flavor_summary),
            ("progressive", info.progressive_url),
            ("original", info.original_download_url),
            ("hls", info.hls_url),
            ("dash", info.dash_url),
            ("thumbnail", info.thumbnail_url),
        ]
    )


def _render_flavors(flavors: Iterable[MediaFlavor]) -> RenderableType:
    return table_for(
        ("ID", "Size", "Bitrate", "Ext", "Original", "Web", "Ready"),
        (
            (
                flavor.id,
                f"{flavor.width}x{flavor.height}" if flavor.width and flavor.height else "",
                f"{flavor.bitrate_kbps} kbps" if flavor.bitrate_kbps is not None else "",
                flavor.file_ext or "",
                "yes" if flavor.is_original else "no",
                "yes" if flavor.is_web else "no",
                "yes" if flavor.ready else "no",
            )
            for flavor in flavors
        ),
    )


def _render_captions(captions: Iterable[MediaCaptionTrack]) -> RenderableType:
    return table_for(
        ("ID", "Language", "Label", "Format", "Default", "Ready"),
        (
            (
                track.id,
                track.language or track.language_code or "",
                track.label or "",
                track.format_name,
                "yes" if track.is_default else "no",
                "yes" if track.ready else "no",
            )
            for track in captions
        ),
    )


def _render_attachments(attachments: Iterable[MediaAttachment]) -> RenderableType:
    return table_for(
        ("ID", "Title", "Filename", "Ext", "Bytes"),
        (
            (
                item.id,
                item.title or "",
                item.filename or "",
                item.file_ext or "",
                "" if item.size_bytes is None else item.size_bytes,
            )
            for item in attachments
        ),
    )


def _comment_section(
    *,
    comments_enabled: bool,
    comment_count: int | None,
    comments: Iterable[MediaComment],
) -> list[RenderableType]:
    if not comments_enabled:
        return ["Comments are disabled for this media entry."]
    comment_list = list(comments)
    if not comment_list:
        if comment_count:
            return [f"{comment_count} comment(s) reported."]
        return ["No comments."]
    return _render_comment_nodes(comment_list)


def _render_comment_nodes(
    comments: Iterable[MediaComment], *, indent: str = ""
) -> list[RenderableType]:
    rendered: list[RenderableType] = []
    for comment in comments:
        author = comment.author or "Anonymous"
        created = f" ({comment.created_text})" if comment.created_text else ""
        rendered.append(Text(f"{indent}- {author}{created}: {comment.body}"))
        if comment.replies:
            rendered.extend(_render_comment_nodes(comment.replies, indent=f"{indent}  "))
    return rendered
