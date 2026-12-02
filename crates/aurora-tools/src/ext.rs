//! The `aurora-ext/1` client (R477): runs `python -m aurora.exthost` as a
//! child process and offers its tools (Python's bundled web, MCP and lint
//! extensions, and the user's own) as ordinary tools. A host that cannot start
//! means no extension tools and a warning, never a failed run.

use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use aurora_core::ext::{self, CallParams, CallResult, InitializeParams, InitializeResult, Request, Response};
use aurora_core::{Args, CancellationToken, Tool, ToolSpec};
use serde::de::DeserializeOwned;
use serde_json::Value;

use crate::arg_str;
use crate::sandbox::{self, Policy};

/// The writing side and the process, apart from the reading side: a cancel must get through while a call is waiting.
struct Proc {
    /// Ends the thread that started the child: the box dies with that thread, so it waits here.
    _alive: std::sync::mpsc::Sender<()>,
    child: Child,
    stdin: ChildStdin,
}

impl Proc {
    fn send(&mut self, line: &str) -> Result<(), String> {
        self.stdin.write_all(line.as_bytes()).and_then(|_| self.stdin.flush()).map_err(|e| format!("extension host: {e}"))
    }
    fn kill(mut self) {
        // R714: the host leads its own group, so what it started (MCP servers) ends with it
        // SAFETY: plain syscall; the child is not reaped yet, so its group id is still its own.
        unsafe { libc::killpg(self.child.id() as libc::pid_t, libc::SIGKILL) };
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The reading side; whoever holds it is the one call in progress.
struct Conn {
    stdout: BufReader<ChildStdout>,
    next_id: u64,
}

/// A host, shared by its tools. Calls are answered one at a time; a host that was stopped or died is started again
/// by the next call (R660).
pub struct Host {
    python: String,
    boxed: Option<Policy>,
    /// R721: how long one call may take; `None` is no limit.
    limit: Option<Duration>,
    paths: Vec<String>,
    config: Value,
    /// R723: where the tools are remembered; `None` when they cannot be.
    cache: Option<PathBuf>,
    conn: Mutex<Option<Conn>>,
    proc: Mutex<Option<Proc>>,
}

/// How long a cancelled call gets to end by itself before the host is killed.
const CANCEL_GRACE: Duration = Duration::from_secs(2);

/// R714: how long the host may take to load its extensions; below the 60 s a front end waits for the core.
const START_TIMEOUT: Duration = Duration::from_secs(45);
const END_TIMEOUT: Duration = Duration::from_secs(5);
/// R714: the protocol's longest line, in both directions.
const MAX_LINE: u64 = 16 * 1024 * 1024;

impl Drop for Host {
    fn drop(&mut self) {
        let running = self.proc.lock().is_ok_and(|p| p.is_some());
        let conn = self.conn.get_mut().ok().and_then(Option::take);
        if let (true, Some(mut c)) = (running, conn) {
            let _ = self.within(END_TIMEOUT, || self.exchange::<_, Value>(&mut c, "shutdown", serde_json::json!({}), None));
        }
        self.kill();
    }
}

impl Host {
    fn proc(&self) -> std::sync::MutexGuard<'_, Option<Proc>> {
        self.proc.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn kill(&self) {
        let p = self.proc().take();
        if let Some(p) = p {
            p.kill();
        }
    }

    fn command(&self) -> Command {
        let mut cmd = match &self.boxed {
            None => {
                let mut c = Command::new(&self.python);
                c.args(["-m", "aurora.exthost"]);
                c
            }
            Some(p) => {
                let cwd = std::env::current_dir().unwrap_or_else(|_| "/".into());
                let line = format!("exec {} -m aurora.exthost", aurora_storage::pathlike::shlex_quote(&self.python));
                let mut a = sandbox::argv(p, &line, &cwd, "/bin/sh", None);
                // the box hides AURORA_HOME: the extensions' own folder is shown, read-only
                let at = a.iter().position(|x| x == "--setenv").unwrap_or(0);
                let show = self.paths.iter().filter_map(|d| std::fs::canonicalize(d).ok()).map(|d| d.display().to_string());
                a.splice(at..at, show.flat_map(|d| ["--ro-bind".to_string(), d.clone(), d]).collect::<Vec<_>>());
                let keys = key_names(&self.config);
                let mut c = Command::new(&a[0]);
                c.args(&a[1..]).env_clear().envs(sandbox::env(crate::env_vars()).into_iter().filter(|(k, _)| !keys.contains(k)));
                c
            }
        };
        cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit()).process_group(0);
        cmd
    }

    /// Run `f`; a host that keeps it waiting longer than `limit` is killed, which ends the wait.
    fn within<R>(&self, limit: Duration, f: impl FnOnce() -> Result<R, String>) -> Result<R, String> {
        let pid = self.proc().as_ref().map(|p| p.child.id() as libc::pid_t);
        let (tx, rx) = std::sync::mpsc::channel::<()>();
        std::thread::scope(|s| {
            let late = s.spawn(move || {
                let late = matches!(rx.recv_timeout(limit), Err(std::sync::mpsc::RecvTimeoutError::Timeout));
                if let (true, Some(pid)) = (late, pid) {
                    // by pid, not through the lock: a write to a host that does not read holds it
                    // SAFETY: plain syscall; whoever waits in `f` has not reaped the child.
                    unsafe { libc::killpg(pid, libc::SIGKILL) };
                }
                late
            });
            let r = f();
            drop(tx);
            match late.join() {
                Ok(true) if r.is_err() => Err(format!("extension host: no answer in {} s", limit.as_secs())),
                _ => r,
            }
        })
    }

    /// Start the process and `initialize` it.
    fn spawn(&self) -> Result<(Conn, InitializeResult), String> {
        let (alive, parked) = std::sync::mpsc::channel::<()>();
        let mut cmd = self.command();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let _ = tx.send(cmd.spawn());
            let _ = parked.recv();
        });
        let mut child = rx
            .recv()
            .map_err(|e| e.to_string())?
            .map_err(|e| format!("cannot start {} -m aurora.exthost ({e})", self.python))?;
        let (Some(stdin), Some(stdout)) = (child.stdin.take(), child.stdout.take()) else {
            return Err("no pipes to the extension host".into());
        };
        self.kill();
        *self.proc() = Some(Proc { _alive: alive, child, stdin });
        let mut conn = Conn { stdout: BufReader::new(stdout), next_id: 0 };
        // a boxed host gets the config without the sections that can hold keys
        let mut config = self.config.clone();
        if let (Some(m), true) = (config.as_object_mut(), self.boxed.is_some()) {
            m.remove("providers");
            m.remove("mcp_servers");
        }
        let params = InitializeParams { protocol: ext::PROTOCOL, paths: self.paths.clone(), config: &config };
        match self.within(START_TIMEOUT, || self.exchange(&mut conn, "initialize", params, None)) {
            Ok(r) => Ok((conn, r)),
            Err(e) => {
                self.kill();
                Err(e)
            }
        }
    }

    /// One request and its answer. `sent` receives the request's id, for a later `cancel`.
    fn exchange<P: serde::Serialize, R: DeserializeOwned>(
        &self, conn: &mut Conn, method: &str, params: P, sent: Option<&AtomicU64>,
    ) -> Result<R, String> {
        conn.next_id += 1;
        let id = conn.next_id;
        let mut line = serde_json::to_string(&Request::new(id, method, params)).map_err(|e| e.to_string())?;
        line.push('\n');
        self.proc().as_mut().ok_or("the extension host was stopped")?.send(&line)?;
        if let Some(s) = sent {
            s.store(id, Ordering::SeqCst);
        }
        let mut buf = String::new();
        loop {
            buf.clear();
            let n = (&mut conn.stdout).take(MAX_LINE + 1).read_line(&mut buf).map_err(|e| format!("extension host: {e}"))?;
            if n as u64 > MAX_LINE {
                return Err("the extension host's answer is too large".into());
            }
            if n == 0 {
                return Err("extension host exited".into());
            }
            if buf.trim().is_empty() {
                continue;
            }
            let resp: Response<R> = serde_json::from_str(&buf).map_err(|e| format!("extension host sent bad JSON: {e}"))?;
            if resp.id != Some(id) {
                continue;
            }
            if let Some(err) = resp.error {
                return Err(format!("extension host error {}: {}", err.code, err.message));
            }
            return resp.result.ok_or_else(|| "extension host sent no result".into());
        }
    }

    /// R723: keep the tool list for the next start; one that had something to warn about is asked again.
    fn remember(&self, init: &InitializeResult) {
        let Some(f) = &self.cache else { return };
        if !init.warnings.is_empty() {
            let _ = std::fs::remove_file(f);
        } else if let (Ok(text), Some(dir)) = (serde_json::to_string(&init.tools), f.parent()) {
            // written aside and moved, so a reader never sees half of it
            let tmp = dir.join(format!(".{}.tmp", std::process::id()));
            if std::fs::create_dir_all(dir).is_ok() && std::fs::write(&tmp, text).is_ok() {
                let _ = std::fs::rename(&tmp, f);
            }
            prune(dir);
        }
    }

    /// Tell the host to stop call `id`.
    fn cancel(&self, id: u64) {
        let line = format!("{{\"jsonrpc\":\"2.0\",\"method\":\"cancel\",\"params\":{{\"id\":{id}}}}}\n");
        if let Some(p) = self.proc().as_mut() {
            let _ = p.send(&line);
        }
    }

    fn call_tool(&self, name: &str, args: &Args, sent: &AtomicU64, cancel: &CancellationToken) -> String {
        let Ok(mut g) = self.conn.lock() else { return "[tool error: extension host lock poisoned]".into() };
        if cancel.is_cancelled() {
            return CANCELLED.into(); // it was still waiting its turn
        }
        if g.is_none() || self.proc().is_none() {
            match self.spawn() {
                Ok((conn, init)) => {
                    self.remember(&init);
                    *g = Some(conn)
                }
                Err(e) => return format!("[tool error: {name}: extensions unavailable: {e}]"),
            }
        }
        if cancel.is_cancelled() {
            return CANCELLED.into();
        }
        let Some(conn) = g.as_mut() else { return "[tool error: the extension host is not running]".into() };
        match self.exchange::<_, CallResult>(conn, "tools/call", CallParams { name, arguments: args }, Some(sent)) {
            // the in-process engine names the tool in a raised error: `[tool error: <name>: Type: msg]`
            Ok(r) if r.is_error => match r.output.strip_prefix("[tool error: ") {
                Some(rest) => format!("[tool error: {name}: {rest}"),
                None => r.output,
            },
            Ok(r) => r.output,
            Err(e) => {
                *g = None;
                self.kill();
                format!("[tool error: {name}: {e}]")
            }
        }
    }
}

