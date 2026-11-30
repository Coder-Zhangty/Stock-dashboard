#!/bin/sh
set -eu
crate="$(cd "$(dirname "$0")" && pwd)"
cargo build --manifest-path "$crate/Cargo.toml" --target wasm32-unknown-unknown --release --locked
cp "$crate/target/wasm32-unknown-unknown/release/realtime_core.wasm" "$crate/../frontend/public/realtime_core.wasm"
