//! One private repository service per tab. Only the dispatcher owns the child
//! and the in-flight requests; the UI never waits on a pipe or a process.
use crate::inspector::Patch;
use crate::model::{Draft, File, Review, SearchPage, Snapshot};
use rune::Waker;
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    env,
    io::{BufRead, BufReader, Read, Write},
    path::Path,
    process::{Child, Command, Stdio},
    sync::mpsc,
    thread,
    time::Duration,
};

#[derive(Clone, Debug, Serialize)]
#[serde(tag = "op", rename_all = "lowercase")]
pub enum Request {
    Open {
        path: String,
        limit: usize,
        revset: String,
        pin: Option<String>,
    },
    Poll {
        snapshot: bool,
    },
    Search {
        revset: String,
        text: String,
        keep: Option<String>,
    },
    Query {
        kind: String,
        id: String,
        limit: usize,
        text: String,
    },
    External {
        kind: String,
        id: String,
        destination: String,
        files: Vec<String>,
    },
    Files {
        id: String,
    },
    Diff {
        id: String,
        files: Vec<String>,
        conflicts: bool,
    },
    Prepare(Box<Draft>),
    Apply {
        token: u64,
    },
    Cancel,
    Stop,
    DismissSearch,
}

#[derive(Debug)]
pub enum Response {
    Open(Snapshot),
    Poll(String),
    Search(SearchPage),
    Files(Vec<File>),
    Diff(Patch),
    Prepare(Review),
    Apply(Option<String>),
    Query(serde_json::Value),
    External,
    Cancel,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Message<'a> {
    request_id: u64,
    #[serde(flatten)]
    request: &'a Request,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Envelope {
    request_id: u64,
    result: Option<serde_json::Value>,
    error: Option<String>,
}

impl Envelope {
    fn decode(self, request: &Request) -> Result<Response, String> {
        if let Some(error) = self.error {
            return Err(error);
        }
        let value = self.result.ok_or("Missing repository result")?;
        use serde_json::from_value;
        match request {
            Request::Open { .. } => from_value(value).map(Response::Open),
            Request::Poll { .. } => from_value(value).map(Response::Poll),
            Request::Search { .. } => from_value(value).map(Response::Search),
            Request::Files { .. } => from_value(value).map(Response::Files),
            Request::Diff { .. } => from_value(value).map(Patch::parse).map(Response::Diff),
            Request::Prepare(_) => from_value(value).map(Response::Prepare),
            Request::Apply { .. } if value == true => Ok(Response::Apply(None)),
            Request::Apply { .. } if value.is_string() => from_value(value).map(Response::Apply),
            Request::Query { .. } => Ok(Response::Query(value)),
            Request::External { .. } if value == true => Ok(Response::External),
            Request::Cancel | Request::Stop | Request::DismissSearch if value == true => {
                Ok(Response::Cancel)
            }
            _ => return Err("Repository service did not confirm the operation".into()),
        }
        .map_err(|e| format!("Invalid repository result: {e}"))
    }
}

fn service_command(dir: &Path) -> Result<Command, String> {
    let service = dir.join(format!("jj-evolved-repository{}", env::consts::EXE_SUFFIX));
    if service.is_file() {
        return Ok(Command::new(service));
    }
    // A broken installation must not run Bun against a path from the build
    // machine. Allow source builds (including cargo run --release) only.
    let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
    let script = manifest.join("bridge.ts");
    let development = cfg!(debug_assertions)
        || dir.starts_with(manifest.join("target/release"))
        || env::var_os("CARGO_MANIFEST_DIR").as_deref() == Some(manifest.as_os_str());
    let bundled_jj = dir.join(format!("jj{}", env::consts::EXE_SUFFIX));
    if development && !bundled_jj.is_file() && script.is_file() {
        let mut bun = Command::new("bun");
        bun.arg(script);
        return Ok(bun);
    }
    Err(format!(
        "Missing repository service at {}. Reinstall JJ Evolved or extract the complete package.",
        service.display()
    ))
}

