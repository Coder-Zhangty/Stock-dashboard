#!/bin/sh
set -eu
: "${ANDROID_NDK_HOME:?Point ANDROID_NDK_HOME to an installed Android NDK}"
case "$(uname -s)" in
  Darwin) host=darwin-x86_64 ;;
  Linux) host=linux-x86_64 ;;
  MINGW*|MSYS*) host=windows-x86_64 ;;
  *) echo "Unsupported Android NDK host" >&2; exit 1 ;;
esac
crate="$(cd "$(dirname "$0")/../.." && pwd)"
out="${1:-$crate/target/android/jniLibs}"
for target in aarch64-linux-android x86_64-linux-android; do
  case "$target" in
    aarch64-*) abi=arm64-v8a; variable=CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER ;;
    *) abi=x86_64; variable=CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER ;;
  esac
  directory="$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/$host/bin"
  cc="$directory/${target}24-clang"
  [ "$host" != windows-x86_64 ] || cc="$cc.cmd"
  rustup target add "$target"
  env "$variable=$cc" cargo rustc --manifest-path "$crate/Cargo.toml" --target "$target" --lib --release --locked --crate-type staticlib
  mkdir -p "$out/$abi"
  "$cc" -shared -fPIC -O2 -Wl,--exclude-libs,ALL -I "$crate/include" \
    "$crate/platform/android/realtime_jni.c" "$crate/target/$target/release/librealtime_core.a" \
    -ldl -llog -o "$out/$abi/librealtime_jni.so"
done
