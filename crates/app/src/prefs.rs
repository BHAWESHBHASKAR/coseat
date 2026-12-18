//! The user's choices, kept in `prefs.json` in coseat's folder: which agent answers, and whether the
//! dictation shortcut is on. The voice crate also reads `models`, the voice model's folder,
//! for an app started from Finder.

use serde_json::{Value, json};

fn file() -> std::path::PathBuf {
    crate::paths::data_dir().join("prefs.json")
}

fn load() -> Value {
    std::fs::read(file()).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_else(|| json!({}))
}

fn save(key: &str, value: Value) {
    let mut v = load();
    v[key] = value;
    if let Ok(bytes) = serde_json::to_vec_pretty(&v) {
        let _ = std::fs::write(file(), bytes);
    }
}

/// "claude", "codex" or "antigravity", when the user picked one.
pub fn agent() -> Option<String> {
    load()["agent"].as_str().map(String::from)
}

pub fn set_agent(id: &str) {
    save("agent", json!(id));
}

/// The ⌥⌥ dictation shortcut, on unless turned off.
pub fn dictation() -> bool {
    load()["dictation"].as_bool().unwrap_or(true)
}

pub fn set_dictation(on: bool) {
    save("dictation", json!(on));
}
