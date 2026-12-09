"""Pydantic models for MyCourseVille Kaltura Media Gallery resources."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...core.dates import parse_courseville_datetime
from ...core.refs import ResourceType
from ...core.resource import AddressableResource, CourseAddressableResource, Resource
from ..materials.models import DownloadResult

TranscriptFormat = Literal["srt", "vtt", "txt", "dfxp"]


class MediaFlavor(BaseModel):
    """One Kaltura media flavor asset (original source or transcoded variant)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    flavor_params_id: int | None = None
    width: int | None = None
    height: int | None = None
    bitrate_kbps: int | None = None
    frame_rate: float | None = None
    file_ext: str | None = None
    container_format: str | None = None
    video_codec_id: str | None = None
    size_bytes: int | None = None
    is_original: bool = False
    is_web: bool = False
    status: int | None = None
    tags: str | None = None

    @property
    def ready(self) -> bool:
        return self.status == 2


class MediaCaptionTrack(BaseModel):
    """One Kaltura caption/subtitle track associated with a media entry."""

    model_config = ConfigDict(extra="ignore")

    id: str
    label: str | None = None
    language: str | None = None
    language_code: str | None = None
    format_code: int | None = None
    format_name: str = "unknown"
    is_default: bool = False
    status: int | None = None
    file_ext: str | None = None
    size_bytes: int | None = None

    @property
    def ready(self) -> bool:
        return self.status in (None, 2)


class MediaAttachment(BaseModel):
    """One Kaltura attachment asset (such as a Zoom chat ``.txt`` file)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    filename: str | None = None
    title: str | None = None
    file_ext: str | None = None
    format_type: int | None = None
    size_bytes: int | None = None
    status: int | None = None

    @property
    def ready(self) -> bool:
        return self.status in (None, 2)


class MediaComment(BaseModel):
    """A comment (with optional nested replies) on a KAF media entry."""

    model_config = ConfigDict(extra="ignore")

    comment_id: str | None = None
    author: str | None = None
    created_text: str | None = None
    body: str
    replies: list[MediaComment] = Field(default_factory=list)


MediaComment.model_rebuild()


class MediaCommentsResult(Resource):
    """Comments state and thread nodes for one media entry."""

    entry_id: str
    comments_enabled: bool = True
    comment_count: int | None = None
    comments: list[MediaComment] = Field(default_factory=list)


class MediaTranscript(Resource):
    """Caption/transcript text fetched and formatted for one media entry."""

    entry_id: str
    available: bool = False
    format: TranscriptFormat = "txt"
    track: MediaCaptionTrack | None = None
    content: str | None = None
    attachments: list[MediaAttachment] = Field(default_factory=list)


class MediaStreamInfo(Resource):
    """Resolved playback/download stream URLs for one media entry."""

    entry_id: str
    flavor: MediaFlavor | None = None
    progressive_url: str | None = None
    original_download_url: str | None = None
    hls_url: str | None = None
    dash_url: str | None = None
    thumbnail_url: str | None = None


class MediaEntry(AddressableResource):
    """One Kaltura Media Gallery entry belonging to an enrolled course."""

    resource_kind = ResourceType.MEDIA

    cv_cid: int | None = Field(default=None, gt=0)
    entry_id: str
    category_id: str | None = None
    context_id: str | None = None
    title: str | None = None
    description: str | None = None
    media_type: str | None = None
    media_type_code: int | None = None
    duration: str | None = None
    duration_seconds: int | None = None
    ms_duration: int | None = None
    created_at: int | None = None
    updated_at: int | None = None
    owner: str | None = None
    owner_user_id: str | None = None
    creator_id: str | None = None
    plays: int | None = None
    views: int | None = None
    width: int | None = None
    height: int | None = None
    tags: str | None = None
    categories: str | None = None
    source_type: str | None = None
    thumbnail_url: str | None = None
    entry_url: str | None = None
    partner_id: str | None = None
    sub_partner_id: str | None = None
    cdn_url: str | None = None
    comments_enabled: bool = True
    comment_count: int | None = None
    has_captions: bool = False
    caption_count: int = 0
    flavors: list[MediaFlavor] = Field(default_factory=list)
    captions: list[MediaCaptionTrack] = Field(default_factory=list)
    attachments: list[MediaAttachment] = Field(default_factory=list)
    comments: list[MediaComment] = Field(default_factory=list)

    @property
    def reference_item_id(self) -> str:
        return self.entry_id

    @property
    def created_datetime(self) -> datetime | None:
        return parse_courseville_datetime(self.created_at)

    @property
    def updated_datetime(self) -> datetime | None:
        return parse_courseville_datetime(self.updated_at)


class MediaGalleryCollection(CourseAddressableResource):
    """The Media Gallery collection exposed for one enrolled course."""

    resource_kind = ResourceType.MEDIA_GALLERY
    collection_type: Literal["media_gallery"] = "media_gallery"
    category_id: str | None = None
    context_id: str | None = None
    channel_url: str | None = None
    source_url: str | None = None
    title: str | None = None
    available: bool = True
    total_count: int | None = None
    entries: list[MediaEntry] = Field(default_factory=list)


__all__ = [
    "DownloadResult",
    "MediaAttachment",
    "MediaCaptionTrack",
    "MediaComment",
    "MediaCommentsResult",
    "MediaEntry",
    "MediaFlavor",
    "MediaGalleryCollection",
    "MediaStreamInfo",
    "MediaTranscript",
    "TranscriptFormat",
]
