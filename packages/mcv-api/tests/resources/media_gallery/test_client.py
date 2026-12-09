from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from urllib.parse import parse_qs

import httpx
import pytest
from mcv_api.core.constants import BASE_URL
from mcv_api.core.errors import (
    AuthenticationRequired,
    DownloadError,
    NotFoundError,
    UpstreamError,
    ValidationError,
)
from mcv_api.facade import MCVAPI
from mcv_api.resources.media_gallery.models import (
    MediaEntry,
    MediaGalleryCollection,
)


class FakeAuth:
    settings = SimpleNamespace(timeout=1.0)

    def get_session_cookies(self) -> dict[str, str]:
        return {"laravel_session": "mcv-secret-session"}


LTI_LAUNCH_RESPONSE = {
    "status": 1,
    "html": (
        '<form id="ltiLaunchForm" '
        'action="https://kaf.mycourseville.com/hosted/index/course-gallery" method="post">'
        '<input type="hidden" name="oauth_consumer_key" value="kaf-key" />'
        '<input type="hidden" name="context_id" value="myCourseVille-2110575-2026-1" />'
        "</form>"
    ),
}

KAF_LTI_INTERSTITIAL = (
    "<script>"
    'window.location.href = "\\/channel\\/myCourseVille-2110575-2026-1\\/412622982";'
    "</script>"
)

CHANNEL_PAGE_1 = """
<div id="channelTabs"><a id="media-tab">2 Media</a></div>
<ul id="gallery" class="channel-entries-gallery">
  <li class="galleryItem">
    <div class="photo-group thumb_wrapper" title="Lecture 1">
      <a class="item_link" href="/media/t/1_ppeevgcy/412622982">
        <img class="thumb_img"
          src="https://cfvod.kaltura.com/p/2910381/sp/291038100/thumbnail/entry_id/1_ppeevgcy" />
      </a>
    </div>
    <div class="thumb_icon" aria-label="Video"></div>
    <span class="duration">01:02:03</span>
    <span class="userLink">teacher1</span>
    <div class="stat_data"><a href="#bottom_tabs_anchor">1</a></div>
  </li>
</ul>
<script>
  $("#js-entry-date_1_ppeevgcy").append(kmsReact.DateRenderer, { date: 1755000000 });
  startEndlessScroller(
    'channelGallery',
    '/channel/myCourseVille-2110575-2026-1/412622982/sort/recent',
    ''
  );
</script>
"""

CHANNEL_PAGE_2_FRAGMENT = """
<li class="galleryItem">
  <div class="photo-group thumb_wrapper" title="Lecture 2">
    <a class="item_link" href="/media/t/1_4zesbwn7/412622982">
      <img class="thumb_img"
        src="https://cfvod.kaltura.com/p/2910381/sp/291038100/thumbnail/entry_id/1_4zesbwn7" />
    </a>
  </div>
  <div class="thumb_icon" aria-label="Video"></div>
  <span class="duration">00:45</span>
  <span class="userLink">teacher1</span>
</li>
"""

EMPTY_CHANNEL_PAGE = """
<div id="channelTabs"><a id="media-tab">0 Media</a></div>
<div id="galleryGrid"><div class="alert alert-info">No Media Found</div></div>
"""

ENTRY_PAGE_HTML = """
<h1 class="entryTitle">Lecture 1 HTML</h1>
<div id="Details"><div class="expandable">
  <div class="normalWordBreak">No description provided</div>
</div></div>
<script>
  var config = {
    "provider": {
      "partnerId": "2910381",
      "uiConfId": "52668172",
      "ks": "viewer-ks-token",
      "env": {
        "serviceUrl": "https://www.kaltura.com/api_v3",
        "cdnUrl": "https://cdnapisec.kaltura.com"
      }
    }
  };
</script>
"""