const CANCELLED: &str = "[cancelled by user]";

/// R721: `runtime.extension_timeout` seconds (default 600, 0 is none); never below what an MCP server's own `timeout` allows.
fn call_limit(config: &Value) -> Option<Duration> {
    let secs = config["runtime"]["extension_timeout"].as_f64().filter(|s| s.is_finite() && *s >= 0.0).unwrap_or(600.0);
    if secs == 0.0 {
        return None;
    }
    let mcp = config["mcp_servers"].as_array().into_iter().flatten().filter_map(|s| s["timeout"].as_f64()).fold(0.0, f64::max);
    Some(Duration::from_secs_f64(secs.max(if mcp > 0.0 { mcp + 30.0 } else { 0.0 }).min(86_400.0)))
}

/// The variables the config names as holding a key.
fn key_names(config: &Value) -> std::collections::HashSet<String> {
    let providers = config["providers"].as_object().into_iter().flatten();
    providers.flat_map(|(_, p)| ["api_key_env", "token_env"].map(|k| p[k].as_str().unwrap_or("").to_string())).collect()
}

/// Old lists go: only the newest few are kept.
fn prune(dir: &std::path::Path) {
    let mut all: Vec<_> = std::fs::read_dir(dir).into_iter().flatten().flatten()
        .filter_map(|e| Some((e.metadata().ok()?.modified().ok()?, e.path()))).collect();
    all.sort();
    let extra = all.len().saturating_sub(16);
    for (_, p) in all.into_iter().take(extra) {
        let _ = std::fs::remove_file(p);
    }
}

