"""Public video addresses only. Reject credential-like parameters before requests."""

import re
from urllib.parse import parse_qsl, urlsplit


def public_query(value):
    if not value:
        return True
    if len(value) > 2048 or re.search(r"%(?![a-fA-F0-9]{2})", value):
        return False
    try:
        items = parse_qsl(value, keep_blank_values=True, max_num_fields=32, errors="strict")
    except ValueError:
        return False
    return bool(items) and all(
        re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", k)
        and not re.fullmatch(
            r"(?:.*[._-])?(?:auth(?:orization)?|(?:access|refresh|id)?token|cookie|password|passwd|pass|session(?:id)?|credential|secret|jwt|ticket|sid|key|api_?key|private_?key|bearer)",
            k,
            re.I,
        )
        and len(v) <= 1536
        and not re.search(r"[\x00-\x1f\x7f\\;]", v)
        for k, v in items
    )


def quality_index(labels, preferred):
    # Track ordering and expiring URLs may change between hover and click.
    if preferred in labels:
        return labels.index(preferred)
    height = preferred.split(" · ")[0]
    if height.endswith("p"):
        for i, label in enumerate(labels):
            if label.split(" · ")[0] == height:
                return i
    raise ValueError("所选画质已不可用，请刷新播放器后重新选择。")


def media_address(value, kind=None):
    if kind=="bili":
        from .page_url import page_url
        try:
            return isinstance(value,str) and 0<len(value)<180 and page_url(value)==value
        except ValueError:
            return False
    if (
        not isinstance(value, str)
        or not value.isascii()
        or len(value) > 4096
        or any(ord(ch) < 33 or ord(ch) == 127 for ch in value)
        or "#" in value
        or "\\" in value
    ):
        return False
    try:
        u = urlsplit(value)
        return bool(
            u.scheme in ("http", "https")
            and u.hostname
            and "@" not in u.netloc
            and u.port != 0
            and not u.netloc.endswith(":")
            and public_query(u.query)
            and kind in ("mp4", "m3u8", "mpd")
            and not u.path.lower().endswith((".m4s", ".ts", ".cmfv", ".cmfa", ".key"))
            and (
                not u.path.lower().endswith((".mp4", ".mpd", ".m3u8")) or u.path.lower().endswith("." + kind)
            )
        )
    except ValueError:
        return False
