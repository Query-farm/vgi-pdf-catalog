"""Build a relocatable VGI worker and archive it under DuckDB's platform name."""

import gzip
import hashlib
import platform
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tomllib
import zipfile
from importlib.metadata import distributions
from pathlib import Path

NAME = "vgi-pdf-extractor"
VERSION = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]


def build():
    """Freeze the locked production environment. No Python or uv needed on the client."""
    stage = Path("build/native")
    stage.mkdir(parents=True, exist_ok=True)
    entry = stage / "launcher.py"
    entry.write_text("from pdf_catalog_worker.worker import main\nmain()\n")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--noupx",
            "--name",
            NAME,
            "--specpath",
            str(stage),
            "--distpath",
            "build/frozen",
            "--copy-metadata",
            "vgi-python",
            "--copy-metadata",
            "vgi-rpc",
            "--collect-data",
            "pdf_catalog_worker",
            "--collect-data",
            "pdfminer",
            "--collect-all",
            "pypdfium2_raw",
            "--collect-data",
            "pypdfium2",
            "--collect-binaries",
            "pyarrow",
            str(entry),
        ],
        check=True,
    )
    return Path("build/frozen") / NAME


def archive(root, target):
    """Leave exactly one entry point for VGI's executable discovery."""
    system = {"darwin": "osx", "win32": "windows", "linux": "linux"}[sys.platform]
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}[platform.machine().lower()]
    if target != f"{system}_{arch}":
        raise ValueError(f"Refusing to label {system}_{arch} as {target}")
    dest = Path("build/assets")
    dest.mkdir(parents=True, exist_ok=True)
    stem = f"{NAME}-v{VERSION}-{target}"
    (root / "LICENSE").write_bytes(Path("LICENSE").read_bytes())
    notices = root / "licenses"
    notices.mkdir(exist_ok=True)
    candidates = (Path(sysconfig.get_path("stdlib")), Path(sys.base_prefix))
    license_file = next(base / "LICENSE.txt" for base in candidates if (base / "LICENSE.txt").exists())
    shutil.copyfile(license_file, notices / "Python.txt")
    for dist in distributions():
        for file in dist.files or []:
            if file.name.lower().startswith(("license", "copying", "notice", "copyright")):
                dest_file = notices / dist.name / file.name
                dest_file.parent.mkdir(exist_ok=True)
                if file.locate().is_file():
                    shutil.copyfile(file.locate(), dest_file)
    if system == "windows":
        path = dest / (stem + ".zip")
        assert list(root.rglob("*.exe")) == [root / (NAME + ".exe")]
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
            for item in sorted(root.rglob("*")):
                if item.is_file():
                    out.write(item, item.relative_to(root))
    else:
        path = dest / (stem + ".tar.gz")

        def permissions(info):
            info.mode = 0o755 if info.isdir() or info.name == NAME else 0o644
            return info

        # VGI rejects hard links and parent-relative symlinks. GNU headers
        # preserve long library paths in its streaming tar reader.
        # VGI accepts the fixed gzip header. tarfile.open(path, "w:gz")
        # sets FNAME, which its decoder deliberately rejects.
        with (
            path.open("wb") as raw,
            gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=5, mtime=0) as stream,
            tarfile.open(fileobj=stream, mode="w|", format=tarfile.GNU_FORMAT, dereference=True) as out,
        ):
            for item in sorted(root.iterdir()):
                out.add(item, arcname=item.name, filter=permissions)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    (dest / (stem + ".sha256")).write_text(f"{digest}  {path.name}\n", encoding="ascii", newline="\n")
    print(path, path.stat().st_size, digest)


if __name__ == "__main__":
    archive(build(), sys.argv[1])
