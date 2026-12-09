from __future__ import annotations

from mcv_api.core.errors import UpstreamError
from mcv_api.core.refs import ResourceType
from mcv_api.resources.announcements.models import Announcement
from mcv_api.resources.assignments.models import Assignment
from mcv_api.resources.courses.models import Course
from mcv_api.resources.groups.models import StudentGroup
from mcv_api.resources.materials.models import Material, MaterialFolder
from mcv_api.resources.media_gallery.models import MediaEntry, MediaGalleryCollection
from mcv_api.resources.meetings.models import MeetingCollection, OnlineMeeting
from mcv_api.resources.playlists.models import PlaylistCollection
from mcv_api.resources.schedule.models import ScheduleCollection
from typer.testing import CliRunner

from mcv_cli.cli.app import app

runner = CliRunner(env={"NO_COLOR": "1", "FORCE_COLOR": None})


class FakeCacheClient:
    course = Course(
        cv_cid=86428,
        course_no="2110575",
        title="IoT Hardware",
        year="2026",
        semester="1",
    )

    async def list(self, *, semester=None, all_semesters: bool = False):
        del semester, all_semesters
        return [self.course]


class FakeMaterials:
    async def folders(self, _cv_cid: int, *, detail: bool = False):
        del detail
        return [
            MaterialFolder(
                folder_id="folder-1",
                name="IoT Hardware",
                materials=[Material(itemid=2160993, cv_cid=86428, title="Lecture")],
            )
        ]


class FakeAssignments:
    async def list(self, _cv_cid: int, *, detail: bool = False):
        del detail
        return [Assignment(itemid=2160997, cv_cid=86428, title="Homework")]


class FakeAnnouncements:
    async def list(self, _cv_cid: int, *, detail: bool = False):
        del detail
        return [Announcement(itemid=2177455, cv_cid=86428, title="Welcome")]


class FakeMeetings:
    async def list(self, _cv_cid: int, *, detail: bool = False):
        del detail
        return MeetingCollection(
            cv_cid=86428,
            meetings=[OnlineMeeting(itemid=29632, cv_cid=86428, name="Lecture")],
        )


class FakeSchedule:
    async def list(self, _cv_cid: int):
        return ScheduleCollection(cv_cid=86428, available=False)


class FakePlaylists:
    async def list(self, _cv_cid: int):
        return PlaylistCollection(cv_cid=86428, title="IoT playlist")


class FakeGroups:
    async def list(self, _cv_cid: int):
        return [
            StudentGroup(
                grouping_id=54791,
                grouping_name="Project groups",
                group_id=1,
                name="Group 1",
            )
        ]


class FakeAPI:
    courses = FakeCacheClient()
    materials = FakeMaterials()
    assignments = FakeAssignments()
    announcements = FakeAnnouncements()
    meetings = FakeMeetings()
    schedule = FakeSchedule()
    playlists = FakePlaylists()
    groups = FakeGroups()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args) -> None:
        return None


def test_cache_refresh_indexes_targeted_course(monkeypatch, tmp_path) -> None:
    from mcv_cli.runtime.cache import CacheStore

    cache = CacheStore(profile_name="default", provider="chula", root=tmp_path)
    monkeypatch.setattr(
        "mcv_cli.cli.commands.cache.make_api", lambda **_kwargs: FakeAPI()
    )
    monkeypatch.setattr("mcv_cli.cli.commands.cache.active_cache", lambda: cache)

    result = runner.invoke(app, ["--quiet", "cache", "refresh", "2110575"])

    assert result.exit_code == 0, result.output
    assert cache.candidates("courses")[0]["value"] == "2110575"
    assert cache.candidates("folders", cv_cid=86428)[0]["value"] == "IoT Hardware"
    refs = {item["value"] for item in cache.candidates("refs", cv_cid=86428)}
    assert refs == {
        "mcv:material:86428:2160993",
        "mcv:assignment:86428:2160997",
        "mcv:announcement:86428:2177455",
        "mcv:meeting:86428:29632",
        "mcv:playlist:86428",
    }
    assert cache.candidates("groupings", cv_cid=86428) == [
        {"value": "54791", "help": "Project groups"}
    ]
    assert cache.status()["last_refresh"] is not None


