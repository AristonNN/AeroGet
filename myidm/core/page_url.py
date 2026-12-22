"""Lightweight video page recognition for plain file queues."""
import re
from urllib.parse import parse_qs, urlsplit

ID = re.compile(r"(?:BV[A-Za-z0-9]{10}|av[1-9]\d{0,17})", re.I)


def page_url(value):
    if ID.fullmatch(value):
        value = "https://www.bilibili.com/video/" + value
    u = urlsplit(value)
    if u.hostname not in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"} or not u.path.startswith("/video/"):
        return ""
    vid = u.path.removeprefix("/video/").removesuffix("/")
    if (u.scheme not in ("http", "https") or u.username is not None or u.port is not None or not ID.fullmatch(vid)):
        raise ValueError("请输入 B 站视频页链接或完整的 BV、av 号。")
    part = parse_qs(u.query, keep_blank_values=True, max_num_fields=128).get("p", ["1"])
    if len(part)!=1 or not re.fullmatch(r"[1-9]\d{0,4}", part[0]):
        raise ValueError("B 站分 P 编号无效。")
    vid = ("BV" if vid[:2].upper()=="BV" else "av") + vid[2:]
    return "https://www.bilibili.com/video/" + vid + "/" + ("?p="+part[0] if part[0]!="1" else "")
