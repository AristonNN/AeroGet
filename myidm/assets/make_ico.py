"""Pack AeroGet PNG sizes into a multi-size Windows .ico."""

from __future__ import annotations

import struct
from pathlib import Path

ASSETS = Path(__file__).resolve().parent
SIZES = [16, 24, 32, 48, 64, 128, 256]


def main() -> None:
    images = []
    for size in SIZES:
        data = (ASSETS / f"aeroget-{size}.png").read_bytes()
        images.append((size, data))

    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = []
    for size, data in images:
        width = 0 if size == 256 else size
        height = 0 if size == 256 else size
        entries.append(struct.pack("<BBBBHHII", width, height, 0, 0, 1, 32, len(data), offset))
        offset += len(data)

    out = ASSETS / "aeroget.ico"
    out.write_bytes(header + b"".join(entries) + b"".join(data for _, data in images))
    print(f"wrote {out} ({out.stat().st_size} bytes, {len(images)} sizes)")


if __name__ == "__main__":
    main()