/// R723: the file that remembers the tools of `paths`, named after everything they depend on. `None` (asked at every
/// start) when an MCP server decides them, or one of the user's own files makes them up in `register`.
fn cache_file(python: &str, paths: &[PathBuf], config: &Value, boxed: bool, home: &std::path::Path) -> Option<PathBuf> {
    let bundled = paths.iter().all(|p| p.ends_with("extensions_bundled"));
    if paths.is_empty() || (bundled && config["mcp_servers"].as_array().is_some_and(|a| !a.is_empty())) {
        return None;
    }
    let mut key = format!("1|{}|{python}|{boxed}|{}|", env!("CARGO_PKG_VERSION"), config["runtime"]);
    for dir in paths {
        let mut files: Vec<PathBuf> = std::fs::read_dir(dir).ok()?.flatten().map(|e| e.path()).filter(|p| !p.ends_with("__pycache__")).collect();
        if bundled {
            files.push(dir.parent()?.join("exthost.py"));
        }
        files.sort();
        for f in files {
            let m = std::fs::metadata(&f).ok()?;
            let text = std::fs::read_to_string(&f);
            // a folder, a compiled module, or tools that are worked out when it loads: nothing to go by
            if !bundled && (!m.is_file() || text.as_ref().map_or(true, |t| t.contains("register"))) {
                return None;
            }
            key.push_str(&format!("{}:{}:{}|", f.display(), m.len(), m.modified().ok()?.duration_since(std::time::UNIX_EPOCH).ok()?.as_nanos()));
        }
    }
    let hex: String = <sha2::Sha256 as sha2::Digest>::digest(key.as_bytes()).iter().take(16).map(|b| format!("{b:02x}")).collect();
    Some(home.join("cache").join("extension-tools").join(format!("{hex}.json")))
}

