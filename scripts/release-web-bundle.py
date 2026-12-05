"""Produce the Android JS-only OTA bundle and unsigned manifest for detached signing."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import zipfile

source, destination = map(Path, sys.argv[1:3])
revision, native_version = map(int, sys.argv[3:5])
destination.mkdir(parents=True, exist_ok=True)
archive = destination / f"bundle-{revision}.zip"
allowed = {".html", ".js", ".css", ".json", ".svg", ".png", ".ico", ".jpg", ".jpeg", ".webp", ".woff2",
           ".webmanifest", ".wasm", ".txt"}
with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
    for path in sorted(source.rglob("*")):
        if path.is_file() and path.suffix in allowed:
            bundle.write(path, path.relative_to(source).as_posix())
digest = base64.b64encode(hashlib.sha256(archive.read_bytes()).digest()).decode()
(destination / "latest.json").write_text(
    json.dumps({"revision": revision, "nativeVersion": native_version, "sha256": digest}), encoding="utf-8"
)
