#!/bin/sh
set -eu
crate="$(cd "$(dirname "$0")/../.." && pwd)"
out="${1:-$crate/target/RealtimeCore.xcframework}"
for target in aarch64-apple-ios aarch64-apple-ios-sim x86_64-apple-ios; do
  rustup target add "$target"
  cargo rustc --manifest-path "$crate/Cargo.toml" --lib --release --locked --target "$target" --crate-type staticlib
done
release="$crate/target"
lipo -create "$release/aarch64-apple-ios-sim/release/librealtime_core.a" \
  "$release/x86_64-apple-ios/release/librealtime_core.a" \
  -output "$release/librealtime_core_ios_sim.a"
xcodebuild -create-xcframework \
  -library "$release/aarch64-apple-ios/release/librealtime_core.a" -headers "$crate/include" \
  -library "$release/librealtime_core_ios_sim.a" -headers "$crate/include" -output "$out"
