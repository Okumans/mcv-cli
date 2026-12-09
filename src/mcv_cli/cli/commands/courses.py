from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import cast

import typer
from mcv_api.core.filesystem import set_private_fd, set_private_file
from mcv_api.core.refs import ResourceType, ref_for_resource
from mcv_api.resources.about.models import CourseAbout
from mcv_api.resources.announcements.models import Announcement
from mcv_api.resources.assignments.models import Assignment
from mcv_api.resources.courses.models import Course
from mcv_api.resources.groups.models import StudentGroup
from mcv_api.resources.materials.models import (
    ArchiveFormat,
    ArchiveResult,
    DownloadResult,
    Material,
    MaterialFolder,
)
from mcv_api.resources.media_gallery.models import (
    MediaCommentsResult,
    MediaEntry,
    MediaGalleryCollection,
    MediaStreamInfo,
    MediaTranscript,
    TranscriptFormat,
)
from mcv_api.resources.meetings.models import MeetingCollection, OnlineMeeting
from mcv_api.resources.playlists.models import PlaylistCollection
from mcv_api.resources.portfolio.models import Portfolio
from mcv_api.resources.schedule.models import ScheduleCollection
from mcv_api.resources.web_resources.models import WebResource

from ...presentation.json import ShellIdList
from ...runtime.completion import (
    complete_courses,
    complete_folders,
    complete_groupings,
    complete_refs_for,
)
from ..context import (
    course_id,
    fetch_many,
    make_api,
    media_entry_id_for_course,
    progress_options,
    project_records,
    resource_item_id_for_course,
    resource_refs,
    run,
    selected_semester,
    semester_scope_kwargs,
)
from ..errors import DownloadError, NotFoundError, UsageError
from .search import (
    search_course,
    search_course_announcements,
    search_course_assignments,
    search_course_materials,
    search_course_media_gallery,
    search_course_meetings,
    search_course_playlists,
)

_TRANSCRIPT_FORMATS = frozenset({"srt", "vtt", "txt", "dfxp"})


def register(app: typer.Typer) -> None:
    app.command("list")(list_courses)
    app.command("course_show", hidden=True)(show_course)
    app.command("materials_list", hidden=True)(materials_list)
    app.command("materials_show", hidden=True)(materials_show)
    app.command("materials_folders", hidden=True)(materials_folders)
    app.command("materials_archive", hidden=True)(materials_archive)
    app.command("materials_download", hidden=True)(materials_download)
    app.command("materials_search", hidden=True)(search_course_materials)
    app.command("assignments_list", hidden=True)(assignments_list)
    app.command("assignments_show", hidden=True)(assignments_show)
    app.command("assignments_search", hidden=True)(search_course_assignments)
    app.command("announcements_list", hidden=True)(announcements_list)
    app.command("announcements_show", hidden=True)(announcements_show)
    app.command("announcements_search", hidden=True)(search_course_announcements)
    app.command("meetings_list", hidden=True)(meetings_list)
    app.command("meetings_show", hidden=True)(meetings_show)
    app.command("meetings_search", hidden=True)(search_course_meetings)
    app.command("schedule_list", hidden=True)(schedule_list)
    app.command("about_show", hidden=True)(about_show)
    app.command("groups_list", hidden=True)(groups_list)
    app.command("portfolio_show", hidden=True)(portfolio_show)
    app.command("playlists_show", hidden=True)(playlists_show)
    app.command("playlists_search", hidden=True)(search_course_playlists)
    app.command("media_gallery_list", hidden=True)(media_gallery_list)
    app.command("media_gallery_show", hidden=True)(media_gallery_show)
    app.command("media_gallery_transcript", hidden=True)(media_gallery_transcript)
    app.command("media_gallery_comments", hidden=True)(media_gallery_comments)
    app.command("media_gallery_download", hidden=True)(media_gallery_download)
    app.command("media_gallery_search", hidden=True)(search_course_media_gallery)
    app.command("web_resources_list", hidden=True)(web_resources_list)
    app.command("search_course", hidden=True)(search_course)


