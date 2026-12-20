"""自测：用 Cloudflare 测速文件对比 1 / 8 / 16 连接的吞吐。"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from myidm.core.dl import Task  # noqa: E402

URL = "https://speed.cloudflare.com/__down?bytes=200000000"  # 200MB
PROXY = "socks5://127.0.0.1:7890"
OUT = Path(r"D:\myidm-test")


async def one(conns: int) -> None:
    dest = OUT / f"cf-{conns}.bin"
    dest.unlink(missing_ok=True)
    (OUT / f"cf-{conns}.bin.part").unlink(missing_ok=True)
    samples: list[float] = []

    def progress(done: int, total: int, speed: float) -> None:
        samples.append(speed / 1048576)

    task = Task(url=URL, dest=dest, conns=conns, proxy=PROXY, progress=progress)
    t0 = time.monotonic()
    path = await task.run()
    dt = time.monotonic() - t0
    size = path.stat().st_size
    avg = size / 1048576 / dt
    peak = max(samples) if samples else 0
    print(f"conns={conns:2d}  {size/1048576:6.1f}MB in {dt:5.1f}s  avg={avg:5.2f} MB/s  peak={peak:5.2f} MB/s", flush=True)
    path.unlink(missing_ok=True)


async def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for conns in (1, 8, 16):
        try:
            await one(conns)
        except Exception as e:  # noqa: BLE001
            print(f"conns={conns} failed: {type(e).__name__}: {e}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
