{
  "targets": [{
    "target_name": "realtime_node",
    "sources": ["realtime_node.c"],
    "include_dirs": ["../../include"],
    "defines": ["NAPI_VERSION=8"],
    "conditions": [
      ["OS=='win'", {
        "libraries": ["<(module_root_dir)/../../target/release/realtime_core.lib", "advapi32.lib", "bcrypt.lib", "ntdll.lib", "userenv.lib", "ws2_32.lib"]
      }, {
        "libraries": ["<(module_root_dir)/../../target/release/librealtime_core.a"]
      }]
    ]
  }]
}