def list_courses(
    ctx: typer.Context,
    all_fields: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show expanded course columns including section and role.",
    ),
) -> None:
    async def action() -> list[Course]:
        async with make_api() as api:
            return await api.courses.list(**semester_scope_kwargs(ctx))

    run(ctx, action, display_mode="expanded" if all_fields else "collection")


def show_course(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
) -> None:
    async def action() -> Course:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.courses.resolve(course, semester=semester)

    run(ctx, action)


def materials_list(
    ctx: typer.Context,
    course: str = typer.Argument(
        ..., help="Course id or course number.", autocompletion=complete_courses
    ),
    folder: str | None = typer.Option(
        None,
        "--folder",
        "-f",
        help="Only show one material folder.",
        autocompletion=complete_folders,
    ),
    select_fields: str | None = typer.Option(
        None,
        "--select",
        "--fields",
        help="Return only comma-separated fields, for example cv_cid,itemid.",
    ),
    ids: bool = typer.Option(
        False, "--ids", help="Print item ids one per line for shell command substitution."
    ),
    refs: bool = typer.Option(
        False,
        "--refs",
        "-r",
        help="Print canonical resource references one per line.",
    ),
    all_fields: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show expanded rows with ids and canonical references.",
    ),
) -> None:
    async def action() -> ShellIdList | list[Material] | list[dict[str, object]]:
        if sum((ids, refs, select_fields is not None)) > 1:
            raise UsageError("Choose only one of --ids, --refs, or --select.")
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            if folder is None:
                materials = await api.materials.list(cv_cid)
            else:
                selected = next(
                    (
                        item
                        for item in await api.materials.folders(cv_cid)
                        if item.folder_id.casefold() == folder.casefold()
                        or item.name.casefold() == folder.casefold()
                    ),
                    None,
                )
                if selected is None:
                    raise NotFoundError(
                        f'Material folder "{folder}" was not found in course {course}.',
                        resource="material_folder",
                        operation="get",
                    )
                materials = selected.materials
            if ids:
                return ShellIdList(material.itemid for material in materials)
            if refs:
                return resource_refs(materials, cv_cid=cv_cid)
            if select_fields is not None:
                return project_records(
                    materials,
                    select_fields,
                    available_fields=set(Material.model_fields) | {"ref"},
                    computed_fields={
                        "ref": lambda material: str(
                            ref_for_resource(
                                material.model_copy(update={"cv_cid": material.cv_cid or cv_cid})
                            )
                        )
                    },
                )
            return materials

    run(ctx, action, display_mode="expanded" if all_fields else "collection")


def materials_show(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    item_ids: list[str] = typer.Argument(
        ...,
        help="One or more material ids or canonical refs.",
        autocompletion=complete_refs_for(ResourceType.MATERIAL),
    ),
) -> None:
    async def action() -> Material | list[Material]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            values = await fetch_many(
                ctx,
                item_ids,
                lambda value: api.materials.get(
                    cv_cid,
                    resource_item_id_for_course(
                        value, cv_cid=cv_cid, resource_type=ResourceType.MATERIAL
                    ),
                ),
                description="Fetching materials",
            )
            return values[0] if len(values) == 1 else values

    run(ctx, action)


def materials_folders(
    ctx: typer.Context, course: str = typer.Argument(..., autocompletion=complete_courses)
) -> None:
    async def action() -> list[MaterialFolder]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.materials.folders(
                await course_id(api, course, semester=semester)
            )

    run(ctx, action)


def materials_archive(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    folder: str = typer.Argument(..., autocompletion=complete_folders),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Archive path; defaults to the remote folder name with a .zip extension.",
    ),
    archive_format: ArchiveFormat | None = typer.Option(
        None, "--format", help="Override output-extension inference (zip, tar, or tar.gz)."
    ),
    force: bool = typer.Option(False, "--force"),
) -> None:
    async def action() -> ArchiveResult:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.materials.archive(
                await course_id(api, course, semester=semester),
                folder,
                output,
                archive_format=archive_format,
                force=force,
                **progress_options(ctx),
            )

    run(ctx, action)


