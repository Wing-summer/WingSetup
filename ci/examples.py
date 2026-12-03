# Copyright (c) 2026, wingsummer
# SPDX-License-Identifier: BSD-3-Clause
# See LICENSE in the project root for license information.

"""Plan example CI coverage and verify real packages without installing them."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import platform
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from wingsetup.config import load_config
from wingsetup.core import run_target
from wingsetup.model import AppImageOptions, Artifact, Config, SetupError, Target
from wingsetup.registry import BACKENDS
from wingsetup.install_model import Installation
from wingsetup.platforms import normalize_arch
from wingsetup.backends.inno import InnoOptions
from wingsetup.backends.macos import MacOSOptions
from wingsetup.backends.macos_cross import extract_dmg
from wingsetup.backends.makeself import MakeselfOptions
import yaml
from wingsetup.validation import fields, mapping, sequence, string

#: Repository root containing the examples and coverage manifest.
ROOT = Path(__file__).resolve().parents[1]
#: Committed cases serve as the common source for CI matrices and coverage checks.
MANIFEST = ROOT / "ci/examples.json"


@dataclass(frozen=True)
class ExampleCase:
    """One native packaging case and its expected execution environment."""

    #: Unique CI case identifier used in matrix and artifact names.
    id: str
    #: Repository-relative example configuration path.
    config: str
    #: Target selected from that configuration.
    target: str
    #: Provisioning group distinguishing Linux, sandbox, native, Arch, ARM, and QEMU jobs.
    group: str
    #: GitHub runner label matching the target platform and architecture.
    runner: str
    #: Whether the host build requires an installed Qt SDK.
    qt: bool

    def matrix(self) -> dict[str, object]:
        """Return the runner and Qt fields consumed by the example workflow.

        Returns:
            JSON-compatible GitHub matrix entry for this case.
        """
        return {"id": self.id, "runner": self.runner, "qt": self.qt,
                "qt_host": "windows" if self.runner.startswith("windows") else "mac" if self.runner.startswith("macos") else "linux",
                "qt_arch": "win64_msvc2022_64" if self.runner.startswith("windows") else "clang_64" if self.runner.startswith("macos") else "linux_gcc_64"}


def load_cases() -> tuple[ExampleCase, ...]:
    """Validate coverage of every example target and built-in backend.

    Returns:
        Validated cases in manifest order.

    Raises:
        SetupError: Cases are malformed, duplicated, or leave a target uncovered.
    """
    raw: object = json.loads(MANIFEST.read_text(encoding="utf-8"))
    cases: list[ExampleCase] = []
    configured: set[tuple[str, str]] = set()
    environments: set[tuple[str, str, str]] = set()
    backends: set[str] = set()
    for value in sequence(raw, "examples"):
        item = mapping(value, "case")
        fields(item, "id config target group runner qt", "case")
        qt = item.get("qt")
        if not isinstance(qt, bool):
            raise SetupError("case.qt must be boolean")
        case = ExampleCase(string(item.get("id"), "id"), string(item.get("config"), "config"),
                           string(item.get("target"), "target"), string(
                               item.get("group"), "group"),
                           string(item.get("runner"), "runner"), qt)
        if case.group not in {"linux", "flatpak", "native", "recipes", "arm", "riscv", "macos-cross"}:
            raise SetupError(f"Unknown example group: {case.group}")
        if not (ROOT / case.config).resolve().is_relative_to(ROOT / "examples"):
            raise SetupError("CI configurations must live in examples")
        config = load_config(ROOT / case.config)
        target = next(
            (target for target in config.targets if target.name == case.target), None)
        if target is None:
            raise SetupError(f"Unknown example target: {case.id}")
        if any(previous.id == case.id for previous in cases) or (case.config, case.target, case.runner) in environments:
            raise SetupError(f"Duplicate example case: {case.id}")
        cases.append(case)
        configured.add((case.config, case.target))
        environments.add((case.config, case.target, case.runner))
        backends.add(target.backend)
    expected = {(path.relative_to(ROOT).as_posix(), target.name)
                for path in (ROOT / "examples").rglob("*.yml")
                if not set(path.relative_to(ROOT).parts) & {".wingsetup", "dist", "build"}
                and path.name in {"package.yml", "extended.yml"}
                for target in load_config(path).targets}
    if configured != expected or set(BACKENDS) - backends:
        raise SetupError(
            f"Incomplete example coverage: targets={expected - configured}, backends={set(BACKENDS) - backends}")
    for case in cases:
        if case.group in {"linux", "flatpak", "arm"}:
            runners = {entry.runner for entry in cases
                       if (entry.config, entry.target) == (case.config, case.target)}
            expected_runners = {"ubuntu-22.04-arm", "ubuntu-26.04-arm"} if case.group == "arm" else {"ubuntu-22.04", "ubuntu-26.04"}
            if runners != expected_runners:
                raise SetupError(f"Incomplete example coverage: LTS endpoints for {case.id}: {runners}")
    return tuple(cases)


def expected_formats(case: ExampleCase) -> tuple[str, ...]:
    """Describe the concrete artifacts required from one example target.

    Args:
        case: Declared example configuration and target.

    Returns:
        Required output formats, distinguishing native archive variants.
    """
    config = load_config(ROOT / case.config)
    target = next(
        target for target in config.targets if target.name == case.target)
    if isinstance(target.options, AppImageOptions):
        return ("appimage", "appimage.zsync") if target.options.update_information else ("appimage",)
    if isinstance(target.options, InnoOptions):
        return target.options.formats
    if isinstance(target.options, MacOSOptions):
        return tuple("app.zip" if name == "app" else name for name in target.options.formats)
    return ({"appimage": ("appimage",), "flatpak": ("flatpak",), "deb": ("deb",), "rpm": ("rpm",), "arch": ("pkg.tar.zst",),
             "makeself": ("makeself",), "aur": ("aur",), "script": ("script",)}
            .get(target.backend, ("tar.gz",)))


def output_labels(case: ExampleCase) -> str:
    """Render user-facing output filenames for coverage and execution tables.

    Args:
        case: Example target whose concrete archive extensions should be shown.

    Returns:
        Comma-separated output labels including Makeself's run or sh suffix.
    """
    config = load_config(ROOT / case.config)
    target = next(
        target for target in config.targets if target.name == case.target)
    if isinstance(target.options, MakeselfOptions):
        return "." + target.options.suffix
    labels = {"appimage": ".AppImage", "flatpak": ".flatpak", "deb": ".deb",
              "rpm": ".rpm", "pkg.tar.zst": ".pkg.tar.zst", "zip": ".zip", "app.zip": ".app.zip", "dmg": ".dmg",
              "inno": "Inno .exe", "aur": "PKGBUILD + .SRCINFO",
              "script": "Python/shell recipe", "tar.gz": ".tar.gz"}
    return ", ".join(labels.get(name, name) for name in expected_formats(case))


def grouped_matrices(cases: tuple[ExampleCase, ...]) -> dict[str, dict[str, list[dict[str, object]]]]:
    """Group cases sharing a runner and a provisioning environment."""
    matrices: dict[str, dict[str, list[dict[str, object]]]] = {}
    for group in ("linux", "native", "recipes", "riscv"):
        runners: dict[str, list[ExampleCase]] = {}
        for case in cases:
            job = "linux" if case.group in {"linux", "flatpak", "arm", "macos-cross"} else case.group
            if job == group:
                runners.setdefault(case.runner, []).append(case)
        matrices[group] = {"include": [
            {"runner": runner, "cases": " ".join(case.id for case in entries if case.group != "macos-cross"),
             "macos_cases": " ".join(case.id for case in entries if case.group == "macos-cross"),
             "qt": any(case.qt for case in entries),
             "arm": any(case.group == "arm" for case in entries),
             "flatpak": any(case.group == "flatpak" for case in entries),
             "qt_host": entries[0].matrix()["qt_host"], "qt_arch": entries[0].matrix()["qt_arch"]}
            for runner, entries in runners.items()]}
    return matrices


def validate_workflow(cases: tuple[ExampleCase, ...]) -> None:
    """Require each runner group to consume the matrix generated from the manifest."""
    document: object = yaml.load(
        (ROOT / ".github/workflows/examples.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    jobs = mapping(mapping(document, "workflow").get("jobs"), "jobs")
    plan = mapping(mapping(jobs.get("plan"), "plan").get("outputs"), "outputs")
    for group, matrix in grouped_matrices(cases).items():
        job = mapping(jobs.get(group), group)
        strategy = mapping(job.get("strategy"), "strategy")
        expression = "${{ fromJSON(needs.plan.outputs." + group + ") }}"
        if not matrix["include"] or strategy.get("matrix") != expression:
            raise SetupError(f"Workflow must consume the grouped {group} matrix")
        if plan.get(group) != "${{ steps.coverage.outputs." + group + " }}":
            raise SetupError(f"Workflow plan omits the {group} matrix")


def publish_summary(text: str) -> None:
    """Print a Markdown report and append it to the GitHub job summary.

    Args:
        text: Human-readable report with bilingual column labels.
    """
    print(text, flush=True)
    destination = os.environ.get("GITHUB_STEP_SUMMARY")
    if destination:
        with Path(destination).open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")


def coverage_summary(cases: tuple[ExampleCase, ...]) -> str:
    """Render the planned case, runner, format, and verification coverage table.

    Args:
        cases: Complete validated example baseline.

    Returns:
        Markdown distinguishing planned checks from executed results.
    """
    lines = ["## Planned coverage / 计划覆盖", "",
             "Planned cases are not passed results. / 计划用例不代表已经通过。", "",
             "| Case / 用例 | Runner | Outputs / 产物 | Launch / 启动 |",
             "| --- | --- | --- | --- |"]
    for case in cases:
        launch = "Not executed / 不执行"
        lines.append(
            f"| {case.id} | {case.runner}{' / QEMU riscv64' if case.group == 'riscv' else ''} | {output_labels(case)} | {launch} |")
    lines += ["", f"Total / 总计: **{len(cases)} cases**; all include SHA-256 checks. / 全部检查 SHA-256。",
              "Installer execution is limited to the explicit Windows fixture; Developer ID/notarization and universal2 are outside this baseline. / 安装器仅在显式 Windows 示例中执行；不覆盖 Developer ID/公证和 universal2。"]
    return "\n".join(lines)


def execution_kind(case: ExampleCase) -> str:
    """Return the required host execution type for a declared example."""
    return {"riscv": "qemu", "recipes": "container", "macos-cross": "macos-cross"}.get(
        case.group, "native")


def write_receipt(case: ExampleCase, result: dict[str, object]) -> None:
    """Write a small per-case execution receipt for final CI aggregation.

    Args:
        case: Case whose actual outcome is being recorded.
        result: Outcome and artifact verification evidence from this invocation.
    """
    directory = ROOT / ".ci-results"
    directory.mkdir(exist_ok=True)
    value = {**result, "case": case.id, "config": case.config, "target": case.target,
             "runner": case.runner,
             "host": platform.system(), "arch": platform.machine(),
             "execution": execution_kind(case),
             "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
             "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "local"),
             "commit": os.environ.get("GITHUB_SHA", "local")}
    (directory / f"{case.id}.json").write_text(json.dumps(value,
                                                          indent=2) + "\n", encoding="utf-8")


def report_results(cases: tuple[ExampleCase, ...], directory: Path) -> bool:
    """Require current-run success receipts for every declared case and format.

    Args:
        cases: Required example baseline.
        directory: Directory of receipts downloaded from this workflow run.

    Returns:
        True only when every case and upstream job succeeded with complete evidence.
    """
    rows = ["## Execution results / 实际执行结果", "",
            "| Case / 用例 | Runner | Status / 状态 | Outputs / 产物 | Checksum / 校验 | Launch / 启动 |",
            "| --- | --- | --- | --- | --- | --- |"]
    passed = 0
    for case in cases:
        path = directory / f"{case.id}.json"
        formats = expected_formats(case)
        status, checksum, launch = "MISSING / 无执行记录", "—", "—"
        if path.is_file():
            try:
                result = mapping(json.loads(
                    path.read_text(encoding="utf-8")), "receipt")
                current = all(result.get(field) == os.environ.get(variable, "local") for field, variable in
                              (("run_id", "GITHUB_RUN_ID"), ("run_attempt", "GITHUB_RUN_ATTEMPT"), ("commit", "GITHUB_SHA")))
                evidence = [mapping(item, "artifact") for item in sequence(
                    result.get("artifacts", []), "artifacts")]
                actual = {string(item.get("format"), "format")
                          for item in evidence}
                integrity = bool(evidence) and all(
                    item.get("checksum") is True for item in evidence)
                config = load_config(ROOT / case.config)
                target = next(target for target in config.targets if target.name == case.target)
                architecture = normalize_arch(str(result.get("arch", "")))
                execution = execution_kind(case)
                if case.group == "macos-cross":
                    architecture_matches = (architecture == "x86_64" and result.get("host") == "Linux"
                                            and result.get("target_arch") == target.arch)
                else:
                    architecture_matches = target.arch in {"any", architecture}
                platform_matches = architecture_matches and result.get("execution") == execution
                complete = current and platform_matches and result.get("runner") == case.runner and result.get("case") == case.id and result.get(
                    "status") == "passed" and len(evidence) == len(formats) and actual == set(formats) and integrity
                if complete:
                    passed += 1
                    status = "PASS / 通过"
                    checksum = "PASS"
                    launch = "Not executed / 不执行"
                else:
                    status = "FAIL / 失败" if result.get(
                        "status") == "failed" else "INVALID / 证据不完整"
            except (OSError, ValueError, SetupError):
                status = "INVALID / 无效执行记录"
        rows.append(
            f"| {case.id} | {case.runner}{' / QEMU riscv64' if case.group == 'riscv' else ''} | {status} | {output_labels(case)} | {checksum} | {launch} |")
    raw_jobs: object = json.loads(os.environ.get("EXAMPLE_JOB_RESULTS", "{}"))
    jobs = mapping(raw_jobs, "job results")
    successful_jobs = all(mapping(value, "job").get(
        "result") == "success" for value in jobs.values())
    rows += ["", f"**Passed / 已通过: {passed}/{len(cases)}**", "",
             "Missing, cancelled, or skipped cases cannot count as passed. / 缺失、取消或跳过均不计为通过。"]
    if not successful_jobs:
        rows.append(
            "At least one prerequisite job failed or did not run. / 至少一个前置 job 失败或未执行。")
    publish_summary("\n".join(rows))
    return passed == len(cases) and successful_jobs


def command(arguments: list[str], *, marker: str | None = None, platform: str = "offscreen",
            environment: dict[str, str] | None = None) -> str:
    """Execute a verification command with host Qt deployment overrides cleared.

    Args:
        arguments: Executable and explicit arguments; installers are never invoked.
        marker: Optional success text that must be present in captured output.
        platform: Qt platform selected for the launch, without host-plugin fallback.
        environment: Additional isolated compositor environment overrides.

    Returns:
        Combined process output from a successful verification.

    Raises:
        SetupError: The process fails or omits its expected success marker.
    """
    env = dict(os.environ)
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        env.pop(name, None)
    qt_root = env.get("QT_ROOT_DIR")
    if qt_root:
        env["PATH"] = os.pathsep.join(part for part in env.get("PATH", "").split(os.pathsep)
                                      if not Path(part).resolve().is_relative_to(Path(qt_root).resolve()))
    env["QT_QPA_PLATFORM"] = platform
    env.update(environment or {})
    if marker and marker.startswith("WIDGETS_DEPLOY_OK"):
        env["QT_DEBUG_PLUGINS"] = "1"
    try:
        result = subprocess.run(arguments, env=env, text=True, encoding="utf-8", errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        diagnostic = output.decode(
            "utf-8", errors="replace") if isinstance(output, bytes) else output
        print(diagnostic, end="", flush=True)
        raise SetupError(
            f"Example verification timed out after {exc.timeout}s: {arguments}\n{diagnostic}") from exc
    print(result.stdout, end="", flush=True)
    if result.returncode or (marker and marker not in result.stdout):
        raise SetupError(
            f"Example verification failed: {arguments}: {result.returncode}")
    return result.stdout


def verify_wayland(arguments: list[str], root: Path, marker: str) -> None:
    """Launch the packaged application against a private headless Weston compositor.

    Args:
        arguments: Packaged executable and smoke-test arguments.
        root: Temporary verification directory holding the private runtime socket.
        marker: Application success marker required from the Wayland launch.

    Raises:
        SetupError: The compositor cannot start or the actual Wayland launch fails.
    """
    runtime = root / "wayland-runtime"
    runtime.mkdir(mode=0o700)
    log = root / "weston.log"
    environment = {"XDG_RUNTIME_DIR": str(runtime), "WAYLAND_DISPLAY": "wingsetup-wayland"}
    with log.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(["weston", "--backend=headless-backend.so", "--use-pixman", "--no-config",
                                    "--socket=wingsetup-wayland", "--idle-time=0"],
                                   env={**os.environ, **environment}, stdout=stream, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            while not (runtime / "wingsetup-wayland").exists():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise SetupError("Headless Weston failed to create its Wayland socket")
                time.sleep(0.1)
            command(arguments, marker=marker, platform="wayland", environment=environment)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            stream.flush()
            print(log.read_text(encoding="utf-8"), flush=True)


def requires_wayland(case: ExampleCase) -> bool:
    """Determine whether the declared example requires a real Wayland launch.

    Args:
        case: Case whose AppImage Qt options determine the acceptance requirement.

    Returns:
        True when qt_platforms explicitly includes Wayland.
    """
    config = load_config(ROOT / case.config)
    target = next(target for target in config.targets if target.name == case.target)
    return isinstance(target.options, AppImageOptions) and "wayland" in target.options.qt_platforms


def verify_archive(artifact: Artifact, root: Path, marker: str, executable: str, *, wayland: bool = False,
                   installation: Installation | None = None, app_id: str = "") -> None:
    """Inspect and launch an archived example without invoking installation logic.

    Args:
        artifact: Completed package or recipe archive.
        root: Empty directory used for extraction or read-only DMG mounting.
        marker: Expected application launch success message.
        executable: Entry filename expected in portable native packages.
        wayland: Require an additional real Wayland launch for the AppImage.
        installation: Expected integration metadata, if configured.
        app_id: Export namespace used for expected desktop and MIME files.
    """
    if artifact.format == "appimage":
        command([str(artifact.path), "--appimage-extract-and-run",
                "--smoke"], marker=marker)
        if installation is not None:
            from desktop_metadata import linux
            subprocess.run([str(artifact.path), "--appimage-extract"], cwd=root, check=True, stdout=subprocess.DEVNULL)
            linux(root / "squashfs-root/usr", installation, app_id)
    elif artifact.format == "deb":
        command(["dpkg-deb", "--extract", str(artifact.path), str(root)])
        command(
            [str(next((root / "usr/lib").glob(f"*/bin/{executable}")))], marker=marker)
        command(["dpkg-deb", "--info", str(artifact.path)])
        if installation is not None:
            from desktop_metadata import linux
            linux(root / "usr", installation, app_id)
    elif artifact.format in {"rpm", "pkg.tar.zst"}:
        root.mkdir(parents=True, exist_ok=True)
        command(["bsdtar", "-xf", str(artifact.path), "-C", str(root)])
        if artifact.format == "rpm":
            database = root / ".rpmdb"
            command(["rpmdb", "--dbpath", str(database), "--initdb"])
            metadata = command(["rpm", "--dbpath", str(database), "-qp", "--queryformat", "%{ARCH}", str(artifact.path)]).strip()
            if normalize_arch(metadata) != artifact.arch:
                raise SetupError("RPM metadata architecture differs from the target")
        else:
            info = (root / ".PKGINFO").read_text(encoding="utf-8")
            if f"arch = {artifact.arch}" not in info:
                raise SetupError("Arch metadata architecture differs from the target")
            command(["pacman", "-Qip", str(artifact.path)])
        command([str(root / "usr/bin" / executable), "--smoke"], marker=marker)
        if installation is not None:
            from desktop_metadata import linux
            linux(root / "usr", installation, app_id)
    elif artifact.format == "makeself":
        command([str(artifact.path), "--check"])
        command([str(artifact.path), "--noexec",
                "--target", str(root / "payload")])
        command([str(root / "payload/hello")], marker=marker)
    elif artifact.format in {"zip", "app.zip"}:
        if os.name == "nt":
            with zipfile.ZipFile(artifact.path) as archive:
                archive.extractall(root)
            # The runtime environment deliberately excludes the host Qt SDK.
            if not (root / "platforms/qoffscreen.dll").is_file():
                raise SetupError(
                    "Windows smoke payload is missing platforms/qoffscreen.dll")
            command([str(root / executable), "--smoke"], marker=marker)
        else:
            command(["ditto", "-x", "-k", str(artifact.path), str(root)])
            verify_macos_bundle(root, executable, marker, installation, app_id)
    elif artifact.format == "dmg":
        mount = root / "mounted"
        command(["hdiutil", "attach", "-readonly", "-nobrowse",
                "-mountpoint", str(mount), str(artifact.path)])
        try:
            verify_macos_bundle(mount, executable, marker, installation, app_id)
        finally:
            command(["hdiutil", "detach", str(mount)])
    elif artifact.format in {"aur", "script", "tar.gz"}:
        with tarfile.open(artifact.path) as archive:
            archive.extractall(root, filter="data")
        if artifact.format == "aur":
            if not (root / ".SRCINFO").is_file() or not (root / "PKGBUILD").is_file():
                raise SetupError("AUR output lacks PKGBUILD or .SRCINFO")
            command(["bash", "-n", str(root / "PKGBUILD")])
        elif artifact.format == "script":
            if not (root / "installer.py").is_file():
                raise SetupError("Script recipe entry was not exported")
        else:
            command([str(root / executable)], marker=marker)


def verify_macos_bundle(directory: Path, executable: str, marker: str,
                        installation: Installation | None, app_id: str) -> None:
    """Verify the signature, launch, and optional metadata of a macOS bundle.

    Args:
        directory: Archive extraction root or read-only DMG mount point.
        executable: Entry filename inside Contents/MacOS.
        marker: Expected success text from the packaged application.
        installation: Expected integration metadata, if configured.
        app_id: Expected bundle identifier for integration checks.

    Raises:
        SetupError: Signature, Cocoa launch, or requested integration checks fail.
    """
    bundle = next(directory.glob("*.app"))
    command(["codesign", "--verify", "--deep", "--strict", str(bundle)])
    command([str(bundle / "Contents/MacOS" / executable), "--smoke"],
            marker=marker, platform="cocoa")
    if installation is not None:
        from desktop_metadata import macos
        macos(bundle, installation, app_id)


def verify_cross_macos(artifact: Artifact, architecture: str,
                       installation: Installation | None, app_id: str) -> None:
    """Verify an extracted Linux-built macOS package without starting its application."""
    from desktop_metadata import macos

    def inspect(args: list[str]) -> str:
        """Use the host inspection tools without altering the SDK environment."""
        return subprocess.check_output(args, text=True)

    with tempfile.TemporaryDirectory(prefix="wingsetup-macos-") as temporary:
        work = Path(temporary)
        root = work / "payload"
        root.mkdir()
        if artifact.format == "dmg":
            extract_dmg(artifact.path, root, work / "image.hfs", inspect)
        else:
            inspect(["bsdtar", "-xf", str(artifact.path), "-C", str(root)])
        bundles = list(root.glob("*.app"))
        if len(bundles) != 1:
            raise SetupError("Expected one macOS example bundle")
        bundle = bundles[0]
        contents = bundle / "Contents"
        entry = contents / "MacOS/widgets-demo"
        architectures = inspect(["llvm-lipo", "-archs", str(entry)]).split()
        if {normalize_arch(value) for value in architectures} != {architecture}:
            raise SetupError("Unexpected architectures in the packaged example")
        for name in ("_CodeSignature/CodeResources", "PlugIns/demo_plugin.wingplg",
                     "PlugIns/platforms/libqcocoa.dylib", "PlugIns/platforms/libqoffscreen.dylib",
                     "Frameworks/libprivate_data.dylib", "Resources/lang/demo_zh_CN.qm"):
            if not (contents / name).is_file():
                raise SetupError(f"Missing {name} in macOS example")
        if installation is not None:
            macos(bundle, installation, app_id)


def run_case(case: ExampleCase, *, verify_installation: bool = False,
             verify_launch: bool = False) -> None:
    """Package a declared example, verify outputs, and record validation evidence.

    Args:
        case: Coverage-manifest entry matching the current native runner.
        verify_installation: Explicitly enable ephemeral Windows installer acceptance.
        verify_launch: Run optional launch checks after packaging.

    Raises:
        SetupError: Output integrity, expected formats, metadata, or launch checks fail.
    """
    config: Config = load_config(ROOT / case.config)
    target: Target = next(
        target for target in config.targets if target.name == case.target)
    linux_macos = case.group == "macos-cross"
    if linux_macos and platform.system() != "Linux":
        raise SetupError(f"Example {case.id} requires a Linux cross-build host")
    if not linux_macos and target.platform != "any" and target.platform != platform.system():
        raise SetupError(f"Example {case.id} requires native {target.platform}")
    host_arch = normalize_arch(platform.machine())
    mac_cross_build = target.platform == "Darwin" and host_arch in {"aarch64", "x86_64"}
    if not mac_cross_build and target.arch not in {"any", "universal2", host_arch}:
        raise SetupError(f"Example {case.id} requires native {target.arch}")
    if linux_macos:
        if verify_launch or verify_installation or not isinstance(target.options, MacOSOptions):
            raise SetupError("Linux can validate the macOS package contents")
        qt = Path(os.environ["WINGSETUP_MACOS_QT"]).resolve(strict=True)
        target = replace(target, options=replace(
            target.options, qt_sdk=qt, qt_plugins=("platforms/libqcocoa.dylib",)))
    if isinstance(target.options, AppImageOptions):
        target = replace(target, options=replace(
            target.options, runtime_file=ROOT / ".tools/ci/runtime-x86_64"))
    outputs = run_target(config, target)
    expected = set(expected_formats(case))
    if len(outputs) != len(expected) or {output.format for output in outputs} != expected:
        raise SetupError(f"Expected one package for each format: {sorted(expected)}")
    marker = "WIDGETS_DEPLOY_OK: translation, resources, .wingplg, private library" if case.qt or case.id.startswith(
        "qt-") else "Hello from WingSetup"
    entry = "widgets-demo.exe" if target.platform == "Windows" else "widgets-demo" if case.id.startswith(
        "qt-") else "hello"
    checks: list[dict[str, object]] = []
    for output in outputs:
        with output.path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        sidecar = output.path.with_name(
            output.path.name + ".sha256").read_text(encoding="utf-8").strip()
        if not output.path.stat().st_size or digest != output.sha256 or sidecar != f"{digest}  {output.path.name}":
            raise SetupError("Artifact SHA-256 or checksum sidecar differs")
        if linux_macos:
            verify_cross_macos(output, target.arch, target.installation or config.installation,
                               config.application.id)
        elif verify_launch or verify_installation:
            with tempfile.TemporaryDirectory(prefix="wingsetup-verify-") as directory:
                verify_archive(output, Path(directory), marker, entry, wayland=requires_wayland(case),
                               installation=target.installation or config.installation, app_id=config.application.id)
        checks.append({"path": str(output.path), "format": output.format, "sha256": digest,
                       "checksum": True, "wayland": verify_launch and requires_wayland(case),
                       "launch": (verify_launch or verify_installation) and output.format not in
                       {"inno", "aur", "script", "flatpak", "appimage.zsync"}})
    if verify_launch and target.backend == "flatpak":
        work = max(config.workspace.glob(
            f"{target.name}-*"), key=lambda path: path.stat().st_mtime_ns)
        metadata = (work / "root/metadata").read_text(encoding="utf-8")
        if config.application.id not in metadata:
            raise SetupError(
                "Flatpak metadata has the wrong application identity")
        command(["flatpak", "build", "--env=QT_QPA_PLATFORM=offscreen",
                str(work / "root"), f"/app/bin/{entry}", "--smoke"], marker=marker)
        checks[0]["launch"] = True
        if target.installation or config.installation:
            from desktop_metadata import linux
            expected_installation = target.installation or config.installation
            assert expected_installation is not None
            linux(work / "root/files", expected_installation, config.application.id)
    installation_evidence: dict[str, bool] = {}
    if verify_installation:
        if case.id != "qt-windows":
            raise SetupError("Installer acceptance is only defined for qt-windows")
        from windows_installation import verify
        installer = next(output.path for output in outputs if output.format == "inno")
        installation_evidence = verify(config, target, installer,
                                       lambda args: command(args, marker=marker))
    destination = config.output / target.name / "validation.json"
    result: dict[str, object] = {"case": case.id,
                                 "status": "passed", "target_arch": target.arch,
                                 "artifacts": checks, "installation": installation_evidence}
    destination.write_text(json.dumps(
        result, indent=2) + "\n", encoding="utf-8")
    write_receipt(case, result)


def main() -> None:
    """Emit GitHub matrices or package and verify selected example cases."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-installation", action="store_true", help="Explicit Windows example install/upgrade/uninstall checks")
    parser.add_argument("--verify-launch", action="store_true", help="Run optional local launch acceptance")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--matrix", action="store_true")
    selection.add_argument("--coverage", action="store_true")
    selection.add_argument("--report", type=Path)
    selection.add_argument("--case", action="append", help="Example ID; repeat to package several cases")
    selection.add_argument(
        "--group", choices=("linux", "flatpak", "native", "recipes", "arm", "riscv"))
    arguments = parser.parse_args()
    cases = load_cases()
    if arguments.verify_installation and arguments.case != ["qt-windows"]:
        parser.error("--verify-installation requires --case qt-windows")
    if arguments.report is not None:
        if not report_results(cases, arguments.report):
            raise SystemExit(1)
        return
    if arguments.coverage:
        validate_workflow(cases)
        publish_summary(coverage_summary(cases))
        return
    if arguments.matrix:
        destination = os.environ.get("GITHUB_OUTPUT")
        for group, matrix in grouped_matrices(cases).items():
            value = json.dumps(matrix)
            print(f"{group}={value}")
            if destination:
                with Path(destination).open("a", encoding="utf-8") as stream:
                    stream.write(f"{group}={value}\n")
        return
    requested = cast(list[str] | None, arguments.case) or []
    selected = [case for case in cases if case.id in requested or case.group == arguments.group]
    if not selected or set(requested) - {case.id for case in selected}:
        raise SetupError("Unknown or missing example case")
    failed = False
    for case in selected:
        try:
            run_case(case, verify_installation=arguments.verify_installation,
                     verify_launch=arguments.verify_launch)
        except Exception as exc:
            write_receipt(case, {"status": "failed", "error": str(exc), "artifacts": []})
            print(f"{case.id}: {exc}", file=sys.stderr, flush=True)
            failed = True
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