def test_cache_refresh_keeps_old_resource_snapshot_when_scope_fails(
    monkeypatch,
    tmp_path,
) -> None:
    from mcv_cli.runtime.cache import CacheStore

    cache = CacheStore(profile_name="default", provider="chula", root=tmp_path)
    cache.replace_resources(
        ResourceType.ASSIGNMENT,
        86428,
        [Assignment(itemid=99, cv_cid=86428, title="Previous")],
    )

    class FailingAssignments(FakeAssignments):
        async def list(self, _cv_cid: int, *, detail: bool = False):
            del detail
            raise UpstreamError("simulated upstream failure")

    class FailingAPI(FakeAPI):
        assignments = FailingAssignments()

    monkeypatch.setattr(
        "mcv_cli.cli.commands.cache.make_api", lambda **_kwargs: FailingAPI()
    )
    monkeypatch.setattr("mcv_cli.cli.commands.cache.active_cache", lambda: cache)

    result = runner.invoke(app, ["--quiet", "cache", "refresh", "2110575"])

    assert result.exit_code != 0
    assert cache.candidates("refs", cv_cid=86428) == [
        {"value": "mcv:assignment:86428:99", "help": "Previous"},
    ]


def test_cache_clear_all_removes_only_the_active_cache(monkeypatch, tmp_path) -> None:
    from mcv_cli.runtime.cache import CacheStore

    cache = CacheStore(profile_name="default", provider="chula", root=tmp_path)
    cache.upsert_courses([FakeCacheClient.course])
    monkeypatch.setattr("mcv_cli.cli.commands.cache.cache_namespace", lambda: cache)

    result = runner.invoke(app, ["--quiet", "cache", "clear", "all"])

    assert result.exit_code == 0, result.output
    assert not cache.path.exists()


def test_cache_clear_requires_an_explicit_namespace() -> None:
    result = runner.invoke(app, ["--quiet", "cache", "clear"])

    assert result.exit_code == 2


def test_cache_refresh_indexes_media_gallery_and_handles_unavailable(
    monkeypatch,
    tmp_path,
) -> None:
    from mcv_cli.runtime.cache import CacheStore

    class FakeMediaGallery:
        async def list(self, cv_cid: int):
            return MediaGalleryCollection(
                cv_cid=cv_cid,
                entries=[
                    MediaEntry(
                        cv_cid=cv_cid,
                        entry_id="1_ppeevgcy",
                        title="Lecture Video",
                    )
                ],
            )

    class FakeAPIWithMedia(FakeAPI):
        media_gallery = FakeMediaGallery()

    cache = CacheStore(profile_name="default", provider="chula", root=tmp_path)
    monkeypatch.setattr(
        "mcv_cli.cli.commands.cache.make_api", lambda **_kwargs: FakeAPIWithMedia()
    )
    monkeypatch.setattr("mcv_cli.cli.commands.cache.active_cache", lambda: cache)

    result = runner.invoke(app, ["--quiet", "cache", "refresh", "2110575"])
    assert result.exit_code == 0, result.output
    refs = {item["value"] for item in cache.candidates("refs", cv_cid=86428)}
    assert "mcv:media-gallery:86428" in refs
    assert "mcv:media:86428:1_ppeevgcy" in refs
    counts = cache.status()["completion"]["counts"]
    assert counts["media_entries"] == 1
    assert counts["media_gallery_collections"] == 1

    class UnavailableMediaGallery:
        async def list(self, cv_cid: int):
            raise UpstreamError(
                f"Media Gallery unavailable for course {cv_cid}: disabled",
                resource="media_gallery",
                operation="launch",
            )

    class FakeAPIUnavailableMedia(FakeAPI):
        media_gallery = UnavailableMediaGallery()

    monkeypatch.setattr(
        "mcv_cli.cli.commands.cache.make_api", lambda **_kwargs: FakeAPIUnavailableMedia()
    )
    unavailable_res = runner.invoke(app, ["--quiet", "cache", "refresh", "2110575"])
    assert unavailable_res.exit_code == 0, unavailable_res.output
    assert cache.collection_available("media_gallery", 86428) is False
