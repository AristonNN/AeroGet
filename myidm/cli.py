"""命令行入口：AeroGet <url> [-o 文件] [-c 连接数] [-p 代理] [--header K:V] [--limit KB/s] [--checksum ...]"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .core.dl import RateLimiter, Task, safe_filename


def guess_name(url: str) -> str:
    name = safe_filename(unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "download.bin")
    return name if "." in name else name + ".bin"


async def run(args: argparse.Namespace) -> int:
    if args.output:
        dest = Path(args.output)
    else:
        base = Path(args.dir) if args.dir else Path.home() / "Downloads"
        dest = base / guess_name(args.url)
    headers: dict[str, str] = {}
    for h in args.header or []:
        if ":" in h:
            k, v = h.split(":", 1)
            headers[k.strip()] = v.strip()
    last = [0.0]

    def progress(done: int, total: int, speed: float) -> None:
        now = time.monotonic()
        if now - last[0] < 0.5:
            return
        last[0] = now
        pct = done * 100 / total if total else 0
        sys.stdout.write(
            f"\r{pct:5.1f}%  {done / 1048576:8.1f} / {total / 1048576:.1f} MB  {speed / 1048576:6.2f} MB/s"
        )
        sys.stdout.flush()

    limiter = RateLimiter(args.limit * 1024.0) if args.limit > 0 else None
    task = Task(
        url=args.url,
        dest=dest,
        conns=args.conns,
        proxy=args.proxy,
        headers=headers,
        progress=progress,
        log=lambda m: print(f"\n[{m}]", file=sys.stderr),
        checksum=args.checksum,
        retries=args.retries,
        limiter=limiter,
    )
    t0 = time.monotonic()
    path = await task.run()
    dt = time.monotonic() - t0
    size = path.stat().st_size
    print(f"\n完成：{path}  {size / 1048576:.1f}MB  {dt:.1f}s  {size / 1048576 / dt:.2f} MB/s")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="AeroGet", description="AeroGet 多线程分段下载器 v0.6.0-dev")
    ap.add_argument("url")
    ap.add_argument("-o", "--output", help="保存为指定文件")
    ap.add_argument("-d", "--dir", help="保存目录")
    ap.add_argument("-c", "--conns", type=int, default=32, help="连接上限（默认 32，动态调整）")
    ap.add_argument(
        "-p", "--proxy", default=None, help="system、http://主机:端口 或 socks5://主机:端口，省略时直连"
    )
    ap.add_argument("--header", action="append", help="请求头，格式 'Key: Value'，可重复")
    ap.add_argument("--limit", type=int, default=0, help="限速 KB/s（0=不限）")
    ap.add_argument("--checksum", default="", help="完成后校验 SHA256/MD5")
    ap.add_argument("--retries", type=int, default=5, help="分片重试次数")
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
