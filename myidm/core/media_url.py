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
        and not re.search(
            r"auth|sig|token|key|cookie|pass|session|credential|secret|expires?|policy|jwt|ticket|^sid$|^hdn|^wstime$|^deadline$",
            k,
            re.I,
        )
        and len(v) <= 256
        and not re.search(r"[\x00-\x1f\x7f\\;]", v)
        for k, v in items
    )


def media_address(value):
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
            and u.path.lower().endswith((".mp4", ".mpd", ".m3u8"))
        )
    except ValueError:
        return False
