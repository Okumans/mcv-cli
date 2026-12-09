from __future__ import annotations

from datetime import UTC

import pytest
from mcv_api.core.errors import (
    AuthenticationRequired,
    NotFoundError,
    ParseError,
    UpstreamError,
)
from mcv_api.resources.media_gallery.endpoints import (
    dash_manifest_url,
    detail_url,
    hls_manifest_url,
    lti_launch_url,
    progressive_manifest_url,
    thumbnail_url,
)
from mcv_api.resources.media_gallery.models import (
    MediaCaptionTrack,
    MediaEntry,
    MediaFlavor,
)
from mcv_api.resources.media_gallery.parser import (
    convert_caption,
    parse_attachment,
    parse_caption,
    parse_channel_cards,
    parse_channel_page_info,
    parse_channel_path,
    parse_comments_stats,
    parse_comments_tabs_payload,
    parse_endless_scroller_response,
    parse_entry_html_metadata,
    parse_entry_player_config,
    parse_flavor,
    parse_kaf_lti_redirect,
    parse_lti_launch_payload,
    select_caption_track,
    select_flavor,
)


def test_endpoints_build_expected_urls() -> None:
    assert (
        detail_url(86428)
        == "https://www.mycourseville.com/?q=courseville/course/86428/media_gallery"
    )
    assert lti_launch_url() == "https://www.mycourseville.com/?q=courseville/ajax/cvlti_launch"
    assert (
        progressive_manifest_url(
            "https://cdnapisec.kaltura.com", "2910381", "291038100", "1_abc", "1_flv"
        )
        == "https://cdnapisec.kaltura.com/p/2910381/sp/291038100/playManifest"
        "/entryId/1_abc/flavorId/1_flv/format/url/protocol/https"
    )
    assert (
        hls_manifest_url(
            "https://cdnapisec.kaltura.com",
            "2910381",
            "291038100",
            "1_abc",
            flavor_ids=["1_f1", "1_f2"],
        )
        == "https://cdnapisec.kaltura.com/p/2910381/sp/291038100/playManifest"
        "/entryId/1_abc/flavorIds/1_f1,1_f2/format/applehttp/protocol/https/a.m3u8"
    )
    assert (
        dash_manifest_url(
            "https://cdnapisec.kaltura.com", "2910381", "291038100", "1_abc", ks="ks-token"
        )
        == "https://cdnapisec.kaltura.com/p/2910381/sp/291038100/playManifest"
        "/entryId/1_abc/format/mpegdash/protocol/https/a.mpd?ks=ks-token"
    )
    assert (
        thumbnail_url("2910381", "291038100", "1_abc", width=320, height=180, second=60, slices=5)
        == "https://cfvod.kaltura.com/p/2910381/sp/291038100/thumbnail"
        "/entry_id/1_abc/width/320/height/180/type/3/vid_sec/60/vid_slices/5"
    )


def test_parse_lti_launch_payload_extracts_form_and_rejects_errors() -> None:
    form = parse_lti_launch_payload(
        {
            "status": 1,
            "html": (
                '<form id="ltiLaunchForm" '
                'action="https://kaf.mycourseville.com/hosted/index/course-gallery" '
                'method="post">'
                '<input type="hidden" name="oauth_consumer_key" value="kaf-key" />'
                '<input type="hidden" name="context_id" value="myCourseVille-2110575-2026-1" />'
                "</form>"
            ),
        },
        cv_cid=86428,
    )
    assert form.action == "https://kaf.mycourseville.com/hosted/index/course-gallery"
    assert form.fields == {
        "oauth_consumer_key": "kaf-key",
        "context_id": "myCourseVille-2110575-2026-1",
    }

    with pytest.raises(UpstreamError):
        parse_lti_launch_payload({"status": 0, "msg": "Access denied"}, cv_cid=999999)
    with pytest.raises(AuthenticationRequired):
        parse_lti_launch_payload({"status": 0, "msg": "Please login first"}, cv_cid=86428)
    with pytest.raises(ParseError):
        parse_lti_launch_payload({"status": 1, "html": "<div>No form</div>"}, cv_cid=86428)


def test_parse_kaf_lti_redirect_and_channel_path() -> None:
    path = parse_kaf_lti_redirect(
        '<script>window.location.href = '
        '"\\/channel\\/myCourseVille-2110575-2026-1\\/412622982";</script>',
        cv_cid=86428,
    )
    assert path == "/channel/myCourseVille-2110575-2026-1/412622982"
    assert parse_channel_path(path) == ("myCourseVille-2110575-2026-1", "412622982")

    with pytest.raises(AuthenticationRequired):
        parse_kaf_lti_redirect("<html>Access Denied</html>", cv_cid=86428)
    with pytest.raises(ParseError):
        parse_kaf_lti_redirect("<html>nothing</html>", cv_cid=86428)


