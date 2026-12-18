//! Dictation output: type the words into whatever field has focus.

use anyhow::{Result, anyhow};
use enigo::{Enigo, Keyboard, Settings};

/// Types `text` as keyboard input, leaving the clipboard alone. Needs Accessibility permission.
pub fn type_text(text: &str) -> Result<()> {
    // Let the hotkey's modifiers come up first, or the first letters arrive as shortcuts.
    std::thread::sleep(std::time::Duration::from_millis(120));
    let mut enigo = Enigo::new(&Settings::default()).map_err(|e| anyhow!("keyboard: {e}"))?;
    enigo.text(text).map_err(|e| anyhow!("typing: {e}"))
}
