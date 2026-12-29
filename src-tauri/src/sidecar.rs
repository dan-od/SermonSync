#[cfg(debug_assertions)]
use std::path::PathBuf;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Mutex,
};

use serde::Serialize;
#[cfg(debug_assertions)]
use std::io::{BufRead, BufReader};
#[cfg(debug_assertions)]
use std::process::{Child as SidecarChild, Stdio};
use tauri::{Emitter, Manager};
#[cfg(not(debug_assertions))]
use tauri_plugin_shell::{
    process::{CommandChild as SidecarChild, CommandEvent},
    ShellExt,
};

/// Event name the frontend listens to for real-time sidecar stdout/stderr
/// lines, surfaced independent of the HTTP `/api/logs` poll so startup
/// failures (crash, missing deps, port conflicts) are visible immediately
/// instead of manifesting only as a generic `fetch()` failure.
const SIDECAR_LOG_EVENT: &str = "sidecar://log";
/// Emitted once if the child process exits (crashes) unexpectedly.
const SIDECAR_EXIT_EVENT: &str = "sidecar://exit";
/// Emitted once if the child process could not even be spawned.
const SIDECAR_SPAWN_ERROR_EVENT: &str = "sidecar://spawn-error";

#[derive(Clone, Serialize)]
struct SidecarLogPayload {
    stream: &'static str, // "stdout" | "stderr"
    line: String,
}

#[derive(Clone, Serialize)]
struct SidecarExitPayload {
    code: Option<i32>,
}

#[derive(Clone, Serialize)]
struct SidecarSpawnErrorPayload {
    message: String,
}

static FORWARD_SIDECAR_STARTUP_LOGS: AtomicBool = AtomicBool::new(true);

pub(crate) struct SidecarState(pub(crate) Mutex<Option<SidecarChild>>);

/// SS-089: on Windows the sidecar is tied to a Job Object so that the whole
/// process tree dies with the app.
///
/// `Child::kill()` is `TerminateProcess` on the direct child and nothing else,
/// so uvicorn kept port 8000 after the window closed. Killing the tree at exit
/// (`taskkill /T`) would fix the orderly case only: if the app crashes or is
/// ended from Task Manager, no code of ours runs at all. A job created with
/// `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` is enforced by the kernel instead —
/// when the last handle to it closes, which the OS does for us however the
/// process dies, every process still in the job is terminated.
///
/// The handle is therefore deliberately kept for the lifetime of the process
/// and never closed early; closing it *is* the kill signal.
#[cfg(target_os = "windows")]
mod job {
    use std::sync::Mutex;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, SetInformationJobObject, TerminateJobObject,
        JobObjectExtendedLimitInformation, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    #[cfg(not(debug_assertions))]
    use windows_sys::Win32::System::Threading::{
        OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE,
    };

    // HANDLE is a raw pointer and so not Send; carry it as an isize.
    static JOB: Mutex<Option<isize>> = Mutex::new(None);

    fn create() -> Result<isize, String> {
        // SAFETY: a null name and null security attributes create an unnamed,
        // non-inheritable job; the returned handle is checked before use.
        let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if handle.is_null() || handle == INVALID_HANDLE_VALUE {
            return Err(format!(
                "could not create the sidecar job object (error {})",
                std::io::Error::last_os_error()
            ));
        }
        let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        // SAFETY: `limits` is a correctly sized, fully initialised struct of
        // the class named by JobObjectExtendedLimitInformation.
        let ok = unsafe {
            SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                std::ptr::addr_of!(limits).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if ok == 0 {
            let error = std::io::Error::last_os_error();
            unsafe { CloseHandle(handle) };
            return Err(format!("could not set kill-on-close on the job object: {error}"));
        }
        Ok(handle as isize)
    }

    /// Put `process` in the kill-on-close job, creating it on first use.
    ///
    /// Failure is reported but not fatal: an un-jobbed sidecar still runs, and
    /// `stop_sidecar` still terminates it on an orderly exit. Only the
    /// crash/Task-Manager case degrades, which is what the job is there for.
    pub(crate) fn adopt(process: HANDLE) -> Result<(), String> {
        let mut guard = JOB.lock().map_err(|_| "job object lock poisoned".to_string())?;
        if guard.is_none() {
            *guard = Some(create()?);
        }
        let handle = guard.expect("just populated") as HANDLE;
        // SAFETY: both handles are owned by this process and still open.
        if unsafe { AssignProcessToJobObject(handle, process) } == 0 {
            return Err(format!(
                "could not assign the sidecar to the job object: {}",
                std::io::Error::last_os_error()
            ));
        }
        Ok(())
    }

    /// Open a process by pid with just the rights `adopt` needs.
    ///
    /// The release build spawns through tauri-plugin-shell, which hands back a
    /// pid rather than a handle. Dev holds the handle already, so this is only
    /// compiled for the release build that needs it.
    #[cfg(not(debug_assertions))]
    pub(crate) fn open_for_adopt(pid: u32) -> Result<HANDLE, String> {
        // SAFETY: a failed open returns null, which is checked.
        let handle = unsafe { OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid) };
        if handle.is_null() {
            return Err(format!(
                "could not open sidecar process {pid}: {}",
                std::io::Error::last_os_error()
            ));
        }
        Ok(handle)
    }

