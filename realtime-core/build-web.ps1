$ErrorActionPreference = 'Stop'
$crate = $PSScriptRoot
$manifest = Join-Path $crate 'Cargo.toml'
cargo build --manifest-path $manifest --target wasm32-unknown-unknown --release --locked
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$file = Join-Path $crate 'target/wasm32-unknown-unknown/release/realtime_core.wasm'
Copy-Item -LiteralPath $file -Destination (Join-Path $crate '../frontend/public/realtime_core.wasm')