def test_parse_channel_page_info_cards_and_scroller() -> None:
    html = """
    <div id="channelTabs"><a id="media-tab">17 Media</a></div>
    <ul id="gallery" class="channel-entries-gallery">
      <li class="galleryItem">
        <div class="photo-group thumb_wrapper" title="Lecture 01">
          <a class="item_link" href="/media/t/1_ppeevgcy/412622982">
            <img
              class="thumb_img"
              src="https://cfvod.kaltura.com/p/2910381/sp/291038100/thumbnail/entry_id/1_ppeevgcy"
            />
          </a>
        </div>
        <div class="thumb_icon" aria-label="Video"></div>
        <span class="duration">02:37:43</span>
        <span class="userLink">teacher1</span>
        <div class="stat_data"><a href="#bottom_tabs_anchor">3</a></div>
      </li>
      <li class="galleryItem">
        <div class="thumb_name_content_link">
          <a class="item_link" href="/media/t/1_god0k9wq/412622982">Mock Exam Audio</a>
        </div>
        <div class="thumb_icon" aria-label="Audio"></div>
        <span class="duration">32:38</span>
      </li>
    </ul>
    <script>
      $("#js-entry-date_1_ppeevgcy").append(kmsReact.DateRenderer, { date: 1755000000 });
      startEndlessScroller(
        'channelGallery',
        '\\/channel\\/myCourseVille-2110575-2026-1\\/412622982\\/sort\\/recent',
        ''
      );
    </script>
    """
    total, scroller = parse_channel_page_info(html)
    assert total == 17
    assert scroller == "/channel/myCourseVille-2110575-2026-1/412622982/sort/recent"

    cards = parse_channel_cards(
        html,
        cv_cid=86428,
        category_id="412622982",
        context_id="myCourseVille-2110575-2026-1",
    )
    assert len(cards) == 2
    assert cards[0].entry_id == "1_ppeevgcy"
    assert cards[0].title == "Lecture 01"
    assert cards[0].duration == "02:37:43"
    assert cards[0].duration_seconds == 9463
    assert cards[0].created_at == 1755000000
    assert cards[0].created_datetime is not None
    assert cards[0].created_datetime.astimezone(UTC).year == 2025
    assert cards[0].media_type == "Video"
    assert cards[0].owner == "teacher1"
    assert cards[0].comments_enabled is True
    assert cards[0].comment_count == 3
    assert str(cards[0].ref) == "mcv:media:86428:1_ppeevgcy"

    assert cards[1].entry_id == "1_god0k9wq"
    assert cards[1].title == "Mock Exam Audio"
    assert cards[1].duration_seconds == 1958
    assert cards[1].comments_enabled is False
    assert cards[1].comment_count is None

    assert parse_endless_scroller_response(
        {"content": [{"target": "#gallery", "content": "<li>ok</li>"}]}
    ) == ["<li>ok</li>"]
    assert parse_endless_scroller_response({"script": "stopEndlessScroller()"}) == []


def test_parse_entry_player_config_and_html_metadata() -> None:
    html = """
    <h1 class="entryTitle">Fallback Title</h1>
    <div id="Details"><div class="expandable">
      <div class="normalWordBreak">No description provided</div>
    </div></div>
    <script>
      var config = {
        "note": "contains }; inside string",
        "provider": {
          "partnerId": "2910381",
          "uiConfId": "52668172",
          "ks": "viewer-ks-secret",
          "env": {
            "serviceUrl": "https://www.kaltura.com/api_v3/",
            "cdnUrl": "https://cdnapisec.kaltura.com/"
          }
        }
      };
    </script>
    """
    bootstrap = parse_entry_player_config(html, entry_id="1_ppeevgcy")
    assert bootstrap.partner_id == "2910381"
    assert bootstrap.sub_partner_id == "291038100"
    assert bootstrap.ui_conf_id == "52668172"
    assert bootstrap.service_url == "https://www.kaltura.com/api_v3"
    assert bootstrap.cdn_url == "https://cdnapisec.kaltura.com"
    assert bootstrap.ks == "viewer-ks-secret"
    assert parse_entry_html_metadata(html) == ("Fallback Title", None)

    with pytest.raises(AuthenticationRequired):
        parse_entry_player_config("<html>Access Denied</html>", entry_id="1_ppeevgcy")
    with pytest.raises(NotFoundError):
        parse_entry_player_config("<html>Page not found</html>", entry_id="1_missing")