    /// Terminate every process in the job — the orderly shutdown path.
    pub(crate) fn terminate_all() {
        if let Ok(guard) = JOB.lock() {
            if let Some(handle) = *guard {
                // SAFETY: the handle is open for the lifetime of the process.
                unsafe { TerminateJobObject(handle as HANDLE, 0) };
            }
        }
    }
}

/// SS-089: which interpreter runs the dev sidecar.
///
/// The old code looked for `.venv/bin/python`, which exists only on unix, and
/// fell back to `python3`. On Windows that resolves to the App Execution Alias
/// in `%LOCALAPPDATA%\Microsoft\WindowsApps`, a stub that opens the Microsoft
/// Store instead of running anything, so the sidecar never started and the only
/// symptom was the health probe timing out 30 s later.
#[cfg(debug_assertions)]
struct DevPython {
    program: PathBuf,
    leading_args: &'static [&'static str],
}

/// Reject the Microsoft Store aliases: they are zero-length reparse points that
/// launch the Store, and they report as ordinary files.
#[cfg(all(debug_assertions, target_os = "windows"))]
fn is_store_alias(path: &std::path::Path) -> bool {
    path.to_string_lossy()
        .to_ascii_lowercase()
        .contains("\\microsoft\\windowsapps\\")
}

#[cfg(all(debug_assertions, not(target_os = "windows")))]
fn is_store_alias(_path: &std::path::Path) -> bool {
    false
}

#[cfg(debug_assertions)]
fn find_on_path(names: &[&str]) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    std::env::split_paths(&path).find_map(|dir| {
        names
            .iter()
            .map(|name| dir.join(name))
            .find(|candidate| candidate.is_file() && !is_store_alias(candidate))
    })
}

#[cfg(debug_assertions)]
fn venv_python(repo_root: &std::path::Path) -> PathBuf {
    if cfg!(target_os = "windows") {
        repo_root.join(".venv").join("Scripts").join("python.exe")
    } else {
        repo_root.join(".venv").join("bin").join("python")
    }
}