def materials_download(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    item_id: str = typer.Argument(
        ...,
        help="Material id or canonical ref.",
        autocompletion=complete_refs_for(ResourceType.MATERIAL),
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output file; defaults to the remote filename.",
    ),
    force: bool = typer.Option(False, "--force"),
) -> None:
    async def action() -> DownloadResult:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            return await api.materials.download(
                cv_cid,
                resource_item_id_for_course(
                    item_id, cv_cid=cv_cid, resource_type=ResourceType.MATERIAL
                ),
                output,
                force=force,
            )

    run(ctx, action)


def assignments_list(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    ids: bool = typer.Option(False, "--ids", help="Print assignment ids one per line."),
    refs: bool = typer.Option(
        False,
        "--refs",
        "-r",
        help="Print canonical assignment references one per line.",
    ),
    all_fields: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show expanded rows with ids and canonical references.",
    ),
) -> None:
    async def action() -> ShellIdList | list[Assignment]:
        if ids and refs:
            raise UsageError("Choose either --ids or --refs.")
        semester = selected_semester(ctx)
        async with make_api() as api:
            values = await api.assignments.list(
                await course_id(api, course, semester=semester)
            )
            if ids:
                return ShellIdList(item.itemid for item in values)
            return resource_refs(values) if refs else values

    run(ctx, action, display_mode="expanded" if all_fields else "collection")


def assignments_show(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    item_ids: list[str] = typer.Argument(
        ...,
        help="One or more assignment ids or canonical refs.",
        autocompletion=complete_refs_for(ResourceType.ASSIGNMENT),
    ),
    full: bool = typer.Option(
        False, "--full", help="Show full assignment and question-set details."
    ),
) -> None:
    async def action() -> Assignment | list[Assignment]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            values = await fetch_many(
                ctx,
                item_ids,
                lambda value: api.assignments.get(
                    cv_cid,
                    resource_item_id_for_course(
                        value, cv_cid=cv_cid, resource_type=ResourceType.ASSIGNMENT
                    ),
                ),
                description="Fetching assignments",
            )
            return values[0] if len(values) == 1 else values

    run(ctx, action, display_mode="detail" if full else "short")


def announcements_list(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    ids: bool = typer.Option(False, "--ids", help="Print announcement ids one per line."),
    refs: bool = typer.Option(
        False,
        "--refs",
        "-r",
        help="Print canonical announcement references one per line.",
    ),
    all_fields: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show expanded rows with ids and canonical references.",
    ),
) -> None:
    async def action() -> ShellIdList | list[Announcement]:
        if ids and refs:
            raise UsageError("Choose either --ids or --refs.")
        semester = selected_semester(ctx)
        async with make_api() as api:
            values = await api.announcements.list(
                await course_id(api, course, semester=semester)
            )
            if ids:
                return ShellIdList(item.itemid for item in values)
            return resource_refs(values) if refs else values

    run(ctx, action, display_mode="expanded" if all_fields else "collection")


def announcements_show(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    item_ids: list[str] = typer.Argument(
        ...,
        help="One or more announcement ids or canonical refs.",
        autocompletion=complete_refs_for(ResourceType.ANNOUNCEMENT),
    ),
) -> None:
    async def action() -> Announcement | list[Announcement]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            values = await fetch_many(
                ctx,
                item_ids,
                lambda value: api.announcements.get(
                    cv_cid,
                    resource_item_id_for_course(
                        value, cv_cid=cv_cid, resource_type=ResourceType.ANNOUNCEMENT
                    ),
                ),
                description="Fetching announcements",
            )
            return values[0] if len(values) == 1 else values

    run(ctx, action)


