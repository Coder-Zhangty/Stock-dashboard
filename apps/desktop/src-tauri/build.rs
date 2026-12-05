fn main() {
    for variable in ["FIN_GATEWAY_ORIGIN", "FIN_GATEWAY_SPKI_PINS"] {
        println!("cargo:rerun-if-env-changed={variable}");
    }
    tauri_build::build()
}
