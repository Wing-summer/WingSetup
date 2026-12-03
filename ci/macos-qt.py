#!/usr/bin/env python3
# Copyright (c) 2026, wingsummer
# SPDX-License-Identifier: BSD-3-Clause

"""Extract an official Qt SDK for a macOS target without executing its tools."""

import argparse
import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET


def fetch(url: str, output: Path) -> None:
    """Download one Qt repository file with transient error retries."""
    subprocess.run(["curl", "-fsSL", "--retry", "3", "--proto", "=https",
                    url, "-o", str(output)], check=True)


def install(directory: Path, version: str) -> None:
    """Verify each Qt module archive before extracting and publishing the SDK."""
    compact = version.replace(".", "")
    release = f"qt6_{compact}"
    base = f"https://download.qt.io/online/qtsdkrepository/mac_x64/desktop/{release}/{release}"
    package = f"qt.qt6.{compact}.clang_64"
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent) as temporary:
        work = Path(temporary)
        fetch(f"{base}/Updates.xml", work / "Updates.xml")
        metadata = ET.parse(work / "Updates.xml")
        entry = next(item for item in metadata.findall("PackageUpdate")
                     if item.findtext("Name") == package)
        build = entry.findtext("Version")
        archives = entry.findtext("DownloadableArchives", "").split(", ")
        target = work / "target"
        for module in ("qtbase", "qtsvg", "qttools", "qttranslations"):
            [archive] = [name for name in archives if name.startswith(module + "-")]
            url = f"{base}/{package}/{build}{archive}"
            fetch(url + ".sha1", work / "checksum")
            fetch(url, work / archive)
            with (work / archive).open("rb") as stream:
                if hashlib.file_digest(stream, "sha1").hexdigest() != (work / "checksum").read_text().split()[0].lower():
                    raise ValueError(f"Invalid Qt archive checksum: {archive}")
            subprocess.run(["7z", "x", "-y", "-bso0", f"-o{target}", str(work / archive)],
                           check=True)
            (work / archive).unlink()
        target.rename(directory)


def main() -> None:
    """Install the requested universal macOS Qt SDK."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    install(args.directory.resolve(), args.version)


if __name__ == "__main__":
    main()
