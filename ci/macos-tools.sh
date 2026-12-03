#!/usr/bin/env bash
# Copyright (c) 2026, wingsummer
# SPDX-License-Identifier: BSD-3-Clause
set -euo pipefail

root="$(realpath -m "$1")"
purpose="$2"
if [[ "$purpose" != compile && "$purpose" != package ]]; then
    printf 'Expected compile or package, got %s\n' "$purpose" >&2
    exit 2
fi
if [[ -n "${MACOS_SDK_URL:-}" && -z "${MACOS_SDK_SHA256:-}" ]] ||
   [[ -z "${MACOS_SDK_URL:-}" && -n "${MACOS_SDK_SHA256:-}" ]]; then
    printf 'Set MACOS_SDK_URL and MACOS_SDK_SHA256 together.\n' >&2
    exit 2
fi
mkdir -p "$root/bin"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
cd "$scratch"

sudo apt-get -o Acquire::Retries=5 update
sudo apt-get -o Acquire::Retries=5 install -y clang-20 llvm-20 lld-20 ninja-build p7zip-full
fetch() {
    curl --fail --silent --show-error --location --retry 3 --proto '=https' "$1" -o "$2"
}

if [[ ! -f "$root/MacOSX26.1.sdk/SDKSettings.json" ]]; then
    sdk_url="${MACOS_SDK_URL:-https://github.com/joseluisq/macosx-sdks/releases/download/26.1/MacOSX26.1.sdk.tar.xz}"
    sdk_hash="${MACOS_SDK_SHA256:-beee7212d265a6d2867d0236cc069314b38d5fb3486a6515734e76fa210c784c}"
    [[ "$sdk_hash" =~ ^[[:xdigit:]]{64}$ ]]
    fetch "$sdk_url" sdk.tar.xz
    printf '%s  sdk.tar.xz\n' "$sdk_hash" | sha256sum -c
    tar --no-same-owner --no-same-permissions -xf sdk.tar.xz -C "$root"
fi
test -f "$root/MacOSX26.1.sdk/SDKSettings.json"

if [[ "$purpose" = package ]]; then
    sudo apt-get -o Acquire::Retries=5 install -y libarchive-tools librsvg2-bin makeself \
        libssl-dev zlib1g-dev libbz2-dev liblzma-dev hfsprogs
    dmg_revision=7fa480f6da5c8a987fe0940f1654e62db6f0b165
    fetch "https://codeload.github.com/mozilla/libdmg-hfsplus/tar.gz/$dmg_revision" dmg.tar.gz
    mkdir dmg
    tar -xf dmg.tar.gz --strip-components=1 -C dmg
    cmake -S dmg -B dmg-build -G Ninja -DCMAKE_POLICY_VERSION_MINIMUM=3.5
    cmake --build dmg-build --target dmg-bin hfsplus --parallel 2
    install dmg-build/dmg/dmg dmg-build/hfs/hfsplus "$root/bin"

    version=0.29.0
    package="apple-codesign-$version-x86_64-unknown-linux-musl"
    release="https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F$version"
    fetch "$release/$package.tar.gz" "$package.tar.gz"
    fetch "$release/$package.tar.gz.sha256" checksum
    printf '%s  %s.tar.gz\n' "$(cat checksum)" "$package" | sha256sum -c
    tar -xf "$package.tar.gz" --strip-components=1 -C "$root/bin" "$package/rcodesign"
fi

printf '%s\n' "$root/bin" /usr/lib/llvm-20/bin >> "$GITHUB_PATH"
printf 'MACOS_SDK_ROOT=%s/MacOSX26.1.sdk\n' "$root" >> "$GITHUB_ENV"