def meetings_list(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    include_past: bool = typer.Option(
        False,
        "--include-past",
        help="Show meetings from all dates, including meetings whose scheduled time has passed.",
    ),
    ids: bool = typer.Option(False, "--ids", help="Print meeting ids one per line."),
    refs: bool = typer.Option(
        False,
        "--refs",
        "-r",
        help="Print canonical meeting references one per line.",
    ),
    all_fields: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show expanded rows with ids and canonical references.",
    ),
) -> None:
    async def action() -> ShellIdList | MeetingCollection:
        if ids and refs:
            raise UsageError("Choose either --ids or --refs.")
        semester = selected_semester(ctx)
        async with make_api() as api:
            collection = await api.aggregates.meetings.collection_for_course(
                await course_id(api, course, semester=semester),
                include_past=include_past,
            )
            if ids:
                return ShellIdList(item.itemid for item in collection.meetings)
            if refs:
                return resource_refs(collection.meetings)
            return collection

    run(ctx, action, display_mode="expanded" if all_fields else "collection")


def meetings_show(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    item_ids: list[str] = typer.Argument(
        ...,
        help="One or more meeting ids or canonical refs.",
        autocompletion=complete_refs_for(ResourceType.MEETING),
    ),
) -> None:
    async def action() -> OnlineMeeting | list[OnlineMeeting]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            values = await fetch_many(
                ctx,
                item_ids,
                lambda value: api.meetings.get(
                    cv_cid,
                    resource_item_id_for_course(
                        value, cv_cid=cv_cid, resource_type=ResourceType.MEETING
                    ),
                ),
                description="Fetching meetings",
            )
            return values[0] if len(values) == 1 else values

    run(ctx, action)


def schedule_list(
    ctx: typer.Context, course: str = typer.Argument(..., autocompletion=complete_courses)
) -> None:
    async def action() -> ScheduleCollection:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.schedule.list(await course_id(api, course, semester=semester))

    run(ctx, action)


def about_show(
    ctx: typer.Context, course: str = typer.Argument(..., autocompletion=complete_courses)
) -> None:
    async def action() -> CourseAbout:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.about.get(await course_id(api, course, semester=semester))

    run(ctx, action)


def groups_list(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    grouping: int | None = typer.Option(
        None, "--grouping", help="Grouping id.", autocompletion=complete_groupings
    ),
) -> None:
    async def action() -> list[StudentGroup]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.groups.list(
                await course_id(api, course, semester=semester), grouping_id=grouping
            )

    run(ctx, action)


def portfolio_show(
    ctx: typer.Context, course: str = typer.Argument(..., autocompletion=complete_courses)
) -> None:
    async def action() -> Portfolio:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.portfolio.get(await course_id(api, course, semester=semester))

    run(ctx, action)


def playlists_show(
    ctx: typer.Context, course: str = typer.Argument(..., autocompletion=complete_courses)
) -> None:
    async def action() -> PlaylistCollection:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.playlists.list(await course_id(api, course, semester=semester))

    run(ctx, action, display_mode="detail")


def media_gallery_list(
    ctx: typer.Context,
    course: str = typer.Argument(
        ..., help="Course id or course number.", autocompletion=complete_courses
    ),
    select_fields: str | None = typer.Option(
        None,
        "--select",
        "--fields",
        help="Return only comma-separated fields, for example entry_id,title.",
    ),
    ids: bool = typer.Option(
        False,
        "--ids",
        help="Print media entry ids one per line for shell command substitution.",
    ),
    refs: bool = typer.Option(
        False,
        "--refs",
        "-r",
        help="Print canonical resource references one per line.",
    ),
    all_fields: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show expanded rows with ids and canonical references.",
    ),
    no_enrich: bool = typer.Option(
        False,
        "--no-enrich",
        help="Skip Kaltura metadata enrichment and return channel card fields only.",
    ),
) -> None:
    async def action() -> (
        ShellIdList | list[MediaEntry] | MediaGalleryCollection | list[dict[str, object]]
    ):
        if sum((ids, refs, select_fields is not None)) > 1:
            raise UsageError("Choose only one of --ids, --refs, or --select.")
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            collection = await api.media_gallery.list(cv_cid, enrich=not no_enrich)
            entries = collection.entries
            if ids:
                return ShellIdList(entry.entry_id for entry in entries)
            if refs:
                return resource_refs(entries, cv_cid=cv_cid)
            if select_fields is not None:
                return project_records(
                    entries,
                    select_fields,
                    available_fields=set(MediaEntry.model_fields) | {"ref"},
                    computed_fields={
                        "ref": lambda entry: str(
                            ref_for_resource(
                                entry.model_copy(update={"cv_cid": entry.cv_cid or cv_cid})
                            )
                        )
                    },
                )
            return entries if collection.available else collection

    run(ctx, action, display_mode="expanded" if all_fields else "collection")


