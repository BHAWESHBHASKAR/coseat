//! Where coseat keeps its files, and finding the programs it uses.

use std::path::PathBuf;

fn home() -> PathBuf {
    std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map(PathBuf::from).unwrap_or_default()
}

/// Owner-only folder for memory, the agent's working folder, the socket and short-lived audio.
pub fn data_dir() -> PathBuf {
    let dir = if let Some(d) = std::env::var_os("COSEAT_DATA") {
        PathBuf::from(d)
    } else if cfg!(target_os = "macos") {
        home().join("Library/Application Support/coseat")
    } else if cfg!(windows) {
        std::env::var_os("APPDATA").map(PathBuf::from).unwrap_or_else(home).join("coseat")
    } else {
        std::env::var_os("XDG_DATA_HOME").map(PathBuf::from).unwrap_or_else(|| home().join(".local/share")).join("coseat")
    };
    let _ = std::fs::create_dir_all(&dir);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700));
    }
    dir
}

pub fn socket_path() -> PathBuf {
    data_dir().join("teach.sock")
}

/// A program on PATH or in the usual install folders, which an app launched from Finder lacks.
pub fn find(program: &str) -> Option<PathBuf> {
    let mut dirs: Vec<PathBuf> = std::env::var_os("PATH").map(|p| std::env::split_paths(&p).collect()).unwrap_or_default();
    for d in [".local/bin", ".npm-global/bin", ".bun/bin", ".cargo/bin"] {
        dirs.push(home().join(d));
    }
    dirs.extend(["/opt/homebrew/bin", "/usr/local/bin"].map(PathBuf::from));
    dirs.into_iter().map(|d| d.join(program)).find(|p| p.is_file())
}
