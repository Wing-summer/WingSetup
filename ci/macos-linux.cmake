# Copyright (c) 2026, wingsummer
# SPDX-License-Identifier: BSD-3-Clause

set(CMAKE_SYSTEM_NAME Darwin)
set(CMAKE_OSX_DEPLOYMENT_TARGET 14.4 CACHE STRING "Minimum macOS version")
find_program(CMAKE_CXX_COMPILER NAMES clang++ REQUIRED)
find_program(CMAKE_INSTALL_NAME_TOOL NAMES llvm-install-name-tool REQUIRED)
set(CMAKE_CXX_COMPILER_TARGET "${CMAKE_OSX_ARCHITECTURES}-apple-darwin")
foreach(kind IN ITEMS EXE SHARED MODULE)
    set(CMAKE_${kind}_LINKER_FLAGS_INIT "-fuse-ld=lld -Wl,-headerpad_max_install_names")
endforeach()