fn spawn() -> Result<Child, String> {
    let exe = env::current_exe().map_err(|e| e.to_string())?;
    let dir = exe
        .parent()
        .ok_or("Cannot locate the application directory")?;
    let mut command = service_command(dir)?;

    // The packaged service and jj live beside the desktop executable.
    let mut paths = vec![dir.to_owned()];
    if let Some(path) = env::var_os("PATH") {
        paths.extend(env::split_paths(&path));
    }
    #[cfg(target_os = "macos")]
    {
        // Finder omits common development install locations.
        paths.push("/opt/homebrew/bin".into());
        paths.push("/usr/local/bin".into());
        if let Some(home) = env::home_dir() {
            paths.push(home.join(".cargo/bin"));
            paths.push(home.join(".bun/bin"));
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    command
        .env("PATH", env::join_paths(paths).map_err(|e| e.to_string())?)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| {
            format!(
                "Cannot start the repository service ({}): {e}",
                command.get_program().to_string_lossy()
            )
        })
}

// Drain continuously so even a large crash report can't block the service.
// Keep only its tail; stderr need not contain newlines or valid UTF-8.
fn stderr_tail(mut input: impl Read) -> String {
    let mut tail = Vec::new();
    let mut chunk = [0; 4096];
    while let Ok(n) = input.read(&mut chunk) {
        if n == 0 {
            break;
        }
        tail.extend_from_slice(&chunk[..n]);
        tail.drain(..tail.len().saturating_sub(chunk.len()));
    }
    String::from_utf8_lossy(&tail).trim().to_owned()
}

type Reply = (u64, Request, Result<Response, String>);

enum Event {
    Submit(u64, Request),
    // The first ticket of a process identifies both its pipe threads. Late
    // errors from a previous process must not tear down its replacement.
    Output(u64, Result<Envelope, String>),
    Close,
}

struct Service {
    generation: u64,
    child: Child,
    diagnostics: mpsc::Receiver<String>,
    writer: mpsc::Sender<Vec<u8>>,
    pending: BTreeMap<u64, Request>,
}

impl Service {
    fn connect(mut child: Child, generation: u64, events: &mpsc::Sender<Event>) -> Self {
        let mut stdin = child.stdin.take().unwrap();
        let stdout = child.stdout.take().unwrap();
        let stderr = child.stderr.take().unwrap();
        let (errors, diagnostics) = mpsc::channel();
        thread::spawn(move || {
            let _ = errors.send(stderr_tail(stderr));
        });
        let (writer, messages) = mpsc::channel::<Vec<u8>>();
        let failures = events.clone();
        thread::spawn(move || {
            for bytes in messages {
                if let Err(e) = stdin.write_all(&bytes) {
                    let _ = failures.send(Event::Output(generation, Err(e.to_string())));
                    break;
                }
            }
        });
        let events = events.clone();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let reply = line.map_err(|e| e.to_string()).and_then(|line| {
                    serde_json::from_str(&line)
                        .map_err(|e| format!("Invalid repository reply: {e}"))
                });
                let failed = reply.is_err();
                if events.send(Event::Output(generation, reply)).is_err() || failed {
                    return;
                }
            }
            let _ = events.send(Event::Output(
                generation,
                Err("Unexpected end of output".into()),
            ));
        });
        Self {
            generation,
            child,
            diagnostics,
            writer,
            pending: BTreeMap::new(),
        }
    }

    fn submit(&mut self, ticket: u64, request: Request) -> Result<(), String> {
        self.pending.insert(ticket, request);
        let message = Message {
            request_id: ticket,
            request: &self.pending[&ticket],
        };
        let mut bytes = serde_json::to_vec(&message).map_err(|e| e.to_string())?;
        bytes.push(b'\n');
        self.writer.send(bytes).map_err(|_| "Input closed".into())
    }

    fn receive(&mut self, reply: Envelope) -> Result<Reply, String> {
        let ticket = reply.request_id;
        let request = self
            .pending
            .remove(&ticket)
            .ok_or_else(|| format!("Unknown request ID {ticket}"))?;
        let result = reply.decode(&request);
        Ok((ticket, request, result))
    }

    fn close(mut self) -> String {
        // Even on a protocol failure, give the service EOF to stop editors
        // and Git before reaping it. Allow for taskkill's 3s Windows timeout.
        drop(self.writer);
        for _ in 0..200 {
            if !matches!(self.child.try_wait(), Ok(None)) {
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        if matches!(self.child.try_wait(), Ok(None)) {
            let _ = self.child.kill();
        }
        let status = match self.child.wait() {
            Ok(status) => status.to_string(),
            Err(e) => e.to_string(),
        };
        // An inherited stderr handle must not keep the dispatcher waiting.
        match self.diagnostics.recv_timeout(Duration::from_millis(100)) {
            Ok(tail) if !tail.is_empty() => format!("{status}\n{tail}"),
            _ => status,
        }
    }
}

pub struct Worker {
    send: mpsc::Sender<Event>,
    recv: mpsc::Receiver<Reply>,
    ticket: u64,
}

impl Worker {
    pub fn start(wake: Waker) -> Self {
        let (send, input) = mpsc::channel();
        let (output, recv) = mpsc::channel();
        let events = send.clone();
        thread::spawn(move || {
            let respond = |reply| {
                if output.send(reply).is_ok() {
                    wake();
                }
            };
            let mut service: Option<Service> = None;
            let mut stopped: Option<String> = None;
            for event in input {
                let failure = match event {
                    Event::Close => break,
                    Event::Submit(ticket, request) => {
                        if service.is_none() {
                            if !matches!(request, Request::Open { .. })
                                && let Some(error) = &stopped
                            {
                                respond((ticket, request, Err(error.clone())));
                                continue;
                            }
                            match spawn() {
                                Ok(child) => {
                                    stopped = None;
                                    service = Some(Service::connect(child, ticket, &events));
                                }
                                Err(error) => {
                                    stopped = Some(error.clone());
                                    respond((ticket, request, Err(error)));
                                    continue;
                                }
                            }
                        }
                        service.as_mut().unwrap().submit(ticket, request)
                    }
                    Event::Output(generation, reply) => {
                        let Some(active) = service.as_mut().filter(|s| s.generation == generation)
                        else {
                            continue;
                        };
                        reply.and_then(|reply| active.receive(reply)).map(respond)
                    }
                };
                if let Err(error) = failure {
                    // A write may already have taken effect. Fail every ticket
                    // exactly once; never replay requests against a new child.
                    let mut dead = service.take().unwrap();
                    let pending = std::mem::take(&mut dead.pending);
                    let details = dead.close();
                    let message = format!(
                        "Repository service stopped: {error}. Refresh the repository.\n{details}"
                    );
                    for (ticket, request) in pending {
                        respond((ticket, request, Err(message.clone())));
                    }
                    stopped = Some(message);
                }
            }
            if let Some(active) = service {
                active.close();
            }
        });
        Self {
            send,
            recv,
            ticket: 0,
        }
    }

    pub fn send(&mut self, request: Request) -> u64 {
        self.ticket += 1;
        self.send
            .send(Event::Submit(self.ticket, request))
            .expect("repository worker stopped");
        self.ticket
    }

    pub fn next(&mut self) -> Option<Reply> {
        self.recv.try_recv().ok()
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.send.send(Event::Close);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn incomplete_package_does_not_fall_back_to_developers_bun() {
        let dir = env::temp_dir().join(format!("jj-evolved-package-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let suffix = env::consts::EXE_SUFFIX;
        std::fs::write(dir.join(format!("jj{suffix}")), []).unwrap();
        let missing = service_command(&dir).unwrap_err();
        let exe = dir.join(format!("jj-evolved-repository{suffix}"));
        std::fs::write(&exe, []).unwrap();
        let command = service_command(&dir).unwrap();
        std::fs::remove_dir_all(dir).unwrap();
        assert!(missing.contains("Reinstall"));
        assert_eq!(command.get_program(), exe.as_os_str());
    }

    #[cfg(unix)]
    #[test]
    fn malformed_reply_still_sends_eof_and_collects_bounded_crash_diagnostics() {
        let child = Command::new("/bin/sh")
            .args([
                "-c",
                "printf '%131072s' x >&2; echo invalid; read -r line || echo 'saw EOF' >&2; exit 17",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let (events, input) = mpsc::channel();
        let service = Service::connect(child, 1, &events);
        let failure = input.recv_timeout(Duration::from_secs(3));
        let details = service.close();
        assert!(matches!(failure, Ok(Event::Output(1, Err(_)))));
        assert!(details.contains("17"));
        assert!(details.ends_with("saw EOF"));
        assert!(details.len() < 4200);
    }
}