def test_parse_assets_and_ready_properties() -> None:
    flavor = parse_flavor(
        {
            "id": "1_zd167sny",
            "flavorParamsId": 487041,
            "width": 640,
            "height": 360,
            "bitrate": 500,
            "frameRate": 30,
            "fileExt": "mp4",
            "sizeInBytes": 8269354,
            "isOriginal": False,
            "isWeb": True,
            "status": 2,
        }
    )
    not_ready_flavor = parse_flavor({"id": "1_na", "status": 4, "size": 100})
    assert flavor.ready is True
    assert not_ready_flavor.ready is False
    assert not_ready_flavor.size_bytes == 102400

    caption = parse_caption(
        {
            "id": "0_cap1",
            "language": "English",
            "languageCode": "en",
            "format": 1,
            "isDefault": True,
            "status": 2,
        }
    )
    assert caption.format_name == "srt"
    assert caption.ready is True

    attachment = parse_attachment(
        {
            "id": "0_att1",
            "filename": "chat.txt",
            "fileExt": "txt",
            "size": 512,
            "status": 2,
        }
    )
    assert attachment.ready is True

    entry = MediaEntry(cv_cid=86428, entry_id="1_ppeevgcy", updated_at=1755000500)
    assert entry.updated_datetime is not None


def test_parse_comments_stats_and_threads() -> None:
    assert parse_comments_stats("$('#comments').html('2');") == 2
    assert parse_comments_stats("   ") is None

    disabled = parse_comments_tabs_payload(
        {"content": [{"content": "<h3>Comments are not allowed</h3>"}]},
        entry_id="1_ssruvdam",
    )
    assert disabled.comments_enabled is False
    assert disabled.comment_count is None
    assert disabled.comments == []

    populated = parse_comments_tabs_payload(
        {
            "content": [
                {
                    "content": (
                        '<div id="commentsWrapper">'
                        '<div data-comment-id="c1">'
                        '<span class="commentAuthor">Alice</span>'
                        '<span class="commentDate">Yesterday</span>'
                        '<p class="commentText">Great lecture!</p>'
                        '<div class="replies">'
                        '<div data-comment-id="c2">'
                        '<span class="commentAuthor">Bob</span>'
                        '<p class="commentText">Agreed.</p>'
                        "</div>"
                        "</div>"
                        "</div>"
                        "</div>"
                    )
                }
            ]
        },
        entry_id="1_ppeevgcy",
    )
    assert populated.comments_enabled is True
    assert populated.comment_count == 2
    assert len(populated.comments) == 1
    assert populated.comments[0].author == "Alice"
    assert populated.comments[0].replies[0].body == "Agreed."


def test_caption_selection_conversion_and_flavor_selection() -> None:
    tracks = [
        MediaCaptionTrack(
            id="c1",
            language="Thai",
            language_code="th",
            format_name="srt",
            status=2,
        ),
        MediaCaptionTrack(
            id="c2",
            language="English",
            language_code="en",
            format_name="srt",
            is_default=True,
            status=2,
        ),
    ]
    assert select_caption_track(tracks).id == "c2"
    assert select_caption_track(tracks, language="TH").id == "c1"
    with pytest.raises(NotFoundError):
        select_caption_track(tracks, language="fr")

    srt = (
        "1\n00:00:01,000 --> 00:00:03,500\n<b>Hello</b> world\n\n"
        "2\n00:00:04,000 --> 00:00:05,000\nSecond line\n"
    )
    vtt = convert_caption(srt, source_format="srt", target_format="vtt")
    assert vtt.startswith("WEBVTT\n\n")
    assert "00:00:01.000 --> 00:00:03.500" in vtt
    assert convert_caption(vtt, source_format="vtt", target_format="srt").startswith(
        "1\n00:00:01,000"
    )
    assert (
        convert_caption(srt, source_format="srt", target_format="txt")
        == "Hello world\nSecond line\n"
    )

    flavors = [
        MediaFlavor(
            id="f_orig",
            flavor_params_id=0,
            height=1080,
            is_original=True,
            is_web=False,
            status=2,
            file_ext="mp4",
        ),
        MediaFlavor(
            id="f_360",
            flavor_params_id=487041,
            height=360,
            bitrate_kbps=500,
            is_web=True,
            status=2,
            file_ext="mp4",
        ),
        MediaFlavor(
            id="f_720",
            flavor_params_id=487091,
            height=720,
            bitrate_kbps=1500,
            is_web=True,
            status=2,
            file_ext="mp4",
        ),
        MediaFlavor(
            id="f_na",
            flavor_params_id=999,
            height=1080,
            is_web=True,
            status=4,
            file_ext="mp4",
        ),
    ]
    assert select_flavor(flavors).id == "f_720"
    assert select_flavor(flavors, "360p").id == "f_360"
    assert select_flavor(flavors, "original").id == "f_orig"
    assert select_flavor(flavors, "487041").id == "f_360"
    assert select_flavor(flavors, "f_360").id == "f_360"
    with pytest.raises(NotFoundError):
        select_flavor(flavors, "4k")
    with pytest.raises(NotFoundError):
        select_flavor([MediaFlavor(id="f_na", status=4)])
