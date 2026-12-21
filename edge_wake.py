"""Register a per-user Edge host that only starts this copy of AeroGet."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import winreg

HOST = "com.aeroget.wake"
ROOT = Path(__file__).resolve().parent
KEY = r"Software\Microsoft\Edge\NativeMessagingHosts" + "\\"

# Embed fixed paths at installation. Never accept arguments, URLs or paths from a page.
SOURCE = r'''
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

class AeroGetWake {
    static int Main(string[] args) {
        if (args.Length < 1 || args[0] != @ORIGIN@) return 1;
        bool ok = false;
        try {
            var input = new BinaryReader(Console.OpenStandardInput());
            int n = input.ReadInt32();
            if (n < 1 || n > 128) return 1;
            var bytes = input.ReadBytes(n);
            if (bytes.Length != n || Encoding.UTF8.GetString(bytes) != "{\"action\":\"wake\"}") return 1;
            var launch = new ProcessStartInfo(@PYTHON@, "-B -X utf8 \"" + @SCRIPT@ + "\"");
            launch.UseShellExecute = false;
            launch.CreateNoWindow = true;
            launch.WorkingDirectory = @ROOT@;
            // The desktop must not inherit the browser's native messaging pipes.
            launch.RedirectStandardInput = launch.RedirectStandardOutput = launch.RedirectStandardError = true;
            using (var app = Process.Start(launch)) {
                app.StandardInput.Close();
                app.OutputDataReceived += delegate {};
                app.ErrorDataReceived += delegate {};
                app.BeginOutputReadLine();
                app.BeginErrorReadLine();
                ok = !app.HasExited;
            }
        } catch { ok = false; }
        var output = new BinaryWriter(Console.OpenStandardOutput());
        var reply = Encoding.UTF8.GetBytes(ok ? "{\"started\":true}" : "{\"started\":false}");
        output.Write(reply.Length);
        output.Write(reply);
        output.Flush();
        return ok ? 0 : 1;
    }
}
'''


def extension_id(extension):
    path = str(extension.resolve(strict=True))
    digest = hashlib.sha256(path.encode("utf-16-le")).hexdigest()[:32]
    return "".join(chr(97 + int(char, 16)) for char in digest)


def registered(host):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY + host) as key:
            return Path(winreg.QueryValueEx(key, "")[0])
    except FileNotFoundError:
        return None


def install(root, folder, host=HOST):
    origin = "chrome-extension://" + extension_id(root / "myidm" / "extension") + "/"
    script = (root / "Start-Integrated-Preview.py").resolve(strict=True)
    python = Path(sys.executable).with_name("pythonw.exe").resolve(strict=True)
    manifest = folder / (host + ".json")
    if registered(host) not in (None, manifest):
        raise RuntimeError("Another AeroGet host is already registered")
    source = SOURCE
    for key, value in dict(ORIGIN=origin, PYTHON=python, SCRIPT=script, ROOT=root).items():
        source = source.replace("@" + key + "@", json.dumps(str(value)))
    folder.mkdir(exist_ok=True, parents=True)
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    binary = folder / (host + ".exe")
    with tempfile.TemporaryDirectory(dir=folder) as d:
        temp = Path(d)
        code = temp / "Wake.cs"
        code.write_text(source, encoding="ascii")
        subprocess.run([str(csc), "/nologo", "/optimize+", "/target:exe",
                        "/out:" + str(temp / binary.name), str(code)], check=True)
        data = {"name":host, "description":"AeroGet desktop launcher", "path":str(binary),
                "type":"stdio", "allowed_origins":[origin]}
        (temp / manifest.name).write_text(json.dumps(data, indent=2), encoding="utf-8")
        (temp / binary.name).replace(binary)
        (temp / manifest.name).replace(manifest)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY + host) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest))
    return binary, origin


def remove(folder, host=HOST):
    if registered(host) != folder / (host + ".json"):
        return
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY + host)
    for ext in (".json", ".exe"):
        (folder / (host + ext)).unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install","remove"])
    args = parser.parse_args()
    dest = Path(os.environ["LOCALAPPDATA"]) / "AeroGet" / "EdgeWake"
    if args.action == "install":
        print("Edge wake registered:", *install(ROOT, dest))
    else:
        remove(dest)