/// The tools of `paths`, with the warnings to show. The host starts now, or (R723) at the first call when the tools
/// are known from an earlier start.
pub fn start(python: &str, paths: &[PathBuf], config: &Value, boxed: Option<Policy>, home: &std::path::Path) -> (Vec<Arc<dyn Tool>>, Vec<String>) {
    let host = Host {
        python: python.into(),
        cache: cache_file(python, paths, config, boxed.is_some(), home),
        boxed,
        limit: call_limit(config),
        paths: paths.iter().map(|p| p.display().to_string()).collect(),
        config: config.clone(),
        conn: Mutex::new(None),
        proc: Mutex::new(None),
    };
    let known = host.cache.as_ref().and_then(|f| serde_json::from_str::<Vec<ToolSpec>>(&std::fs::read_to_string(f).ok()?).ok());
    if let Some(specs) = known {
        let host = Arc::new(host);
        return (specs.into_iter().map(|spec| Arc::new(ExtTool { spec, host: host.clone() }) as Arc<dyn Tool>).collect(), Vec::new());
    }
    let init = match host.spawn() {
        Ok((conn, init)) => {
            host.remember(&init);
            if let Ok(mut g) = host.conn.lock() {
                *g = Some(conn);
            }
            init
        }
        Err(e) => return (Vec::new(), vec![format!("extensions unavailable: {e}")]),
    };
    let host = Arc::new(host);
    let tools = init
        .tools
        .into_iter()
        .map(|spec| Arc::new(ExtTool { spec, host: host.clone() }) as Arc<dyn Tool>)
        .collect();
    (tools, init.warnings)
}

/// Where Python keeps its bundled extensions, asked of that same interpreter.
pub fn bundled_dir(python: &str) -> Option<PathBuf> {
    let out = Command::new(python)
        .args(["-c", "import aurora.extensions as e; print(e._BUNDLED_DIR)"])
        .stderr(Stdio::null())
        .output()
        .ok()?;
    let s = String::from_utf8_lossy(&out.stdout).trim().to_string();
    (out.status.success() && !s.is_empty()).then(|| PathBuf::from(s))
}

pub struct ExtTool {
    spec: ToolSpec,
    host: Arc<Host>,
}

#[async_trait]
impl Tool for ExtTool {
    fn spec(&self) -> ToolSpec {
        self.spec.clone()
    }
    /// R119: every `mcp_*` call asks; R283: web_fetch asks for a non-public or data-carrying URL.
    fn needs_approval(&self, args: &Args) -> bool {
        let name = self.spec.name.as_str();
        name.starts_with("mcp_") || (name == "web_fetch" && crate::url::url_needs_approval(arg_str(args, "url")))
    }
    fn parallel_safe(&self) -> bool {
        matches!(self.spec.name.as_str(), "web_search" | "web_fetch")
    }
    fn preview(&self, args: &Args) -> String {
        format!("{}({})", self.spec.name, aurora_core::pyjson::dumps(&Value::Object(args.clone())))
    }
    async fn run(&self, args: &Args, cancel: &CancellationToken) -> String {
        let stop = cancel.child_token();
        let (host, name, a, job_stop) = (self.host.clone(), self.spec.name.clone(), args.clone(), stop.clone());
        let sent = Arc::new(AtomicU64::new(0));
        let id = sent.clone();
        let mut job = tokio::task::spawn_blocking(move || host.call_tool(&name, &a, &id, &job_stop));
        let done = |r: Result<String, tokio::task::JoinError>| r.unwrap_or_else(|e| format!("[tool error: {}: {e}]", self.spec.name));
        let limit = self.host.limit;
        let late = async {
            match limit {
                Some(l) => tokio::time::sleep(l).await,
                None => std::future::pending().await,
            }
        };
        tokio::select! {
            r = &mut job => done(r),
            _ = late => {
                stop.cancel();
                let id = sent.load(Ordering::SeqCst);
                if id != 0 {
                    self.host.cancel(id);
                    if tokio::time::timeout(CANCEL_GRACE, &mut job).await.is_err() {
                        self.host.kill();
                    }
                }
                format!("[tool error: {}: no answer in {} s (runtime.extension_timeout)]", self.spec.name, limit.unwrap_or_default().as_secs())
            }
            _ = cancel.cancelled() => {
                // R660: ask first (an MCP call stops and its server lives on); a tool that cannot stop loses its host
                let id = sent.load(Ordering::SeqCst);
                if id == 0 {
                    return CANCELLED.into(); // not sent: the job sees the token and does not send it
                }
                self.host.cancel(id);
                match tokio::time::timeout(CANCEL_GRACE, &mut job).await {
                    Ok(r) => done(r),
                    Err(_) => {
                        self.host.kill();
                        "[cancelled by user — the extension host was stopped]".into()
                    }
                }
            }
        }
    }
}
