"""Run all offline regression tests with a disposable application profile."""

import os
import sys
import tempfile
import unittest


def main():
    with tempfile.TemporaryDirectory(prefix="aeroget-v07-") as tmp:
        os.environ.update(APPDATA=tmp, NO_PROXY="localhost,127.0.0.1", QT_QPA_PLATFORM="offscreen")
        names = [
            "myidm.test_download",
            "myidm.test_recovery",
            "myidm.test_local_api",
            "myidm.test_proxy",
            "myidm.test_proxy_ui",
            "myidm.test_batch",
            "myidm.test_handoff",
        ]
        suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return int(not result.wasSuccessful())


if __name__ == "__main__":
    sys.exit(main())