def media_gallery_show(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    entry_ids: list[str] = typer.Argument(
        ...,
        help="One or more media entry ids or canonical refs.",
        autocompletion=complete_refs_for(ResourceType.MEDIA),
    ),
    no_comments: bool = typer.Option(
        False,
        "--no-comments",
        help="Skip fetching comment threads.",
    ),
    streams: bool = typer.Option(
        False,
        "--streams",
        help="Resolve playback and download stream URLs instead of entry metadata.",
    ),
) -> None:
    async def action() -> MediaEntry | list[MediaEntry] | MediaStreamInfo | list[MediaStreamInfo]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            if streams:
                stream_values = await fetch_many(
                    ctx,
                    entry_ids,
                    lambda value: api.media_gallery.stream_urls(
                        cv_cid,
                        media_entry_id_for_course(value, cv_cid=cv_cid),
                    ),
                    description="Resolving media streams",
                )
                return stream_values[0] if len(stream_values) == 1 else stream_values
            entry_values = await fetch_many(
                ctx,
                entry_ids,
                lambda value: api.media_gallery.get(
                    cv_cid,
                    media_entry_id_for_course(value, cv_cid=cv_cid),
                    include_comments=not no_comments,
                ),
                description="Fetching media entries",
            )
            return entry_values[0] if len(entry_values) == 1 else entry_values

    run(ctx, action, display_mode="detail")


def media_gallery_transcript(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    entry_id: str = typer.Argument(
        ...,
        help="Media entry id or canonical ref.",
        autocompletion=complete_refs_for(ResourceType.MEDIA),
    ),
    transcript_format: str = typer.Option(
        "txt",
        "--format",
        help="Transcript format: srt, vtt, txt, or dfxp.",
    ),
    lang: str | None = typer.Option(
        None,
        "--lang",
        help="Preferred caption language or track label.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Write transcript text to a local file.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Overwrite an existing output file.",
    ),
) -> None:
    async def action() -> MediaTranscript | DownloadResult:
        if transcript_format not in _TRANSCRIPT_FORMATS:
            raise UsageError(
                f'Unsupported transcript format "{transcript_format}". '
                "Choose srt, vtt, txt, or dfxp."
            )
        selected_format = cast(TranscriptFormat, transcript_format)
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            resolved_id = media_entry_id_for_course(entry_id, cv_cid=cv_cid)
            result = await api.media_gallery.transcript(
                cv_cid,
                resolved_id,
                format=selected_format,
                language=lang,
            )
            if result is None:
                attachments = await api.media_gallery.attachments(cv_cid, resolved_id)
                return MediaTranscript(
                    entry_id=resolved_id,
                    available=False,
                    format=selected_format,
                    attachments=attachments,
                )
            if output is not None and result.content is not None:
                return _write_transcript_file(output, result.content, force=force)
            return result

    run(ctx, action, display_mode="detail")


def media_gallery_comments(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    entry_id: str = typer.Argument(
        ...,
        help="Media entry id or canonical ref.",
        autocompletion=complete_refs_for(ResourceType.MEDIA),
    ),
) -> None:
    async def action() -> MediaCommentsResult:
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            resolved_id = media_entry_id_for_course(entry_id, cv_cid=cv_cid)
            return await api.media_gallery.comments(cv_cid, resolved_id)

    run(ctx, action, display_mode="detail")


