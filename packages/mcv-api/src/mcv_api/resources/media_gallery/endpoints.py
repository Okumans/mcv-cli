"""Endpoint and URL builders for MyCourseVille Kaltura Media Gallery."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import quote

from ...core.constants import BASE_URL

KAF_BASE_URL = "https://kaf.mycourseville.com"
KALTURA_DEFAULT_SERVICE_URL = "https://www.kaltura.com/api_v3"
KALTURA_DEFAULT_CDN_URL = "https://cdnapisec.kaltura.com"
KALTURA_THUMBNAIL_BASE_URL = "https://cfvod.kaltura.com"


def detail_url(cv_cid: int) -> str:
    """Return the MyCourseVille course Media Gallery page URL."""

    return f"{BASE_URL}/?q=courseville/course/{cv_cid}/media_gallery"


def lti_launch_url() -> str:
    """Return the read-only AJAX endpoint returning the LTI 1.1 launch form."""

    return f"{BASE_URL}/?q=courseville/ajax/cvlti_launch"


def entry_url(entry_id: str, category_id: str) -> str:
    """Return the KAF entry page URL within a course channel category."""

    return f"{KAF_BASE_URL}/media/t/{quote(entry_id, safe='')}/{quote(category_id, safe='')}"


def stats_url(entry_id: str) -> str:
    """Return the KAF AJAX endpoint returning comment count/stats script."""

    return f"{KAF_BASE_URL}/default/entry/get-stats/id/{quote(entry_id, safe='')}"


def comments_tab_url(entry_id: str, category_id: str) -> str:
    """Return the KAF AJAX endpoint returning the entry comments tab HTML."""

    safe_entry = quote(entry_id, safe="")
    safe_category = quote(category_id, safe="")
    return (
        f"{KAF_BASE_URL}/comments/index/index/module/default/controller/entry/"
        f"action/get-tabs/id/{safe_entry}/categoryid/{safe_category}/format/ajax/"
        f"entryId/{safe_entry}"
    )


def service_index_url(service_url: str = KALTURA_DEFAULT_SERVICE_URL) -> str:
    """Return the Kaltura ``api_v3`` index endpoint."""

    return f"{service_url.rstrip('/')}/index.php"


def multirequest_url(service_url: str = KALTURA_DEFAULT_SERVICE_URL) -> str:
    """Return the Kaltura ``multirequest`` endpoint."""

    return f"{service_index_url(service_url)}?service=multirequest"


def service_action_url(
    service: str,
    action: str,
    service_url: str = KALTURA_DEFAULT_SERVICE_URL,
) -> str:
    """Return a Kaltura ``api_v3`` single-service action endpoint."""

    return (
        f"{service_index_url(service_url)}"
        f"?service={quote(service, safe='')}&action={quote(action, safe='')}"
    )


def progressive_manifest_url(
    cdn_url: str,
    partner_id: str,
    sub_partner_id: str,
    entry_id: str,
    flavor_id: str,
) -> str:
    """Return the Kaltura ``playManifest`` progressive (``format/url``) URL."""

    return (
        f"{cdn_url.rstrip('/')}/p/{quote(partner_id, safe='')}/sp/{quote(sub_partner_id, safe='')}"
        f"/playManifest/entryId/{quote(entry_id, safe='')}"
        f"/flavorId/{quote(flavor_id, safe='')}/format/url/protocol/https"
    )


def original_download_manifest_url(
    cdn_url: str,
    partner_id: str,
    sub_partner_id: str,
    entry_id: str,
) -> str:
    """Return the Kaltura ``playManifest`` original-source download URL."""

    return (
        f"{cdn_url.rstrip('/')}/p/{quote(partner_id, safe='')}/sp/{quote(sub_partner_id, safe='')}"
        f"/playManifest/entryId/{quote(entry_id, safe='')}"
        "/format/download/protocol/https/flavorParamIds/0"
    )


def hls_manifest_url(
    cdn_url: str,
    partner_id: str,
    sub_partner_id: str,
    entry_id: str,
    *,
    flavor_ids: Sequence[str] | None = None,
) -> str:
    """Return the Kaltura ``playManifest`` HLS (``format/applehttp``) URL."""

    base = (
        f"{cdn_url.rstrip('/')}/p/{quote(partner_id, safe='')}/sp/{quote(sub_partner_id, safe='')}"
        f"/playManifest/entryId/{quote(entry_id, safe='')}"
    )
    if flavor_ids:
        joined = ",".join(quote(fid, safe="") for fid in flavor_ids)
        base = f"{base}/flavorIds/{joined}"
    return f"{base}/format/applehttp/protocol/https/a.m3u8"


def dash_manifest_url(
    cdn_url: str,
    partner_id: str,
    sub_partner_id: str,
    entry_id: str,
    *,
    ks: str | None = None,
) -> str:
    """Return the Kaltura ``playManifest`` MPEG-DASH (``format/mpegdash``) URL."""

    url = (
        f"{cdn_url.rstrip('/')}/p/{quote(partner_id, safe='')}/sp/{quote(sub_partner_id, safe='')}"
        f"/playManifest/entryId/{quote(entry_id, safe='')}"
        "/format/mpegdash/protocol/https/a.mpd"
    )
    if ks:
        return f"{url}?ks={quote(ks, safe='')}"
    return url


def thumbnail_url(
    partner_id: str,
    sub_partner_id: str,
    entry_id: str,
    *,
    base_url: str = KALTURA_THUMBNAIL_BASE_URL,
    version: int | str | None = None,
    width: int | None = None,
    height: int | None = None,
    second: int | None = None,
    slices: int | None = None,
) -> str:
    """Build a Kaltura CloudFront thumbnail URL with optional resize/frame/filmstrip options."""

    parts = [
        base_url.rstrip("/"),
        "p",
        quote(partner_id, safe=""),
        "sp",
        quote(sub_partner_id, safe=""),
        "thumbnail",
        "entry_id",
        quote(entry_id, safe=""),
    ]
    if version is not None:
        parts.extend(("version", quote(str(version), safe="")))
    if width is not None:
        parts.extend(("width", str(width)))
    if height is not None:
        parts.extend(("height", str(height)))
    if width is not None and height is not None:
        parts.extend(("type", "3"))
    if second is not None:
        parts.extend(("vid_sec", str(second)))
    if slices is not None:
        parts.extend(("vid_slices", str(slices)))
    return "/".join(parts)