#[cfg(debug_assertions)]
fn resolve_dev_python(repo_root: &std::path::Path) -> Result<DevPython, String> {
    let venv = venv_python(repo_root);
    if venv.is_file() {
        return Ok(DevPython { program: venv, leading_args: &[] });
    }

    #[cfg(target_os = "windows")]
    {
        if let Some(program) = find_on_path(&["python.exe"]) {
            return Ok(DevPython { program, leading_args: &[] });
        }
        // The py launcher is not a Store alias and can select an interpreter.
        if let Some(program) = find_on_path(&["py.exe"]) {
            return Ok(DevPython { program, leading_args: &["-3"] });
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Some(program) = find_on_path(&["python3", "python"]) {
            return Ok(DevPython { program, leading_args: &[] });
        }
    }

    // Fail here, naming the path we wanted, rather than spawning something that
    // cannot work and letting the health probe time out after 30 s.
    let mut message = format!(
        "no usable Python for the dev sidecar. Expected a virtualenv at {}. \
         Create it with `python -m venv .venv` in the repository root, then \
         `pip install -r python-sidecar/requirements.txt`.",
        venv.display()
    );
    if cfg!(target_os = "windows") {
        message.push_str(
            " Interpreters under \\Microsoft\\WindowsApps are ignored on purpose: \
             they are Store stubs that do not run Python.",
        );
    }
    Err(message)
}

#[cfg(all(debug_assertions, target_os = "linux"))]
fn clear_stale_dev_sidecar(sidecar_dir: &std::path::Path) -> Result<(), String> {
    use nix::sys::signal::{kill, Signal};
    use nix::unistd::Pid;

    let port_available = || std::net::TcpListener::bind(("127.0.0.1", 8000)).is_ok();
    if port_available() { return Ok(()); }

    let expected_dir = std::fs::canonicalize(sidecar_dir)
        .map_err(|error| format!("failed to identify sidecar directory: {error}"))?;
    let output = std::process::Command::new("fuser")
        .arg("8000/tcp")
        .output()
        .map_err(|error| format!("port 8000 is occupied and its owner could not be identified: {error}"))?;
    let owners = String::from_utf8_lossy(&output.stdout);
    let mut stale_pids = Vec::new();
    for pid in owners.split_whitespace().filter_map(|value| value.parse::<i32>().ok()) {
        let cwd = std::fs::read_link(format!("/proc/{pid}/cwd")).ok();
        let command = std::fs::read(format!("/proc/{pid}/cmdline")).ok();
        let runs_main = command.as_deref().is_some_and(|bytes| {
            bytes.split(|byte| *byte == 0).any(|argument| argument == b"main.py")
        });
        if cwd.as_deref() == Some(expected_dir.as_path()) && runs_main {
            stale_pids.push(pid);
        }
    }
    if stale_pids.is_empty() {
        return Err("port 8000 is occupied by another service; SermonSync will not stop it".to_string());
    }
    for pid in &stale_pids {
        let _ = kill(Pid::from_raw(*pid), Signal::SIGTERM);
    }
    for _ in 0..20 {
        if port_available() { return Ok(()); }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    for pid in &stale_pids {
        let _ = kill(Pid::from_raw(*pid), Signal::SIGKILL);
    }
    for _ in 0..10 {
        if port_available() { return Ok(()); }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    Err("the stale SermonSync sidecar did not release port 8000".to_string())
}

/// SS-089: the Windows half of stale-sidecar recovery.
///
/// This used to be a bare `Ok(())` everywhere but Linux, so a sidecar that had
/// been orphaned — which, before the job object above, was every time the app
/// closed — was never cleared, and the next launch sat behind an occupied port
/// until the health probe gave up.
///
/// The rule is the same as the Linux arm's: only ever kill something we can
/// positively identify as our own sidecar, and otherwise report who holds the
/// port and leave it alone. "Our own" means this checkout's dev sidecar and
/// nothing else — an installed SermonSync holding the port is reported, not
/// killed, because the person is presumably running it on purpose.
#[cfg(all(debug_assertions, target_os = "windows"))]
fn clear_stale_dev_sidecar(sidecar_dir: &std::path::Path) -> Result<(), String> {
    let port_available = || std::net::TcpListener::bind(("127.0.0.1", 8000)).is_ok();
    if port_available() {
        return Ok(());
    }

    let repo_root = sidecar_dir.parent().unwrap_or(sidecar_dir);
    // Canonicalize: CARGO_MANIFEST_DIR leaves a `src-tauri\..` in the middle of
    // the path, so the literal string differs from the one a sidecar started by
    // hand reports, for the very same tree. canonicalize also prefixes `\\?\`,
    // which no command line contains, so strip it before comparing.
    let root_marker = std::fs::canonicalize(repo_root)
        .unwrap_or_else(|_| repo_root.to_path_buf())
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .to_ascii_lowercase();

    let mut unowned: Vec<String> = Vec::new();
    let mut ours: Vec<u32> = Vec::new();

    for pid in listeners_on_port_8000()? {
        let (exe, command) = match describe_process(pid) {
            Some(described) => described,
            // A pid we cannot describe is a pid we must not kill.
            None => {
                unowned.push(format!("pid {pid} (details unavailable)"));
                continue;
            }
        };
        // Identify by command line, not by image path. A virtualenv's
        // python.exe re-execs, so the process that ends up holding the port
        // reports the *base* interpreter — e.g.
        //   ExecutablePath  C:\...\Programs\Python\Python313\python.exe
        //   CommandLine     "C:\...\<repo>\.venv\Scripts\python.exe" main.py
        // Comparing the image path therefore never matches our own sidecar, and
        // an earlier cut of this function refused to clear a stale sidecar that
        // was plainly ours. The command line keeps the path we launched.
        //
        // Both halves are required, which is what keeps `python -m http.server
        // 8000` — run from this very virtualenv, so it matches the path half —
        // off the kill list.
        let command_lower = command.to_ascii_lowercase();
        let is_dev_sidecar =
            command_lower.contains("main.py") && command_lower.contains(&root_marker);
        if is_dev_sidecar {
            ours.push(pid);
        } else {
            // Report the command line: the image path alone is the misleading
            // base interpreter above, which tells the reader nothing useful.
            let who = if command.is_empty() { exe } else { command };
            unowned.push(format!("{who} (pid {pid})"));
        }
    }

    if ours.is_empty() {
        let who = if unowned.is_empty() {
            "an unidentified process".to_string()
        } else {
            unowned.join(", ")
        };
        return Err(format!(
            "port 8000 is in use by {who}; SermonSync will not stop it. \
             Close it, or free the port, and start the app again."
        ));
    }

    for pid in &ours {
        // /T takes the children with it: the sidecar is a tree, not a process.
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output();
    }
    for _ in 0..30 {
        if port_available() {
            return Ok(());
        }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    Err("the stale SermonSync sidecar did not release port 8000".to_string())
}

/// pids with a local address on port 8000, from `netstat -ano`.
///
/// The LISTENING column is localised, so this matches on the address columns
/// instead: a listening socket has no peer, which every locale spells the same.
#[cfg(all(debug_assertions, target_os = "windows"))]
fn listeners_on_port_8000() -> Result<Vec<u32>, String> {
    let output = std::process::Command::new("netstat")
        .args(["-ano", "-p", "tcp"])
        .output()
        .map_err(|error| {
            format!("port 8000 is occupied and its owner could not be identified: {error}")
        })?;
    let text = String::from_utf8_lossy(&output.stdout);
    let mut pids = Vec::new();
    for line in text.lines() {
        let fields: Vec<&str> = line.split_whitespace().collect();
        let [protocol, local, peer, .., pid] = fields.as_slice() else {
            continue;
        };
        if !protocol.eq_ignore_ascii_case("tcp") {
            continue;
        }
        if !local.ends_with(":8000") {
            continue;
        }
        if !(peer.ends_with(":0") || *peer == "*:*") {
            continue; // an established connection, not the listener
        }
        if let Ok(pid) = pid.parse::<u32>() {
            if pid != 0 && !pids.contains(&pid) {
                pids.push(pid);
            }
        }
    }
    Ok(pids)
}

/// A process's image path and full command line, or None if it cannot be read.
///
/// The command line is the part that matters and there is no Win32 call for
/// another process's, short of reading its PEB; CIM is the supported route.
/// This only runs when port 8000 is already occupied, so the cost of starting
/// PowerShell is paid on the rare path, never on a normal launch.
#[cfg(all(debug_assertions, target_os = "windows"))]
fn describe_process(pid: u32) -> Option<(String, String)> {
    let script = format!(
        "$ErrorActionPreference='SilentlyContinue';\
         $p = Get-CimInstance Win32_Process -Filter 'ProcessId={pid}';\
         if ($null -eq $p) {{ exit 1 }};\
         Write-Output $p.ExecutablePath; Write-Output '<<<SPLIT>>>'; Write-Output $p.CommandLine"
    );
    let output = std::process::Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&output.stdout);
    let (exe, command) = text.split_once("<<<SPLIT>>>")?;
    let exe = exe.trim();
    if exe.is_empty() {
        return None;
    }
    Some((exe.to_string(), command.trim().to_string()))
}

#[cfg(all(debug_assertions, not(any(target_os = "linux", target_os = "windows"))))]
fn clear_stale_dev_sidecar(_sidecar_dir: &std::path::Path) -> Result<(), String> {
    Ok(())
}

#[cfg(debug_assertions)]
pub(crate) fn stop_sidecar(state: &SidecarState) {
    if let Ok(mut child) = state.0.lock() {
        if let Some(child) = child.take() {
            // Child::kill() is unreliable here: on Ctrl+C the parent can exit
            // before the SIGKILL lands / the zombie is reaped, orphaning
            // uvicorn on port 8000. Send the SIGKILL directly by PID instead.
            #[cfg(unix)]
            {
                use nix::sys::signal::{Signal, kill};
                use nix::unistd::Pid;
                let _ = kill(Pid::from_raw(child.id() as i32), Signal::SIGKILL);
            }
            #[cfg(not(unix))]
            {
                // SS-089: kill the job, not the process. child.kill() is a
                // TerminateProcess on the direct child only, so uvicorn kept
                // port 8000 and the next launch had nowhere to bind.
                #[cfg(target_os = "windows")]
                job::terminate_all();
                // In a debug build SidecarChild is std::process::Child, whose
                // kill() takes &mut self — unlike the release build's
                // CommandChild::kill(self). The unix arm above never calls it,
                // so this is the only place that needs a mutable binding, and
                // rebinding here rather than on the `if let` keeps unix free of
                // an unused_mut warning. Still called, so a sidecar that never
                // made it into the job is stopped too.
                let mut child = child;
                let _ = child.kill();
            }
        }
    }
}

#[cfg(not(debug_assertions))]
pub(crate) fn stop_sidecar(state: &SidecarState) {
    if let Ok(mut child) = state.0.lock() {
        if let Some(child) = child.take() {
            // SS-089: as in the debug build — CommandChild::kill() terminates
            // the one process it spawned, which is not the whole sidecar.
            #[cfg(target_os = "windows")]
            job::terminate_all();
            let _ = child.kill();
        }
    }
}

/// Background health probe — poll /health until the sidecar is responsive
/// or we time out (60 × 500 ms = 30 s). This runs alongside the raw
/// stdout/stderr forwarding above; the two are complementary: this confirms
/// the HTTP server actually bound its port, while the log forwarding shows
/// *why* it didn't if it never does.
fn spawn_health_probe(app_handle: tauri::AppHandle) {
    tauri::async_runtime::spawn(async move {
        for attempt in 1u8..=60 {
            tokio::time::sleep(std::time::Duration::from_millis(500)).await;
            if let Ok(resp) = reqwest::get("http://127.0.0.1:8000/health").await {
                if resp.status().is_success() {
                    println!("[sidecar] health ok (attempt {attempt})");
                    // The HTTP log endpoint is authoritative after startup.
                    // Stop broadcasting every process line to webview event
                    // callbacks, which may belong to a pre-reload context.
                    FORWARD_SIDECAR_STARTUP_LOGS.store(false, Ordering::Relaxed);
                    return;
                }
            }
        }
        eprintln!(
            "[sidecar] did not respond within 30 s — \
             if running in dev mode, start it manually: \
             cd python-sidecar && python main.py"
        );
        let _ = app_handle.emit(
            SIDECAR_SPAWN_ERROR_EVENT,
            SidecarSpawnErrorPayload {
                message: "Sidecar did not respond within 30s".to_string(),
            },
        );
    });
}

/// Launches the Python sidecar and wires its output, exit and health reporting.
pub(crate) fn spawn_sidecar(
    app: &mut tauri::App,
    video_cache_dir: &str,
    managed_video_dir: &str,
    managed_audio_dir: &str,
) -> Result<(), Box<dyn std::error::Error>> {
    // SS-066: read whisper.model from the sidecar config file and pass
    // it as WHISPER_MODEL env so the sidecar knows which model to load
    // before it can reach its own settings DB.
    #[cfg(debug_assertions)]
    let whisper_model = {
        let config_path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../python-sidecar/data/whisper_config.json");
        std::fs::read_to_string(&config_path)
            .ok()
            .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
            .and_then(|v| v.get("model").and_then(|m| m.as_str()).map(str::to_owned))
    };

    #[cfg(debug_assertions)]
    let sidecar_result = {
        let sidecar_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../python-sidecar");
        let repo_root = sidecar_dir.parent().unwrap_or(&sidecar_dir).to_path_buf();
        clear_stale_dev_sidecar(&sidecar_dir)
            .and_then(|()| resolve_dev_python(&repo_root))
            .and_then(|python| {
                let mut cmd = std::process::Command::new(&python.program);
                cmd.args(python.leading_args)
                    .arg("main.py")
                    .env("SERMONSYNC_VIDEO_CACHE_DIR", video_cache_dir)
                    .env("SERMONSYNC_MANAGED_VIDEO_DIR", managed_video_dir)
                    .env("SERMONSYNC_MANAGED_AUDIO_DIR", managed_audio_dir)
                    .current_dir(&sidecar_dir)
                    .stdout(Stdio::piped())
                    .stderr(Stdio::piped());
                if let Some(ref model) = whisper_model {
                    cmd.env("WHISPER_MODEL", model);
                }
                let child = cmd.spawn().map_err(|error| {
                    format!("could not start {}: {error}", python.program.display())
                })?;
                #[cfg(target_os = "windows")]
                {
                    use std::os::windows::io::AsRawHandle;
                    // Between spawn and this call the sidecar could in principle
                    // start a child that escapes the job. It spends that window
                    // in interpreter start-up, long before it serves anything.
                    if let Err(error) = job::adopt(child.as_raw_handle() as _) {
                        eprintln!(
                            "[sidecar] {error} — the sidecar will still be stopped on an \
                             orderly exit, but not if the app is killed outright"
                        );
                    }
                }
                Ok(child)
            })
    };

    // Every platform ships the sidecar as an unpacked onedir resource (no
    // per-launch extraction).
    //
    // SS-087: macOS used to take `app.shell().sidecar("python-sidecar")`,
    // which resolves to binaries/python-sidecar-aarch64-apple-darwin — a
    // 985-byte /bin/sh dev shim that walks up the filesystem looking for the
    // repository's own python-sidecar/main.py and runs it under system
    // python3. On an installed Mac there is no repository to find, so the
    // release app could never start its sidecar at all; on a dev machine it
    // ran the source tree under macOS's Python 3.9. It also passed neither
    // SERMONSYNC_DATA_DIR nor SERMONSYNC_WHISPER_DIR, so the sidecar would
    // have tried to write app.db inside the bundle. The arm below is the one
    // Linux and Windows already use.
    #[cfg(all(not(debug_assertions), any(target_os = "linux", target_os = "macos")))]
    let sidecar_result = {
        let data_dir = app.path().app_data_dir()?.join("sidecar-data");
        let resources = app.path().resource_dir()?;
        let exe = resources.join("sidecar").join("python-sidecar");
        app.shell()
            .command(exe)
            .env("SERMONSYNC_VIDEO_CACHE_DIR", &video_cache_dir)
            .env("SERMONSYNC_MANAGED_VIDEO_DIR", &managed_video_dir)
            .env("SERMONSYNC_MANAGED_AUDIO_DIR", &managed_audio_dir)
            .env(
                "SERMONSYNC_DATA_DIR",
                data_dir.to_string_lossy().into_owned(),
            )
            .env(
                "SERMONSYNC_WHISPER_DIR",
                resources.join("whisper").to_string_lossy().into_owned(),
            )
            .spawn()
            .map_err(|error| error.to_string())
    };

    #[cfg(all(not(debug_assertions), target_os = "windows"))]
    let sidecar_result = {
        let data_dir = app.path().app_data_dir()?.join("sidecar-data");
        let resources = app.path().resource_dir()?;
        let exe = resources.join("sidecar").join("python-sidecar.exe");
        app.shell()
            .command(exe)
            .env("SERMONSYNC_VIDEO_CACHE_DIR", &video_cache_dir)
            .env("SERMONSYNC_MANAGED_VIDEO_DIR", &managed_video_dir)
            .env("SERMONSYNC_MANAGED_AUDIO_DIR", &managed_audio_dir)
            .env(
                "SERMONSYNC_DATA_DIR",
                data_dir.to_string_lossy().into_owned(),
            )
            .env(
                "SERMONSYNC_WHISPER_DIR",
                resources.join("whisper").to_string_lossy().into_owned(),
            )
            .spawn()
            .map_err(|error| error.to_string())
    };

    // Development runs use the current Python source so audio fixes
    // are exercised immediately; release builds use the bundled sidecar.
    match sidecar_result {
        #[cfg(debug_assertions)]
        Ok(mut child) => {
            let app_handle = app.handle().clone();
            // Forward stdout/stderr line-by-line to the frontend as they
            // arrive, so a crash/traceback/missing-dependency error is
            // visible immediately instead of just a generic fetch failure.
            if let Some(stdout) = child.stdout.take() {
                let handle = app_handle.clone();
                std::thread::spawn(move || {
                    for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                        println!("[sidecar:stdout] {line}");
                        if FORWARD_SIDECAR_STARTUP_LOGS.load(Ordering::Relaxed) {
                            let _ = handle.emit(
                                SIDECAR_LOG_EVENT,
                                SidecarLogPayload { stream: "stdout", line },
                            );
                        }
                    }
                });
            }
            if let Some(stderr) = child.stderr.take() {
                let handle = app_handle.clone();
                std::thread::spawn(move || {
                    for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                        eprintln!("[sidecar:stderr] {line}");
                        if FORWARD_SIDECAR_STARTUP_LOGS.load(Ordering::Relaxed) {
                            let _ = handle.emit(
                                SIDECAR_LOG_EVENT,
                                SidecarLogPayload { stream: "stderr", line },
                            );
                        }
                    }
                });
            }

            if let Ok(mut sidecar) = app.state::<SidecarState>().0.lock() {
                *sidecar = Some(child);
            }
            println!("[sidecar] launched python-sidecar");

            // Poll for the child's exit (crash) without holding the lock
            // for the process's whole lifetime, so `stop_sidecar` can
            // still take it on app exit.
            let exit_handle = app_handle.clone();
            let state_handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                loop {
                    tokio::time::sleep(std::time::Duration::from_millis(500)).await;
                    let state = state_handle.state::<SidecarState>();
                    let status = {
                        let mut guard = match state.0.lock() {
                            Ok(guard) => guard,
                            Err(_) => break,
                        };
                        match guard.as_mut() {
                            Some(child) => {
                                let result = child.try_wait().ok().flatten();
                                if result.is_some() { guard.take(); }
                                result
                            }
                            None => break, // already stopped/taken elsewhere
                        }
                    };
                    if let Some(status) = status {
                        eprintln!("[sidecar] process exited unexpectedly: {status}");
                        let _ = exit_handle.emit(
                            SIDECAR_EXIT_EVENT,
                            SidecarExitPayload { code: status.code() },
                        );
                        break;
                    }
                }
            });

            spawn_health_probe(app.handle().clone());
        }
        #[cfg(not(debug_assertions))]
        Ok((mut rx, child)) => {
            // SS-089: put the installed app's sidecar in the kill-on-close job
            // too. tauri-plugin-shell hands back a pid rather than a handle, so
            // reopen it for the two rights the job needs.
            #[cfg(target_os = "windows")]
            {
                match job::open_for_adopt(child.pid()).and_then(job::adopt) {
                    Ok(()) => println!("[sidecar] adopted into the kill-on-close job"),
                    Err(error) => eprintln!(
                        "[sidecar] {error} — the sidecar will still be stopped on an \
                         orderly exit, but not if the app is killed outright"
                    ),
                }
            }
            let app_handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                while let Some(event) = rx.recv().await {
                    match event {
                        CommandEvent::Stdout(bytes) => {
                            let line = String::from_utf8_lossy(&bytes).trim_end().to_string();
                            println!("[sidecar:stdout] {line}");
                            if FORWARD_SIDECAR_STARTUP_LOGS.load(Ordering::Relaxed) {
                                let _ = app_handle.emit(
                                    SIDECAR_LOG_EVENT,
                                    SidecarLogPayload { stream: "stdout", line },
                                );
                            }
                        }
                        CommandEvent::Stderr(bytes) => {
                            let line = String::from_utf8_lossy(&bytes).trim_end().to_string();
                            eprintln!("[sidecar:stderr] {line}");
                            if FORWARD_SIDECAR_STARTUP_LOGS.load(Ordering::Relaxed) {
                                let _ = app_handle.emit(
                                    SIDECAR_LOG_EVENT,
                                    SidecarLogPayload { stream: "stderr", line },
                                );
                            }
                        }
                        CommandEvent::Error(message) => {
                            eprintln!("[sidecar] error: {message}");
                            let _ = app_handle.emit(
                                SIDECAR_SPAWN_ERROR_EVENT,
                                SidecarSpawnErrorPayload { message },
                            );
                        }
                        CommandEvent::Terminated(payload) => {
                            eprintln!("[sidecar] process exited unexpectedly: {payload:?}");
                            let _ = app_handle.emit(
                                SIDECAR_EXIT_EVENT,
                                SidecarExitPayload { code: payload.code },
                            );
                            break;
                        }
                        _ => {}
                    }
                }
            });

            if let Ok(mut sidecar) = app.state::<SidecarState>().0.lock() {
                *sidecar = Some(child);
            }
            println!("[sidecar] launched python-sidecar");
            spawn_health_probe(app.handle().clone());
        }
        Err(e) => {
            eprintln!("[sidecar] could not start: {e}");
            let _ = app.handle().emit(
                SIDECAR_SPAWN_ERROR_EVENT,
                SidecarSpawnErrorPayload { message: e },
            );
        }
    }
    Ok(())
}
