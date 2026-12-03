# Copyright (c) 2026, wingsummer
# SPDX-License-Identifier: BSD-3-Clause
# See LICENSE in the project root for license information.

"""Deploy Qt Widgets translations, resources, and private plugin dependencies."""

import os
import shutil
from pathlib import Path

from wingsetup import BuildContext, ProjectHooks, paths
from wingsetup.backends.macos import MacOSOptions
from wingsetup.model import FlatpakOptions


class WidgetsHooks(ProjectHooks):
    """Complete native CMake staging while leaving SDK installation to its manifest."""

    def pre_build(self, ctx: BuildContext) -> None:
        """Select the Mach-O architecture before the example's CMake commands.

        Args:
            ctx: Target-local configuration, build paths, and command runner.
        """
        if ctx.target.backend == "macos":
            architecture = "arm64" if ctx.target.arch == "aarch64" else "x86_64"
            options = ctx.target.options
            cross_options: list[str] = []
            if isinstance(options, MacOSOptions) and options.qt_sdk is not None:
                sdk = ctx.resolve_path(options.qt_sdk)
                toolchain = Path(__file__).resolve().parents[2] / "ci/macos-linux.cmake"
                cross_options = [
                    f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
                    f"-DCMAKE_OSX_SYSROOT={os.environ['MACOS_SDK_ROOT']}",
                    f"-DCMAKE_PREFIX_PATH={sdk}", f"-DQt6_DIR={sdk / 'lib/cmake/Qt6'}",
                    f"-DQT_HOST_PATH={os.environ['QT_ROOT_DIR']}",
                ]
            ctx.run(["cmake", "-G", "Ninja", "-S", "{source}", "-B", "{build}",
                     "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_OSX_ARCHITECTURES={architecture}",
                     *cross_options])

    def after_build(self, ctx: BuildContext) -> None:
        """Install the macOS bundle payload before backend deployment.

        Args:
            ctx: Target-local configuration, deployment paths, and command runner.
        """
        if ctx.target.backend == "macos":
            ctx.run(["cmake", "--install", "{build}", "--prefix", "{build}/stage"])
            bundle = paths.CURRENT_BUILD_DIR / "widgets-demo.app"
            shutil.copytree(paths.CURRENT_BUILD_DIR / "stage/widgets-demo.app", bundle, dirs_exist_ok=True)
            # Ship offscreen as an additional platform for headless example use.
            options = ctx.target.options
            if isinstance(options, MacOSOptions) and options.qt_sdk is not None:
                plugins = ctx.resolve_path(options.qt_sdk) / "plugins"
            else:
                plugins = Path(ctx.run(["qmake", "-query", "QT_INSTALL_PLUGINS"]).strip())
            destination = bundle / "Contents/PlugIns/platforms"
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copy2(plugins / "platforms/libqoffscreen.dylib", destination)

    def deploy(self, ctx: BuildContext) -> None:
        """Install native outputs or retain the manifest-owned SDK deployment.

        Args:
            ctx: Target-local configuration, deployment paths, and command runner.
        """
        options = ctx.target.options
        if isinstance(options, FlatpakOptions) and options.mode == "sdk":
            return  # Installed by the SDK manifest's CMake module.
        if ctx.target.backend == "macos":
            return
        ctx.run(["cmake", "--install", "{build}", "--prefix", "{prefix}"])
