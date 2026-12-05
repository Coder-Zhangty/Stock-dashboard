use rusqlite::{params, Connection, OptionalExtension};
use serde::Serialize;
use std::{fs, io::Write, path::Path, sync::Mutex, time::Duration};
use tauri::{AppHandle, Manager, State};

pub struct LocalStore(pub Mutex<Connection>);

#[derive(Serialize)]
pub struct StoredValue {
    revision: u64,
    value: Option<String>,
}

pub fn open(path: &Path) -> Result<LocalStore, rusqlite::Error> {
    let db = Connection::open(path)?;
    db.busy_timeout(Duration::from_secs(4))?;
    db.execute_batch(
        "PRAGMA journal_mode=WAL;
         CREATE TABLE IF NOT EXISTS local_data (
           namespace TEXT NOT NULL, key TEXT NOT NULL, revision INTEGER NOT NULL, value TEXT NOT NULL,
           PRIMARY KEY(namespace, key));",
    )?;
    Ok(LocalStore(Mutex::new(db)))
}

fn check(namespace: &str, key: &str) -> Result<(), String> {
    if !matches!(namespace, "workspace" | "cache" | "outbox") || key.is_empty() || key.len() > 512 {
        return Err("Invalid local storage address".into());
    }
    Ok(())
}

#[tauri::command]
pub fn local_read(
    store: State<LocalStore>,
    namespace: String,
    key: String,
) -> Result<StoredValue, String> {
    check(&namespace, &key)?;
    let db = store.0.lock().map_err(|_| "Local SQLite is unavailable")?;
    db.query_row(
        "SELECT revision,value FROM local_data WHERE namespace=? AND key=?",
        params![namespace, key],
        |row| {
            Ok(StoredValue {
                revision: row.get(0)?,
                value: row.get(1)?,
            })
        },
    )
    .optional()
    .map(|row| {
        row.unwrap_or(StoredValue {
            revision: 0,
            value: None,
        })
    })
    .map_err(|error| error.to_string())
}

#[tauri::command]
pub fn local_compare_and_set(
    store: State<LocalStore>,
    namespace: String,
    key: String,
    revision: u64,
    value: String,
) -> Result<bool, String> {
    check(&namespace, &key)?;
    if value.len() > 24_000_000 {
        return Err("Local item is too large".into());
    }
    let db = store.0.lock().map_err(|_| "Local SQLite is unavailable")?;
    let count = if revision == 0 {
        db.execute(
            "INSERT OR IGNORE INTO local_data VALUES (?,?,1,?)",
            params![namespace, key, value],
        )
    } else {
        db.execute("UPDATE local_data SET revision=revision+1,value=? WHERE namespace=? AND key=? AND revision=?",
                   params![value, namespace, key, revision])
    };
    count
        .map(|rows| rows == 1)
        .map_err(|error| error.to_string())
}

fn key_path(app: &AppHandle, key: &str) -> Result<std::path::PathBuf, String> {
    if key.is_empty()
        || key.len() > 120
        || !key
            .bytes()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == b'-')
    {
        return Err("Invalid credential name".into());
    }
    let directory = app
        .path()
        .app_local_data_dir()
        .map_err(|error| error.to_string())?
        .join("vault");
    fs::create_dir_all(&directory).map_err(|error| error.to_string())?;
    Ok(directory.join(format!("{key}.sealed")))
}

#[tauri::command]
pub fn secret_get(app: AppHandle, key: String) -> Result<Option<String>, String> {
    let path = key_path(&app, &key)?;
    match fs::read(path) {
        Ok(bytes) => String::from_utf8(protect(&bytes, &key, false)?)
            .map(Some)
            .map_err(|_| "Invalid vault item".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.to_string()),
    }
}

#[tauri::command]
pub fn secret_set(app: AppHandle, key: String, value: Option<String>) -> Result<(), String> {
    let path = key_path(&app, &key)?;
    if let Some(value) = value {
        if value.len() > 4_000_000 {
            return Err("Vault item is too large".into());
        }
        let sealed = protect(value.as_bytes(), &key, true)?;
        let mut pending =
            tempfile::NamedTempFile::new_in(path.parent().ok_or("Invalid vault path")?)
                .map_err(|error| error.to_string())?;
        pending
            .write_all(&sealed)
            .and_then(|_| pending.as_file().sync_all())
            .map_err(|error| error.to_string())?;
        pending.persist(path).map_err(|error| error.to_string())?;
    } else if let Err(error) = fs::remove_file(path) {
        if error.kind() != std::io::ErrorKind::NotFound {
            return Err(error.to_string());
        }
    }
    Ok(())
}

#[cfg(windows)]
fn protect(bytes: &[u8], key: &str, encrypt: bool) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptProtectData, CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };
    let blob = |data: &[u8]| CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr().cast_mut(),
    };
    let input = blob(bytes);
    let entropy = blob(key.as_bytes());
    let mut output = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    unsafe {
        let flags = CRYPTPROTECT_UI_FORBIDDEN;
        let empty = std::ptr::null_mut();
        let ok = if encrypt {
            CryptProtectData(
                &input,
                std::ptr::null(),
                &entropy,
                empty,
                std::ptr::null_mut(),
                flags,
                &mut output,
            )
        } else {
            CryptUnprotectData(
                &input,
                std::ptr::null_mut(),
                &entropy,
                empty,
                std::ptr::null_mut(),
                flags,
                &mut output,
            )
        };
        if ok == 0 || output.pbData.is_null() {
            return Err("Windows DPAPI could not open the credential".into());
        }
        let result = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
        LocalFree(output.pbData.cast());
        Ok(result)
    }
}

#[cfg(not(windows))]
fn protect(_: &[u8], _: &str, _: bool) -> Result<Vec<u8>, String> {
    Err("The desktop secure vault requires Windows".into())
}
