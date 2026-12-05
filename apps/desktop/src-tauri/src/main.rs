#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod indicators;
mod network;
mod storage;

use serde::Deserialize;
use std::{path::PathBuf, sync::Mutex};
use tauri::{
    menu::{MenuBuilder, MenuItemBuilder},
    tray::TrayIconBuilder,
    AppHandle, Emitter, Manager, State, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_deep_link::DeepLinkExt;
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_updater::{Update, UpdaterExt};
use url::Url;

#[derive(Default)]
struct Links(Mutex<Vec<String>>);

#[derive(Default)]
struct PendingUpdate(Mutex<Option<(Update, Vec<u8>)>>);

fn focus(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn deliver(app: &AppHandle, url: &str) {
    let Ok(address) = Url::parse(url) else { return };
    if address.scheme() != "finapp" || !matches!(address.host_str(), Some("auth" | "chart")) {
        return;
    }
    if let Ok(mut links) = app.state::<Links>().0.lock() {
        if !links.iter().any(|item| item == url) {
            if links.len() >= 12 {
                links.remove(0);
            }
            links.push(url.into());
        }
    }
    focus(app);
    let _ = app.emit_to("main", "app-deep-link", url);
}

#[tauri::command]
fn take_launch_links(state: State<Links>, window: tauri::WebviewWindow) -> Vec<String> {
    if window.label() != "main" {
        return Vec::new();
    }
    state
        .0
        .lock()
        .map(|mut links| std::mem::take(&mut *links))
        .unwrap_or_default()
}

#[tauri::command]
fn open_system_browser(net: State<network::Network>, url: String) -> Result<(), String> {
    let url = Url::parse(&url).map_err(|_| "Invalid browser URL")?;
    if url.origin() != net.origin.origin()
        || url.path() != "/"
        || !url
            .query_pairs()
            .any(|(key, value)| key == "desktop_auth" && value.len() == 43)
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return Err("Untrusted sign-in address".into());
    }
    open::that_detached(url.as_str()).map_err(|error| error.to_string())
}

#[tauri::command]
async fn open_chart_window(app: AppHandle, query: String) -> Result<(), String> {
    if query.len() > 384 || app.webview_windows().len() >= 12 {
        return Err("Chart window limit reached".into());
    }
    let pairs: Vec<_> = url::form_urlencoded::parse(query.as_bytes()).collect();
    if pairs.iter().any(|(key, value)| {
        !matches!(&**key, "symbol" | "market" | "period")
            || value.is_empty()
            || value.len() > 96
            || value.contains('\0')
    }) {
        return Err("Invalid chart address".into());
    }
    let id = uuid::Uuid::new_v4().to_string();
    let mut page = url::form_urlencoded::Serializer::new(String::from("desktop=1&view=chart"));
    page.append_pair("window", &id);
    page.extend_pairs(
        pairs
            .iter()
            .map(|(key, value)| (key.as_ref(), value.as_ref())),
    );
    let address = PathBuf::from(format!("index.html?{}", page.finish()));
    WebviewWindowBuilder::new(
        &app,
        format!("chart-{id}"),
        WebviewUrl::App(address),
    )
    .title("Trade Dashboard")
    .inner_size(1200.0, 820.0)
    .build()
    .map(|_| ())
    .map_err(|error| error.to_string())
}

#[derive(Deserialize)]
struct Notice {
    title: String,
    message: String,
}

#[tauri::command]
fn native_notice(app: AppHandle, notice: Notice) -> bool {
    notice.title.len() <= 800
        && notice.message.len() <= 4000
        && app
            .notification()
            .builder()
            .title(notice.title)
            .body(notice.message)
            .show()
            .is_ok()
}

#[tauri::command]
async fn prepare_update(
    app: AppHandle,
    staged: State<'_, PendingUpdate>,
    window: tauri::WebviewWindow,
) -> Result<Option<String>, String> {
    if cfg!(debug_assertions) || window.label() != "main" {
        return Ok(None);
    }
    if let Some((update, _)) = staged.0.lock().map_err(|_| "Updater is busy")?.as_ref() {
        return Ok(Some(update.version.clone()));
    }
    let Some(update) = app
        .updater()
        .map_err(|error| error.to_string())?
        .check()
        .await
        .map_err(|error| error.to_string())?
    else {
        return Ok(None);
    };
    let bytes = update
        .download(|_, _| {}, || {})
        .await
        .map_err(|error| error.to_string())?;
    let version = update.version.clone();
    *staged.0.lock().map_err(|_| "Updater is busy")? = Some((update, bytes));
    Ok(Some(version))
}

#[tauri::command]
fn apply_update(app: AppHandle, staged: State<PendingUpdate>) -> Result<(), String> {
    let (update, bytes) = staged
        .0
        .lock()
        .map_err(|_| "Updater is busy")?
        .take()
        .ok_or("No verified update is ready")?;
    update.install(bytes).map_err(|error| error.to_string())?;
    app.restart()
}

fn main() {
    let mut builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _| {
            for arg in args {
                if arg.starts_with("finapp:") {
                    deliver(app, &arg);
                }
            }
            focus(app);
        }))
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_notification::init())
        .manage(indicators::Indicators::default())
        .manage(Links::default())
        .manage(PendingUpdate::default());
    if !cfg!(debug_assertions) {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }
    builder
        .setup(|app| {
            let dir = app.path().app_local_data_dir()?;
            std::fs::create_dir_all(&dir)?;
            app.manage(storage::open(&dir.join("workspace.sqlite"))?);
            app.manage(network::configure()?);
            if let Some(urls) = app.deep_link().get_current()? {
                for url in urls {
                    deliver(app.handle(), url.as_str());
                }
            }
            let handle = app.handle().clone();
            app.deep_link().on_open_url(move |event| {
                for url in event.urls() {
                    deliver(&handle, url.as_str());
                }
            });
            let show = MenuItemBuilder::with_id("show", "Trade Dashboard").build(app)?;
            let quit = MenuItemBuilder::with_id("quit", "Quit").build(app)?;
            let menu = MenuBuilder::new(app).items(&[&show, &quit]).build()?;
            let mut tray = TrayIconBuilder::new()
                .tooltip("Trade Dashboard")
                .menu(&menu)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "show" => focus(app),
                    "quit" => app.exit(0),
                    _ => {}
                });
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if matches!(event, WindowEvent::Destroyed) {
                window
                    .state::<indicators::Indicators>()
                    .close_window(window.label());
            }
            if window.label() == "main" {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            take_launch_links,
            open_system_browser,
            open_chart_window,
            native_notice,
            prepare_update,
            apply_update,
            indicators::indicator_reset,
            indicators::indicator_sample,
            indicators::indicator_close,
            storage::local_read,
            storage::local_compare_and_set,
            storage::secret_get,
            storage::secret_set,
            network::gateway_request,
            network::cancel_gateway_request,
            network::connect_gateway_socket,
            network::write_gateway_socket,
        ])
        .run(tauri::generate_context!())
        .expect("Trade Dashboard could not start");
}