def _kaltura_entry_obj(entry_id: str, name: str) -> dict[str, object]:
    return {
        "id": entry_id,
        "name": name,
        "description": f"Description for {entry_id}",
        "mediaType": 1,
        "duration": 3723,
        "msDuration": 3723000,
        "createdAt": 1755000000,
        "updatedAt": 1755000100,
        "userId": "teacher1",
        "creatorId": "teacher1",
        "plays": 12,
        "views": 34,
        "width": 1280,
        "height": 720,
        "tags": "docker,lecture",
        "categories": "2110575",
        "sourceType": "5",
        "thumbnailUrl": f"https://cfvod.kaltura.com/p/2910381/sp/291038100/thumbnail/entry_id/{entry_id}/version/100001",
    }


def _kaltura_flavors_obj() -> dict[str, object]:
    return {
        "totalCount": 2,
        "objects": [
            {
                "id": "1_flv360",
                "flavorParamsId": 487041,
                "width": 640,
                "height": 360,
                "bitrate": 500,
                "frameRate": 30,
                "fileExt": "mp4",
                "sizeInBytes": 12,
                "isOriginal": False,
                "isWeb": True,
                "status": 2,
            },
            {
                "id": "1_flv720",
                "flavorParamsId": 487091,
                "width": 1280,
                "height": 720,
                "bitrate": 1500,
                "frameRate": 30,
                "fileExt": "mp4",
                "sizeInBytes": 24,
                "isOriginal": False,
                "isWeb": True,
                "status": 2,
            },
        ],
    }


