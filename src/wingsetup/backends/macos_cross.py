# Copyright (c) 2026, wingsummer
# SPDX-License-Identifier: BSD-3-Clause
# See LICENSE in the project root for license information.

"""Deploy Darwin Qt binaries and create HFS+ disk images from Linux."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from ..model import SetupError

#: Bundle-relative location of shared libraries searched by the main executable.
FrameworkRpath = "@executable_path/../Frameworks"


def deploy_qt(bundle: Path, entry: Path, qt: Path, plugins: tuple[str, ...],
              extra_code: tuple[Path, ...], run: Callable[[list[str]], str]) -> None:
    """Deploy selected plugins and all Qt frameworks needed by bundle code.

    The target SDK is inspected as data. Every non-system dependency must
    resolve inside the resulting bundle.
    """
    frameworks = bundle / "Contents/Frameworks"
    frameworks.mkdir(parents=True, exist_ok=True)
    pending = [entry, *extra_code]
    for relative_name in plugins:
        source = qt / "plugins" / relative_name
        if not source.is_file():
            raise SetupError(f"Missing Qt plugin: {source}")
        destination = bundle / "Contents/PlugIns" / relative_name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        pending.append(destination)

    inspected: set[Path] = set()
    while pending:
        binary = pending.pop().resolve()
        if binary in inspected:
            continue
        inspected.add(binary)
        dependencies = run(["llvm-otool", "-arch", "all", "-L", str(binary)])
        for dependency in re.findall(r"^\s+(.*?) \(compatibility version ", dependencies, re.MULTILINE):
            if dependency.startswith(("/System/Library/", "/usr/lib/")):
                continue
            if dependency.startswith("@rpath/"):
                relative = Path(dependency.removeprefix("@rpath/"))
                destination = frameworks / relative
                if (not destination.is_file() and relative.parts
                        and relative.parts[0].startswith("Qt")
                        and relative.parts[0].endswith(".framework")
                        and ".." not in relative.parts):
                    framework = relative.parts[0]
                    shutil.copytree(qt / "lib" / framework, frameworks / framework,
                                    symlinks=True, ignore=shutil.ignore_patterns("Headers", "*.prl"))
            elif dependency.startswith("@loader_path/"):
                destination = binary.parent / dependency.removeprefix("@loader_path/")
            elif dependency.startswith("@executable_path/"):
                destination = entry.parent / dependency.removeprefix("@executable_path/")
            else:
                raise SetupError(f"Unbundled dependency {dependency} in {binary}")
            if not destination.is_file() or not destination.resolve().is_relative_to(bundle.resolve()):
                raise SetupError(f"Unresolved dependency {dependency} in {binary}")
            pending.append(destination)

    for binary in sorted(inspected):
        # Official universal Qt libraries use the same run paths in both slices.
        commands = run(["llvm-objdump", "--macho", "--rpaths", "--arch=all", str(binary)])
        paths = {line.strip() for line in commands.splitlines()
                 if line.strip() and not line.endswith(":")}
        edits: list[str] = []
        for path in sorted(paths):
            if path.startswith("@loader_path/"):
                destination = binary.parent / path.removeprefix("@loader_path/")
            elif path.startswith("@executable_path/"):
                destination = entry.parent / path.removeprefix("@executable_path/")
            else:
                destination = bundle.parent
            if not destination.is_dir() or not destination.resolve().is_relative_to(bundle.resolve()):
                edits.extend(["-delete_rpath", path])
        if binary == entry.resolve() and FrameworkRpath not in paths:
            edits.extend(["-add_rpath", FrameworkRpath])
        if edits:
            run(["llvm-install-name-tool", *edits, str(binary)])


def create_dmg(source: Path, output: Path, volume_name: str,
               run: Callable[[list[str]], str]) -> None:
    """Create a compressed HFS+ disk image without privileges or a mount.

    Preserve executable permissions and symbolic links, including the Finder
    Applications link. The caller owns the requested output path.
    """
    contents_size = sum(item.lstat().st_size for item in source.rglob("*"))
    overhead = max(64 << 20, contents_size // 4)
    with TemporaryDirectory(prefix=".dmg-", dir=output.parent) as temporary:
        image = Path(temporary) / "volume.hfs"
        disk_image = Path(temporary) / "output.dmg"
        with image.open("wb") as stream:
            stream.truncate(((contents_size + overhead + 4095) // 4096) * 4096)
        run(["mkfs.hfsplus", "-v", volume_name, str(image)])
        run(["hfsplus", "-s", "clone_link", "-m", "no", str(image), "addall", str(source)])
        run(["dmg", "-c", "zlib", "build", str(image), str(disk_image)])
        disk_image.rename(output)


def extract_dmg(source: Path, destination: Path, image: Path,
                run: Callable[[list[str]], str]) -> None:
    """Extract the HFS+ payload for validation without executing bundle code."""
    try:
        run(["dmg", "extract", str(source), str(image)])
        run(["hfsplus", str(image), "extractall", "/", str(destination)])
    finally:
        image.unlink(missing_ok=True)
    applications = destination / "Applications"
    if not applications.is_symlink() or os.readlink(applications) != "/Applications":
        raise SetupError("DMG is missing its Applications link")
