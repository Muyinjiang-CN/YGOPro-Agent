"""Build and verify a Windows share archive from a fresh PyInstaller onedir build."""
from __future__ import annotations

import argparse
from importlib.metadata import distribution
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


def package(dist: Path, archive: Path) -> None:
    here = Path(__file__).resolve().parent
    dist = dist.resolve(strict=True)
    runtime = dist / "_internal"
    if not runtime.is_dir() or runtime.resolve().parent != dist:
        raise ValueError("Missing shared runtime")
    installer = distribution("pyinstaller")
    license_path = next(p for p in installer.files if p.as_posix().endswith(".dist-info/licenses/COPYING.txt"))
    files = {
        "YGOAgent.exe": dist / "YGOAgent.exe",
        "YGOAgentCLI.exe": dist / "YGOAgentCLI.exe",
        "使用指南.txt": here.parent / "GUIDE.md",
        "example_agent.py": here.parent / "example_agent.py",
        "licenses/Python.txt": Path(sys.base_prefix) / "LICENSE.txt",
        "licenses/PyInstaller.txt": Path(installer.locate_file(license_path)),
    }
    for item in sorted(runtime.rglob("*")):
        if item.is_file():
            if (not item.resolve().is_relative_to(runtime)
                    or item.suffix.lower() in {".yrp", ".ydk", ".cdb", ".jsonl", ".conf", ".log", ".ypk"}):
                raise ValueError(f"Unexpected file in runtime: {item.name}")
            files[item.relative_to(dist).as_posix()] = item
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as z:
        for name, path in files.items():
            entry = ZipInfo("YGOAgent/" + name)
            entry.compress_type = ZIP_DEFLATED
            z.writestr(entry, path.read_bytes())
    with ZipFile(archive) as z:
        if len(files) != len(z.namelist()) or z.testzip() is not None:
            raise ValueError("Archive integrity check failed")
        print(f"Verified {len(files)} files in {archive.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    package(args.dist, args.archive)
