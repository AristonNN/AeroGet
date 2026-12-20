"""每轮下载固定代理设置。只有显式直连模式允许打开到源站的套接字。"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from urllib.parse import unquote, urlsplit

SYSTEM = "system"
MODES = {"direct": "直连", "system": "跟随系统代理", "http": "手动 HTTP", "socks5": "手动 SOCKS5"}


class ConfigurationError(ValueError):
    """需要用户处理的配置或认证错误，禁止自动切换连接方式。"""


class Unavailable(ConnectionError):
    """由 v0.5 等待代理策略处理。"""


@dataclass(frozen=True)
class Endpoint:
    kind: str
    host: str
    port: int
    auth: tuple[str, str] | None = field(default=None, repr=False)

    @property
    def label(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.kind.upper()}  {host}:{self.port}"


def parse(value: str, default="socks5") -> Endpoint:
    try:
        if not isinstance(value, str) or not value or any(ord(c) <= 32 for c in value):
            raise ValueError
        p = urlsplit(value if "://" in value else default + "://" + value)
        if p.scheme not in ("socks5", "socks5h", "http") or not p.hostname or not p.port:
            raise ValueError
        if p.path not in ("", "/") or p.query or p.fragment or "\\" in p.netloc:
            raise ValueError
        auth = None
        if p.username is not None:
            auth = (unquote(p.username), unquote(p.password or ""))
            if not auth[0] or max(len(x.encode()) for x in auth) > 255:
                raise ValueError
        return Endpoint("http" if p.scheme == "http" else "socks5", p.hostname, p.port, auth)
    except ValueError:
        raise ConfigurationError(
            "请填写有效的 HTTP 或 SOCKS5 代理地址和端口，例如 127.0.0.1:7890"
        ) from None


def selection(mode, address):
    if mode == "direct":
        return None
    if mode == SYSTEM:
        return SYSTEM
    raw = address.strip()
    if mode not in ("http", "socks5") or parse(raw, mode).kind != mode:
        raise ConfigurationError("代理协议与所选模式不一致")
    return raw if "://" in raw else mode + "://" + raw


def mode_of(value):
    if value is None:
        return "direct"
    if value == SYSTEM:
        return SYSTEM
    return parse(value).kind


def from_record(record):
    value = record.get("proxy")
    if value == "" and "proxy_mode" not in record:
        value = None
    mode = record.get("proxy_mode")
    if mode == SYSTEM and value is None:
        return SYSTEM
    if mode is None and value is not None and value != SYSTEM:
        # v0.5 允许省略 SOCKS5 默认端口；仅迁移旧队列，手动新建仍需明确端口。
        if not isinstance(value, str):
            raise ConfigurationError("无效的旧代理配置")
        old = urlsplit(value if "://" in value else "socks5://" + value)
        if (
            old.scheme in ("socks5", "socks5h")
            and old.hostname
            and old.port is None
            and not old.netloc.endswith(":")
        ):
            value = old._replace(netloc=old.netloc + ":1080").geturl()
    actual = mode_of(value)
    if mode is not None and mode != actual:
        raise ConfigurationError("队列中的代理模式与地址不一致")
    return value


@dataclass(frozen=True)
class WindowsSettings:
    servers: str = field(repr=False)
    bypass: str = field(default="", repr=False)

    def endpoint(self, url):
        target = urlsplit(url)
        host = (target.hostname or "").lower()
        port = target.port or (443 if target.scheme == "https" else 80)
        for token in self.bypass.lower().split(";"):
            token = token.strip()
            if not token:
                continue
            if "://" in token:
                scheme, token = token.split("://", 1)
                if scheme != target.scheme:
                    continue
            if (token == "<local>" and "." not in host and ":" not in host) or any(
                fnmatchcase(name, token) for name in (host, f"{host}:{port}")
            ):
                raise ConfigurationError("此地址在 Windows 代理例外列表中，已阻止直连")
        choices = {}
        for entry in self.servers.split(";"):
            if not entry.strip():
                continue
            name, sep, addr = entry.partition("=")
            choices[name.strip().lower() if sep else "*"] = addr.strip() if sep else name.strip()
        for key in (target.scheme, "*", "socks"):
            if key in choices:
                try:
                    return parse(choices[key], "socks5" if key == "socks" else "http")
                except ConfigurationError:
                    raise Unavailable("Windows 代理地址或协议无效，请检查系统设置") from None
        raise Unavailable(f"Windows 未设置适用于 {target.scheme.upper()} 的代理，已阻止直连")


def windows_settings() -> WindowsSettings:
    """只读当前用户的静态 Internet 设置，不执行自动配置脚本。"""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        ) as key:

            def read(name, default=""):
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except FileNotFoundError:
                    return default

            if read("AutoConfigURL"):
                raise Unavailable("暂不支持 Windows PAC 脚本，请使用手动代理")
            if read("ProxyEnable", 0) != 1:
                raise Unavailable("Windows 系统代理未启用，请启动代理并开启系统代理")
            servers = read("ProxyServer")
            bypass = read("ProxyOverride")
            if not isinstance(servers, str) or not isinstance(bypass, str) or not servers.strip():
                raise Unavailable("Windows 系统代理地址缺失或无效")
            return WindowsSettings(servers, bypass)
    except Unavailable:
        raise
    except (ImportError, OSError):
        raise Unavailable("无法读取 Windows 系统代理，已阻止直连") from None


class Route:
    def __init__(self, value):
        self.settings = windows_settings() if value == SYSTEM else None
        self.manual = parse(value) if value is not None and value != SYSTEM else None

    def check(self):
        if self.settings is not None and self.settings != windows_settings():
            raise Unavailable("Windows 代理设置已变化，重试时将使用新设置并核实断点")

    def endpoint(self, url):
        self.check()
        return self.settings.endpoint(url) if self.settings else self.manual


def describe(value, url):
    if value is None:
        return "直连"
    try:
        if value == SYSTEM:
            return "系统代理 · " + windows_settings().endpoint(url).label
        return "手动 " + parse(value).label
    except (ValueError, Unavailable) as e:
        return ("系统代理 · " if value == SYSTEM else "手动代理 · ") + str(e)
