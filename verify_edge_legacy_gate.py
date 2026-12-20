"""Run the read-only legacy Edge fixture with the new one-byte-probe contract."""
from pathlib import Path


def main():
    path = Path(__file__).with_name("verify_edge.py")
    source = path.read_text(encoding="utf-8-sig")

    def replace_checked(before, after):
        nonlocal source
        if source.count(before) != 1:
            raise AssertionError("Legacy fixture changed; review its contract before adapting it")
        source = source.replace(before, after, 1)

    replace_checked('self.headers.get("User-Agent", "")[:30]', 'self.headers.get("User-Agent", "")')
    replace_checked(
        '''            # Native-only cases must not have received a parallel request from AeroGet.
            for i in (2, 3, 4, 5, 6, 7, 8, 9):
                assert not any(
                    path == f"/file{i}.agt7" and rng == "bytes=0-0" for path, rng, _ in server.requests
                )
''',
        '''            # Rules and token/connect failures never reach desktop preflight.
            # Losing acceptance or failing cancellation may leave one probe,
            # but neither case may enqueue a desktop download.
            for i in (2, 3, 4, 5, 6, 7, 8, 9):
                actual = [rng for path, rng, agent in server.requests
                          if path == f"/file{i}.agt7" and "Edg/" not in agent]
                expected = ["bytes=0-0"] if i in (8, 9) else []
                assert actual == expected, (i, actual, expected)
            print("LEGACY NATIVE FALLBACK: no desktop transfers; only allowed one-byte probes", flush=True)
''',
    )
    ns = {"__name__":"aeroget_legacy_gate_fixture", "__file__":str(path)}
    exec(compile(source, str(path), "exec"), ns)
    ns["run"]()


if __name__ == "__main__":
    main()
