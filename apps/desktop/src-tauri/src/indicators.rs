use realtime_core::Engine;
use std::{collections::HashMap, sync::Mutex};
use tauri::{ipc::Response, Manager, State, WebviewWindow};
use uuid::Uuid;

type Bar = [f64; 6];
type Settings = (u32, u32, u32, u32, u32, f64);
type Charts = HashMap<Uuid, Engine>;

#[derive(Default)]
pub struct Indicators(Mutex<HashMap<String, Charts>>);

impl Indicators {
    pub fn close_window(&self, label: &str) {
        if let Ok(mut windows) = self.0.lock() {
            windows.remove(label);
        }
    }
}

fn sample(engine: &mut Engine, bar: Bar, closed: bool, output: &mut Vec<u8>) -> Result<(), String> {
    if engine.apply(bar, closed) != 0 {
        return Err("Invalid or stale indicator bar".into());
    }
    // Preserve NaNs (indicator warm-up) without converting the readout through JSON.
    for value in engine.values().iter().flatten() {
        output.extend_from_slice(&value.to_le_bytes());
    }
    Ok(())
}

#[tauri::command]
pub async fn indicator_reset(
    window: WebviewWindow,
    id: Uuid,
    intraday: bool,
    settings: Vec<Settings>,
    bars: Vec<Bar>,
    forming: Option<f64>,
) -> Result<Response, String> {
    if bars.is_empty() || bars.len() > 10_000 || settings.is_empty() || settings.len() > 60 {
        return Err("Invalid indicator snapshot size".into());
    }
    let (engine, output) = tauri::async_runtime::spawn_blocking(move || {
        let mut engine = Engine::new(intraday);
        let mut output = Vec::with_capacity(settings.len() * bars.len() * 24);
        for (kind, source, a, b, c, option) in settings {
            if engine.add(kind, source, a, b, c, option) < 0 {
                return Err("Invalid indicator settings".to_owned());
            }
        }
        for bar in bars {
            sample(&mut engine, bar, forming != Some(bar[0]), &mut output)?;
        }
        Ok((engine, output))
    })
    .await
    .map_err(|error| error.to_string())??;
    let state = window.state::<Indicators>();
    let mut windows = state.0.lock().map_err(|_| "Indicator engine is busy")?;
    if window.get_webview_window(window.label()).is_none() {
        return Err("Chart window closed".into());
    }
    let charts = windows.entry(window.label().into()).or_default();
    if charts.len() >= 16 && !charts.contains_key(&id) {
        return Err("Indicator engine limit reached".into());
    }
    charts.insert(id, engine);
    Ok(Response::new(output))
}

#[tauri::command]
pub async fn indicator_sample(
    state: State<'_, Indicators>,
    window: WebviewWindow,
    id: Uuid,
    bar: Bar,
    closed: bool,
) -> Result<Response, String> {
    let mut windows = state.0.lock().map_err(|_| "Indicator engine is busy")?;
    let engine = windows
        .get_mut(window.label())
        .and_then(|charts| charts.get_mut(&id))
        .ok_or("Indicator chart does not exist")?;
    let mut output = Vec::with_capacity(engine.values().len() * 24);
    sample(engine, bar, closed, &mut output)?;
    Ok(Response::new(output))
}

#[tauri::command]
pub fn indicator_close(state: State<Indicators>, window: WebviewWindow, id: Uuid) {
    if let Ok(mut windows) = state.0.lock() {
        if let Some(charts) = windows.get_mut(window.label()) {
            charts.remove(&id);
        }
    }
}
