//! R712: the daily spend limit of a run without Python's engine (`aurora-rs -t`), on the same `spend.json` and lock.

use std::path::PathBuf;
use std::sync::Mutex;

use serde_json::{Map, Value, json};

use crate::approvals::FileLock;

pub struct DailySpend {
    path: PathBuf,
    cap: f64,
    /// Spent by this process and not written (a full disk must not make it free).
    unwritten: Mutex<f64>,
}

fn today() -> String {
    chrono::Local::now().format("%Y-%m-%d").to_string()
}

impl DailySpend {
    pub fn new(home: &std::path::Path, cap: f64) -> Self {
        Self { path: home.join("spend.json"), cap: if cap.is_finite() { cap.max(0.0) } else { 0.0 }, unwritten: Mutex::new(0.0) }
    }

    /// An absent ledger is empty; one that cannot be read is an error.
    fn ledger(&self) -> Result<Map<String, Value>, ()> {
        match std::fs::read(&self.path) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Map::new()),
            Err(_) => Err(()),
            Ok(b) => serde_json::from_slice(&b).map_err(|_| ()),
        }
    }

    pub fn add(&self, usd: f64) {
        if !(usd.is_finite() && usd > 0.0) {
            return;
        }
        let _lock = FileLock::take(&self.path.with_extension("json.lock"));
        let written = self.ledger().ok().is_some_and(|mut led| {
            let oldest = (chrono::Local::now() - chrono::Duration::days(60)).format("%Y-%m-%d").to_string();
            led.retain(|k, _| *k >= oldest);
            let total = led.get(&today()).and_then(Value::as_f64).unwrap_or(0.0) + usd;
            led.insert(today(), json!((total * 1e6).round() / 1e6));
            crate::paths::write_atomic(&self.path, Value::Object(led).to_string().as_bytes(), None).is_ok()
        });
        if !written {
            *self.unwritten.lock().expect("spend lock") += usd;
        }
    }

    /// As Python's `Engine.budget_check`: why the run must stop, or `None`.
    pub fn over(&self) -> Option<String> {
        if self.cap <= 0.0 {
            return None;
        }
        let Ok(led) = self.ledger() else {
            return Some(format!("stopped: the daily spend limit cannot be checked: {} is unreadable", self.path.display()));
        };
        let spent = led.get(&today()).and_then(Value::as_f64).unwrap_or(0.0).max(0.0) + *self.unwritten.lock().expect("spend lock");
        (spent >= self.cap).then(|| format!("stopped: daily spend limit ${:.2} reached (${spent:.2} spent) — /budget to change it", self.cap))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_ledger_counts_and_an_unreadable_one_stops() {
        let d = tempfile::tempdir().unwrap();
        let s = DailySpend::new(d.path(), 1.0);
        s.add(0.6);
        assert!(s.over().is_none());
        s.add(0.6);
        assert!(s.over().unwrap().contains("daily spend limit $1.00 reached"));
        std::fs::write(d.path().join("spend.json"), "{broken").unwrap();
        assert!(s.over().unwrap().contains("unreadable"));
        assert!(DailySpend::new(d.path(), 0.0).over().is_none());
    }
}
