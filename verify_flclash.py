"""Opt-in smoke test using only the local HTTP/SOCKS5 listener and a temporary local origin."""

import asyncio
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from myidm.core import proxy
from myidm.core.dl import Task
from myidm.handoff import preflight
from myidm.test_batch import Files, contents


async def run():
    endpoint = proxy.windows_settings().endpoint("https://example.invalid/")
    assert endpoint.host == "127.0.0.1" and endpoint.auth is None
    with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer(("127.0.0.1", 0), Files) as origin:
        threading.Thread(target=origin.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        link = f"http://127.0.0.1:{origin.server_port}/file-0.zip"
        print("Windows", proxy.describe(proxy.SYSTEM, link))
        connect = asyncio.open_connection
        calls = []

        async def checked(host, port, **kwargs):
            assert (host, port) == (endpoint.host, endpoint.port), "unexpected direct connection"
            calls.append(port)
            return await connect(host, port, **kwargs)

        try:
            with patch.object(asyncio, "open_connection", checked):
                for kind in ("http", "socks5"):
                    calls.clear()
                    manual = f"{kind}://{endpoint.host}:{endpoint.port}"
                    size, _ = await asyncio.wait_for(preflight(link, manual), 4)
                    expected = dict(name="file-0.zip", mime="application/zip", size=size)
                    dst = Path(root) / (kind + ".zip")
                    out = await asyncio.wait_for(
                        Task(link, dst, proxy=manual, conns=1, expected=expected).run(), 6
                    )
                    assert out.read_bytes() == contents("/file-0.zip") and len(calls) >= 2
                    print("PASS", kind, endpoint.port, len(calls), "connections; exact ZIP content")
        finally:
            origin.shutdown()


if __name__ == "__main__":
    asyncio.run(run())
