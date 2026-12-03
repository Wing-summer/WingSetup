# Workflows / 工作流

| 文件 / File | 职责 / Responsibility |
| --- | --- |
| `workflows/ci.yml` | 手动运行 Python strict 与单元测试 / Manual Python strict checks and unit tests |
| `workflows/examples.yml` | 按 runner 执行 Python 检查、打包和产物校验 / Runs Python checks, packaging, and artifact validation on grouped runners |
| `workflows/package.yml` | 供外部应用调用的显式参数化打包入口 / Explicitly parameterized reusable packaging for external applications |
| `actions/python-env/action.yml` | 本仓库 CI 的虚拟环境准备 / Repository CI virtual-environment preparation |
| `actions/python-quality/action.yml` | 三平台共用的 Python strict 与单元测试步骤 / Shared Python strict checks and unit tests across all three platforms |
| `../action.yml` | 外部应用可复用的单目标打包 Action / Reusable single-target packaging action for applications |

每个工作流使用有含义的 job/step 名称；系统依赖准备、构建与验证逻辑分别位于
`ci/prepare.py`、`ci/examples.py`，避免在 YAML 中嵌入长脚本。Linux 打包工具每次从上游下载。

Workflows use descriptive job and step names. System provisioning and build/verification
logic live in `ci/prepare.py` and `ci/examples.py`, keeping long scripts out of YAML.
Linux packaging tools are downloaded from upstream on every run.

## 示例覆盖 / Example coverage

`ci/examples.json` 定义 41 个用例。相同 Ubuntu 版本和架构共用 runner，包含可用的 Flatpak 用例。
Windows x64 共用一个 runner。macOS ARM64 和 x86_64 共用 Ubuntu 26.04 的 x86_64 runner。
Arch 容器与 RISC-V QEMU 各一次准备，依次处理组内目标。

`ci/examples.json` defines 41 cases. Each Ubuntu version and architecture shares
one runner, including applicable Flatpak cases. Windows x64 uses one runner,
and the x86_64 Ubuntu 26.04 runner also builds and packages ARM64 and x86_64 macOS artifacts. The
Arch container and RISC-V QEMU each prepare their environment once before
processing their targets.

最终任务只接受同一次 run、attempt、commit 的完整产物记录，包括格式和 SHA-256 校验。
自动流程不启动应用或执行安装器。Developer ID、公证和 universal2 不在示例覆盖清单内。

The final job requires complete receipts for the same run, attempt, and commit,
including every expected format and its SHA-256 check. Automated runs do not
launch applications or execute installers. The example matrix excludes Developer
ID signing, notarization, and universal2.

## 应用发布入口 / Application release entry

`.github/workflows/package.yml` 是给应用仓库调用的多 runner 接口，默认 `builds: all`、
`mode: qt`。它输出校验后的发布 artifact 和文件名/校验和，不自动发布 Release。
可先使用 `build-config: examples/basic/release.yml` 验证最小 tar.gz 构建链路。
完整调用及跨平台配置见[发布指南](../docs/release.md)。

`.github/workflows/package.yml` is the multi-runner interface for application
repositories, defaulting to `builds: all` and `mode: qt`. It returns a verified
release artifact plus filenames/checksums, without publishing a Release.
Use `build-config: examples/basic/release.yml` for a minimal real tar.gz build.
See the [release guide](../docs/release.md) for invocation and platform configuration.