def media_gallery_download(
    ctx: typer.Context,
    course: str = typer.Argument(..., autocompletion=complete_courses),
    entry_id: str = typer.Argument(
        ...,
        help="Media entry id or canonical ref.",
        autocompletion=complete_refs_for(ResourceType.MEDIA),
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output file path.",
    ),
    flavor: str | None = typer.Option(
        None,
        "--flavor",
        help="Specific Kaltura flavor id or label (for example 720p or original).",
    ),
    thumbnail: bool = typer.Option(
        False,
        "--thumbnail",
        help="Download the entry thumbnail JPEG instead of media.",
    ),
    width: int | None = typer.Option(
        None,
        "--width",
        help="Thumbnail width in pixels (requires --thumbnail).",
    ),
    height: int | None = typer.Option(
        None,
        "--height",
        help="Thumbnail height in pixels (requires --thumbnail).",
    ),
    second: int | None = typer.Option(
        None,
        "--second",
        help="Thumbnail timestamp in seconds (requires --thumbnail).",
    ),
    slices: int | None = typer.Option(
        None,
        "--slices",
        help="Filmstrip slice count for thumbnail (requires --thumbnail).",
    ),
    attachment: str | None = typer.Option(
        None,
        "--attachment",
        help="Download an attachment asset by id instead of media.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Overwrite an existing output file.",
    ),
) -> None:
    async def action() -> DownloadResult:
        if thumbnail and attachment is not None:
            raise UsageError("Choose either --thumbnail or --attachment, not both.")
        if (
            width is not None or height is not None or second is not None or slices is not None
        ) and not thumbnail:
            raise UsageError("--width, --height, --second, and --slices require --thumbnail.")
        if flavor is not None and (thumbnail or attachment is not None):
            raise UsageError("--flavor cannot be combined with --thumbnail or --attachment.")
        semester = selected_semester(ctx)
        async with make_api() as api:
            cv_cid = await course_id(api, course, semester=semester)
            resolved_id = media_entry_id_for_course(entry_id, cv_cid=cv_cid)
            if thumbnail:
                return await api.media_gallery.download_thumbnail(
                    cv_cid,
                    resolved_id,
                    output,
                    width=width,
                    height=height,
                    second=second,
                    slices=slices,
                    force=force,
                )
            if attachment is not None:
                return await api.media_gallery.download_attachment(
                    cv_cid,
                    resolved_id,
                    attachment,
                    output,
                    force=force,
                )
            return await api.media_gallery.download(
                cv_cid,
                resolved_id,
                output,
                flavor=flavor,
                force=force,
                **progress_options(ctx),
            )

    run(ctx, action)


def _write_transcript_file(output: Path, content: str, *, force: bool) -> DownloadResult:
    if output.exists() and not force:
        raise DownloadError(
            f"Refusing to overwrite existing file: {output}",
            operation="transcript",
        )
    if not output.parent.exists():
        raise DownloadError(
            f"Output directory does not exist: {output.parent}",
            operation="transcript",
        )
    payload = content.encode("utf-8")
    temporary_path: Path | None = None
    try:
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.",
            suffix=".part",
            dir=output.parent,
        )
        set_private_fd(fd)
        temporary_path = Path(temporary_name)
        with os.fdopen(fd, "wb") as destination:
            destination.write(payload)
        os.replace(temporary_path, output)
        temporary_path = None
        set_private_file(output)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return DownloadResult(
        path=str(output),
        bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def web_resources_list(
    ctx: typer.Context, course: str = typer.Argument(..., autocompletion=complete_courses)
) -> None:
    async def action() -> list[WebResource]:
        semester = selected_semester(ctx)
        async with make_api() as api:
            return await api.web_resources.list(await course_id(api, course, semester=semester))

    run(ctx, action)
