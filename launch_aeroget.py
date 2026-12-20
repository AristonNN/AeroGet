"""AeroGet portable executable entry. Normal mode delegates to the app UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import sys


APP_VERSION = "1.1.0"


def _report_option(args: list[str]) -> Path | None:
    if args == ["--self-test"]:
        return None
    if len(args) == 3 and args[:2] == ["--self-test", "--self-test-report"]:
        p = Path(args[2])
        # No implicit output location, directory creation, or overwrite.
        if p.is_absolute() and p.suffix.lower() == ".json" and p.parent.is_dir() and not os.path.lexists(p):
            return p
    raise ValueError("Use --self-test [--self-test-report <new-absolute-json-path>]")


def _probe() -> dict:
    # This is an in-process environment override only, not a settings change.
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    result = {
        "ok": False,
        "version": APP_VERSION,
        "python": platform.python_version(),
        "platform": platform.system(),
        "architecture": platform.machine(),
        "qt": None,
        "pyside": None,
        "platform_plugin": None,
        "assets": {"ico": False, "png": False, "edge_extension": False},
        "errors": [],
    }
    try:
        import PySide6
        from PySide6.QtCore import QLibraryInfo, qVersion
        from PySide6.QtGui import QIcon, QImage
        from PySide6.QtWidgets import QApplication, QWidget
        from myidm import ui

        result["qt"], result["pyside"] = qVersion(), PySide6.__version__
        if not callable(ui.main):
            raise RuntimeError("the app UI entry is not callable")
        plugin_root = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
        if os.name == "nt":
            for name in ("qwindows.dll", "qoffscreen.dll"):
                if not (plugin_root / "platforms" / name).is_file():
                    raise RuntimeError(f"missing Qt platform plugin: {name}")
        # A plain QWidget proves plugin startup; do not construct the main
        # app, bind local ports, or read/write settings and the real queue.
        app = QApplication.instance() or QApplication(["AeroGet self-test"])
        pane = QWidget()
        pane.resize(64, 32)
        app.processEvents()
        result["platform_plugin"] = app.platformName()
        package = Path(ui.__file__).resolve().parent
        icon = QIcon(str(package / "assets" / "aeroget.ico"))
        result["assets"]["ico"] = not icon.isNull() and not icon.pixmap(32, 32).isNull()
        result["assets"]["png"] = not QImage(str(package / "assets" / "aeroget-128.png")).isNull()
        try:
            edge = json.loads((package / "extension" / "manifest.json").read_text(encoding="utf-8-sig"))
            result["assets"]["edge_extension"] = edge.get("manifest_version") == 3
        except (OSError, ValueError, AttributeError):
            pass
        if result["platform_plugin"] != "offscreen":
            result["errors"].append("Qt did not select the offscreen plugin")
        for asset, found in result["assets"].items():
            if not found:
                result["errors"].append(f"missing or invalid packaged asset: {asset}")
        pane.close()
        result["ok"] = not result["errors"]
    except Exception as exc:  # The probe should write a diagnostic for the QA runner.
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    return result


def entry(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--self-test" not in args:
        if "--self-test-report" in args:
            return 2
        from myidm.ui import main

        return main()
    try:
        target = _report_option(args)
    except (ValueError, OSError):
        return 2
    result = _probe()
    if target is not None:
        try:
            # Exclusive creation also protects against a race after validation.
            with target.open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        except OSError:
            return 2
    elif sys.stdout is not None:
        print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(entry())
