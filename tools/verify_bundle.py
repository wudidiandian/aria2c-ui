"""Check the actual onefile bundle, not only its staging area."""
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader

archive = CArchiveReader("dist/Aria2cUI.exe")
entries = {name.replace(chr(92), "/"): name for name in archive.toc}
for name in ("src/extension/background.js", "src/extension/manifest.json",
             "src/frontend/index.html", "src/frontend/js/app.js", "src/frontend/js/i18n.js",
             "aria2c/aria2c.exe", "native_host/Aria2cUINativeHost.exe"):
    source = Path(name)
    if name.startswith("native_host/"):
        source = Path("build/host-dist/Aria2cUINativeHost") / source.name
    if archive.extract(entries[name]) != source.read_bytes():
        raise RuntimeError(f"Contents differ for {name}")
if not any(name.startswith("native_host/_internal/python") and name.endswith(".dll") for name in entries):
    raise RuntimeError("Missing Native Host runtime")
print("Onefile resources verified")
