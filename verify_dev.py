import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path

with tempfile.TemporaryDirectory(dir=Path.cwd()) as d:
    os.environ.update(
        APPDATA=d,
        LOCALAPPDATA=d,
        HOME=d,
        USERPROFILE=d,
        QT_QPA_PLATFORM="offscreen",
        NO_PROXY="127.0.0.1,localhost",
    )
    if len(sys.argv) > 1:
        sys.argv.pop(0)
        runpy.run_path(sys.argv[0], run_name="__main__")
    else:
        tests = unittest.defaultTestLoader.discover("myidm", pattern="test*.py", top_level_dir=".")
        result = unittest.TextTestRunner(verbosity=2).run(tests)
        sys.exit(int(not result.wasSuccessful()))
