//! What coseat remembers about the user, in a local SQLite file the user can list and clear.

use std::sync::Mutex;

use anyhow::Result;
use rusqlite::Connection;

pub struct Memory {
    db: Mutex<Connection>,
}

impl Memory {
    pub fn open() -> Result<Self> {
        let db = Connection::open(crate::paths::data_dir().join("memory.db"))?;
        db.execute_batch(
            "CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY,
                fact TEXT NOT NULL,
                created INTEGER NOT NULL DEFAULT (unixepoch())
            );",
        )?;
        Ok(Self { db: Mutex::new(db) })
    }

    fn db(&self) -> std::sync::MutexGuard<'_, Connection> {
        self.db.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn add(&self, fact: &str) -> Result<i64> {
        let db = self.db();
        db.execute("INSERT INTO facts (fact) VALUES (?1)", [fact.trim()])?;
        Ok(db.last_insert_rowid())
    }

    pub fn forget(&self, id: i64) -> Result<bool> {
        Ok(self.db().execute("DELETE FROM facts WHERE id = ?1", [id])? > 0)
    }

    pub fn clear(&self) -> Result<usize> {
        Ok(self.db().execute("DELETE FROM facts", [])?)
    }

    pub fn list(&self) -> Result<Vec<(i64, String)>> {
        let db = self.db();
        let mut q = db.prepare("SELECT id, fact FROM facts ORDER BY id")?;
        let rows = q.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    /// The facts as lines for the agent, or "" when there are none.
    pub fn brief(&self) -> String {
        self.list().unwrap_or_default().iter().map(|(id, f)| format!("#{id} {f}\n")).collect()
    }
}