class MockMediaEnvironment:
    def __init__(
        self,
        *,
        captions: list[dict[str, object]] | None = None,
        attachments: list[dict[str, object]] | None = None,
        comments_disabled: bool = False,
        empty_gallery: bool = False,
        lti_status: int = 1,
        lti_http_status: int = 200,
        caption_get_url_works: bool = True,
    ) -> None:
        self.captions = captions if captions is not None else []
        self.attachments = attachments if attachments is not None else []
        self.comments_disabled = comments_disabled
        self.empty_gallery = empty_gallery
        self.lti_status = lti_status
        self.lti_http_status = lti_http_status
        self.caption_get_url_works = caption_get_url_works
        self.seen_requests: list[tuple[str, str, str | None, str | None]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        cookie_hdr = request.headers.get("cookie")
        referer_hdr = request.headers.get("referer")
        self.seen_requests.append((host or "", request.url.path, cookie_hdr, referer_hdr))

        if host == "www.mycourseville.com":
            if self.lti_http_status != 200:
                return httpx.Response(self.lti_http_status, text="auth error", request=request)
            if request.url.params.get("q") == "courseville/ajax/cvlti_launch":
                if self.lti_status != 1:
                    return httpx.Response(
                        200,
                        json={"status": 0, "msg": "Access denied"},
                        request=request,
                    )
                return httpx.Response(200, json=LTI_LAUNCH_RESPONSE, request=request)
            return httpx.Response(404, request=request)

        if host == "kaf.mycourseville.com":
            if request.url.path == "/hosted/index/course-gallery":
                return httpx.Response(
                    200,
                    text=KAF_LTI_INTERSTITIAL,
                    headers={"Set-Cookie": "kms_ctamuls=kaf-session-123; Path=/; HttpOnly"},
                    request=request,
                )
            if "kms_ctamuls=kaf-session-123" not in (cookie_hdr or ""):
                return httpx.Response(200, text="Access Denied", request=request)

            if request.url.path == "/channel/myCourseVille-2110575-2026-1/412622982":
                html = EMPTY_CHANNEL_PAGE if self.empty_gallery else CHANNEL_PAGE_1
                return httpx.Response(200, text=html, request=request)
            if request.url.path == "/channel/myCourseVille-2110575-2026-1/412622982/sort/recent":
                page = request.url.params.get("page")
                if page == "2":
                    return httpx.Response(
                        200,
                        json={
                            "content": [
                                {"target": "#gallery", "content": CHANNEL_PAGE_2_FRAGMENT}
                            ]
                        },
                        request=request,
                    )
                return httpx.Response(
                    200, json={"script": "stopEndlessScroller()"}, request=request
                )
            if request.url.path.startswith("/media/t/"):
                entry_id = request.url.path.split("/")[3]
                if entry_id == "1_missing":
                    return httpx.Response(200, text="<html>Page not found</html>", request=request)
                return httpx.Response(200, text=ENTRY_PAGE_HTML, request=request)
            if request.url.path.startswith("/default/entry/get-stats/id/"):
                if self.comments_disabled:
                    return httpx.Response(200, text="", request=request)
                return httpx.Response(200, text="$('#comments').html('1');", request=request)
            if request.url.path.startswith("/comments/index/index/"):
                if self.comments_disabled:
                    return httpx.Response(
                        200,
                        json={"content": [{"content": "<h3>Comments are not allowed</h3>"}]},
                        request=request,
                    )
                return httpx.Response(
                    200,
                    json={
                        "content": [
                            {
                                "content": (
                                    '<div id="commentsWrapper">'
                                    '<div data-comment-id="c1">'
                                    '<span class="commentAuthor">Student A</span>'
                                    '<p class="commentText">Helpful explanation!</p>'
                                    "</div></div>"
                                )
                            }
                        ]
                    },
                    request=request,
                )
            return httpx.Response(404, request=request)

        if host == "www.kaltura.com":
            service = request.url.params.get("service")
            action = request.url.params.get("action")
            form = parse_qs(request.content.decode()) if request.content else {}
            if service == "multirequest":
                responses: list[object] = []
                idx = 1
                while f"{idx}[service]" in form:
                    svc = form[f"{idx}[service]"][0]
                    act = form[f"{idx}[action]"][0]
                    eid = (
                        form.get(f"{idx}[entryId]")
                        or form.get(f"{idx}[filter:entryIdEqual]")
                        or [""]
                    )[0]
                    if svc == "media" and act == "get":
                        if eid == "1_notfound":
                            responses.append(
                                {
                                    "objectType": "KalturaAPIException",
                                    "code": "ENTRY_ID_NOT_FOUND",
                                    "message": "Entry not found",
                                }
                            )
                        else:
                            responses.append(_kaltura_entry_obj(eid, f"Title {eid}"))
                    elif svc == "flavorAsset" and act == "list":
                        responses.append(_kaltura_flavors_obj())
                    elif svc == "caption_captionasset" and act == "list":
                        responses.append(
                            {"totalCount": len(self.captions), "objects": self.captions}
                        )
                    elif svc == "attachment_attachmentasset" and act == "list":
                        responses.append(
                            {"totalCount": len(self.attachments), "objects": self.attachments}
                        )
                    idx += 1
                return httpx.Response(200, json=responses, request=request)
            if service == "caption_captionasset" and action == "getUrl":
                if self.caption_get_url_works:
                    return httpx.Response(
                        200,
                        json="https://cfvod.kaltura.com/captions/0_cap1.srt",
                        request=request,
                    )
                return httpx.Response(200, json=None, request=request)
            if service == "caption_captionasset" and action == "serve":
                return httpx.Response(
                    200,
                    text="1\n00:00:00,000 --> 00:00:02,000\nServed caption\n",
                    request=request,
                )
            if service == "attachment_attachmentasset" and action == "getUrl":
                return httpx.Response(
                    200,
                    json="https://cfvod.kaltura.com/attachments/chat.txt",
                    request=request,
                )
            return httpx.Response(404, request=request)

        if host == "cdnapisec.kaltura.com":
            if "/playManifest/" in request.url.path:
                if referer_hdr != "https://kaf.mycourseville.com/":
                    return httpx.Response(404, request=request)
                return httpx.Response(
                    302,
                    headers={"Location": "https://cfvod.kaltura.com/scf/pd/video.mp4?Signature=abc"},
                    request=request,
                )
            return httpx.Response(404, request=request)

        if host == "cfvod.kaltura.com":
            if request.url.path == "/scf/pd/video.mp4":
                return httpx.Response(200, content=b"mp4-binary-payload-1234", request=request)
            if request.url.path.startswith("/p/2910381/sp/291038100/thumbnail/"):
                return httpx.Response(200, content=b"\xff\xd8\xff\xe0jpeg", request=request)
            if request.url.path == "/captions/0_cap1.srt":
                return httpx.Response(
                    200,
                    text="1\n00:00:01,000 --> 00:00:03,000\nHello Kaltura\n",
                    request=request,
                )
            if request.url.path == "/attachments/chat.txt":
                return httpx.Response(200, content=b"00:01 Alice: hi\n", request=request)
            return httpx.Response(404, request=request)

        return httpx.Response(404, request=request)


def _assert_cookie_hygiene(env: MockMediaEnvironment, download_client: httpx.AsyncClient) -> None:
    assert dict(download_client.cookies) == {}
    for host, path, cookie_hdr, _ in env.seen_requests:
        if host == "www.mycourseville.com":
            assert "laravel_session=mcv-secret-session" in (cookie_hdr or "")
        elif host == "kaf.mycourseville.com":
            assert "laravel_session" not in (cookie_hdr or "")
            if path != "/hosted/index/course-gallery":
                assert "kms_ctamuls=kaf-session-123" in (cookie_hdr or "")
        else:
            assert cookie_hdr is None, f"Cookies leaked to {host}: {cookie_hdr}"


def test_list_paginates_enriches_and_enforces_cookie_hygiene() -> None:
    env = MockMediaEnvironment()
    transport = httpx.MockTransport(env.handler)

    async def exercise() -> tuple[MediaGalleryCollection, httpx.AsyncClient]:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                return await api.media_gallery.list(86428), download_client

    collection, download_client = asyncio.run(exercise())

    assert isinstance(collection, MediaGalleryCollection)
    assert collection.cv_cid == 86428
    assert collection.category_id == "412622982"
    assert collection.context_id == "myCourseVille-2110575-2026-1"
    assert collection.total_count == 2
    assert [entry.entry_id for entry in collection.entries] == ["1_ppeevgcy", "1_4zesbwn7"]
    assert collection.entries[0].title == "Title 1_ppeevgcy"
    assert collection.entries[0].plays == 12
    assert str(collection.ref) == "mcv:media-gallery:86428"
    _assert_cookie_hygiene(env, download_client)


def test_list_supports_unenriched_and_empty_gallery() -> None:
    env = MockMediaEnvironment(empty_gallery=True)
    transport = httpx.MockTransport(env.handler)

    async def exercise() -> MediaGalleryCollection:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                return await api.media_gallery.list(84621, enrich=False)

    collection = asyncio.run(exercise())
    assert collection.total_count == 0
    assert collection.entries == []


def test_get_entry_and_facade_dispatch() -> None:
    env = MockMediaEnvironment(
        attachments=[
            {
                "id": "0_att1",
                "filename": "meeting_saved_chat.txt",
                "fileExt": "txt",
                "size": 16,
                "status": 2,
            }
        ]
    )
    transport = httpx.MockTransport(env.handler)

    async def exercise() -> tuple[MediaEntry, MediaGalleryCollection, MediaEntry]:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                detailed = await api.media_gallery.get(86428, "1_ppeevgcy", include_comments=True)
                via_url = cast(
                    MediaGalleryCollection,
                    await api.get("https://www.mycourseville.com/?q=courseville/course/86428/media_gallery"),
                )
                via_ref = cast(
                    MediaEntry,
                    await api.get("mcv:media:86428:1_ppeevgcy"),
                )
                return detailed, via_url, via_ref

    detailed, via_url, via_ref = asyncio.run(exercise())
    assert detailed.entry_id == "1_ppeevgcy"
    assert len(detailed.flavors) == 2
    assert len(detailed.attachments) == 1
    assert detailed.comments_enabled is True
    assert detailed.comment_count == 1
    assert detailed.comments[0].body == "Helpful explanation!"
    assert via_url.cv_cid == 86428
    assert via_ref.entry_id == "1_ppeevgcy"


def test_comments_enabled_and_disabled() -> None:
    env_disabled = MockMediaEnvironment(comments_disabled=True)
    transport = httpx.MockTransport(env_disabled.handler)

    async def exercise() -> bool:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                res = await api.media_gallery.comments(71701, "1_ssruvdam")
                return res.comments_enabled

    assert asyncio.run(exercise()) is False


def test_transcript_none_and_populated_with_serve_fallback() -> None:
    env_empty = MockMediaEnvironment(captions=[])
    transport_empty = httpx.MockTransport(env_empty.handler)

    async def exercise_empty() -> object:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport_empty,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport_empty,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                return await api.media_gallery.transcript(86428, "1_ppeevgcy")

    assert asyncio.run(exercise_empty()) is None

    captions = [
        {
            "id": "0_cap1",
            "language": "English",
            "languageCode": "en",
            "format": 1,
            "isDefault": True,
            "status": 2,
        }
    ]
    env_geturl = MockMediaEnvironment(captions=captions, caption_get_url_works=True)
    env_serve = MockMediaEnvironment(captions=captions, caption_get_url_works=False)

    async def exercise_cap(env: MockMediaEnvironment, fmt: str) -> str | None:
        transport = httpx.MockTransport(env.handler)
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                tr = await api.media_gallery.transcript(86428, "1_ppeevgcy", format=fmt)  # type: ignore[arg-type]
                assert tr is not None and tr.available is True
                return tr.content

    assert asyncio.run(exercise_cap(env_geturl, "txt")) == "Hello Kaltura\n"
    assert (
        asyncio.run(exercise_cap(env_serve, "vtt"))
        == "WEBVTT\n\n1\n00:00:00.000 --> 00:00:02.000\nServed caption\n"
    )


def test_stream_urls_and_downloads(tmp_path: Path) -> None:
    class RecordingProgress:
        def __init__(self) -> None:
            self.tasks: list[tuple[str, int | None]] = []
            self.advances: list[int] = []

        def add_task(self, description: str, *, total: int | None = None) -> str:
            self.tasks.append((description, total))
            return "dl-task"

        def advance(self, task_id: object | None, amount: int = 1) -> None:
            del task_id
            self.advances.append(amount)

    env = MockMediaEnvironment(
        attachments=[
            {
                "id": "0_att1",
                "filename": "meeting_saved_chat.txt",
                "fileExt": "txt",
                "size": 16,
                "status": 2,
            }
        ]
    )
    transport = httpx.MockTransport(env.handler)
    progress = RecordingProgress()
    video_path = tmp_path / "lecture.mp4"
    thumb_path = tmp_path / "thumb.jpg"
    att_path = tmp_path / "chat.txt"

    async def exercise() -> tuple[object, object, object, object, httpx.AsyncClient]:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                streams = await api.media_gallery.stream_urls(86428, "1_ppeevgcy", flavor="360p")
                dl_video = await api.media_gallery.download(
                    86428, "1_ppeevgcy", video_path, flavor="360p", progress=progress
                )
                dl_thumb = await api.media_gallery.download_thumbnail(
                    86428, "1_ppeevgcy", thumb_path, width=320, second=60
                )
                atts = await api.media_gallery.attachments(86428, "1_ppeevgcy")
                assert len(atts) == 1
                dl_att = await api.media_gallery.download_attachment(
                    86428, "1_ppeevgcy", "0_att1", att_path
                )
                return streams, dl_video, dl_thumb, dl_att, download_client

    streams, dl_video, dl_thumb, dl_att, download_client = asyncio.run(exercise())

    assert streams.progressive_url == "https://cfvod.kaltura.com/scf/pd/video.mp4?Signature=abc"  # type: ignore[attr-defined]
    assert "flavorIds/1_flv360,1_flv720" in (streams.hls_url or "")  # type: ignore[attr-defined]
    assert "ks=viewer-ks-token" in (streams.dash_url or "")  # type: ignore[attr-defined]

    expected_video = b"mp4-binary-payload-1234"
    assert video_path.read_bytes() == expected_video
    assert dl_video.bytes == len(expected_video)  # type: ignore[attr-defined]
    assert dl_video.sha256 == hashlib.sha256(expected_video).hexdigest()  # type: ignore[attr-defined]
    assert sum(progress.advances) == len(expected_video)

    assert thumb_path.read_bytes() == b"\xff\xd8\xff\xe0jpeg"
    assert att_path.read_bytes() == b"00:01 Alice: hi\n"
    _assert_cookie_hygiene(env, download_client)


def test_download_overwrite_missing_dir_and_error_mapping(tmp_path: Path) -> None:
    env = MockMediaEnvironment()
    transport = httpx.MockTransport(env.handler)
    existing = tmp_path / "existing.mp4"
    existing.write_bytes(b"already-here")

    async def exercise_download_errors() -> None:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                with pytest.raises(DownloadError, match="Refusing to overwrite"):
                    await api.media_gallery.download(86428, "1_ppeevgcy", existing)
                with pytest.raises(DownloadError, match="does not exist"):
                    await api.media_gallery.download(
                        86428, "1_ppeevgcy", tmp_path / "missing-dir" / "out.mp4"
                    )
                with pytest.raises(NotFoundError):
                    await api.media_gallery.get(86428, "1_notfound")
                with pytest.raises(NotFoundError):
                    await api.media_gallery.download_attachment(86428, "1_ppeevgcy", "0_missing")
                with pytest.raises(ValidationError):
                    await api.media_gallery.transcript(86428, "1_ppeevgcy", format="bad")  # type: ignore[arg-type]
                with pytest.raises(ValidationError):
                    await api.media_gallery.download_thumbnail(86428, "1_ppeevgcy", width=0)

    asyncio.run(exercise_download_errors())

    env_403 = MockMediaEnvironment(lti_http_status=403)

    async def exercise_403() -> None:
        t = httpx.MockTransport(env_403.handler)
        async with httpx.AsyncClient(
            base_url=BASE_URL, transport=t, follow_redirects=False
        ) as h, httpx.AsyncClient(transport=t, follow_redirects=False) as d:
            async with MCVAPI(FakeAuth(), http_client=h, download_client=d) as api:
                with pytest.raises(AuthenticationRequired):
                    await api.media_gallery.list(86428)

    asyncio.run(exercise_403())

    env_denied = MockMediaEnvironment(lti_status=0)

    async def exercise_denied() -> None:
        t = httpx.MockTransport(env_denied.handler)
        async with httpx.AsyncClient(
            base_url=BASE_URL, transport=t, follow_redirects=False
        ) as h, httpx.AsyncClient(transport=t, follow_redirects=False) as d:
            async with MCVAPI(FakeAuth(), http_client=h, download_client=d) as api:
                with pytest.raises(UpstreamError):
                    await api.media_gallery.list(99999999)

    asyncio.run(exercise_denied())


def test_list_resets_kaltura_bootstrap_across_course_launches() -> None:
    env = MockMediaEnvironment()
    transport = httpx.MockTransport(env.handler)

    async def exercise() -> None:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
        ) as http_client, httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
        ) as download_client:
            async with MCVAPI(
                FakeAuth(),
                http_client=http_client,
                download_client=download_client,
            ) as api:
                await api.media_gallery.list(86428)
                await api.media_gallery.list(86429)

    asyncio.run(exercise())
    entry_fetches = [
        path
        for host, path, _, _ in env.seen_requests
        if host == "kaf.mycourseville.com" and path.startswith("/media/t/")
    ]
    assert len(entry_fetches) == 2
