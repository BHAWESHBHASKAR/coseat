//! `coseat-teach`: the tools the agent teaches with (point_at, clear, remember, forget, memories).
//!
//! The agent starts `coseat teach-mcp` as an MCP stdio server; it relays each call over an
//! owner-only Unix socket to the running app, which draws and remembers.

use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::Arc;
use std::sync::mpsc::Sender;

use anyhow::{Result, anyhow};
use serde_json::{Value, json};

use crate::memory::Memory;
use crate::paths::socket_path;
use crate::ui::Ui;

/// True when another coseat already answers on the socket.
pub fn running() -> bool {
    UnixStream::connect(socket_path()).is_ok()
}

/// Serve tool calls from `teach-mcp` processes, in the app.
/// `control` lines (the same commands as stdin) go to `commands`.
pub fn serve(ui: Ui, memory: Arc<Memory>, commands: Sender<String>) -> Result<()> {
    let path = socket_path();
    let _ = std::fs::remove_file(&path);
    let listener = UnixListener::bind(&path)?;
    std::thread::Builder::new().name("coseat-teach".into()).spawn(move || {
        for conn in listener.incoming().flatten() {
            let (ui, memory, commands) = (ui.clone(), memory.clone(), commands.clone());
            std::thread::spawn(move || {
                let mut reader = BufReader::new(&conn);
                let mut line = String::new();
                while reader.read_line(&mut line).map(|n| n > 0).unwrap_or(false) {
                    let reply = match serde_json::from_str::<Value>(&line) {
                        Ok(req) if req["tool"] == "control" => match req["args"]["line"].as_str() {
                            Some(l) if commands.send(l.to_string()).is_ok() => json!({ "text": "ok" }),
                            _ => json!({ "error": "no command" }),
                        },
                        Ok(req) => match handle(&ui, &memory, req["tool"].as_str().unwrap_or(""), &req["args"]) {
                            Ok(text) => json!({ "text": text }),
                            Err(e) => json!({ "error": format!("{e:#}") }),
                        },
                        Err(e) => json!({ "error": e.to_string() }),
                    };
                    if writeln!(&conn, "{reply}").is_err() {
                        break;
                    }
                    line.clear();
                }
            });
        }
    })?;
    Ok(())
}

fn num(v: &Value, key: &str) -> Option<f32> {
    v[key].as_f64().map(|n| n as f32)
}

fn handle(ui: &Ui, memory: &Memory, tool: &str, args: &Value) -> Result<String> {
    eprintln!("coseat: {tool} {args}");
    match tool {
        "point_at" => {
            let (x, y) = (num(args, "x").ok_or_else(|| anyhow!("x is required"))?, num(args, "y").ok_or_else(|| anyhow!("y is required"))?);
            let (w, h) = (num(args, "width").unwrap_or(0.0), num(args, "height").unwrap_or(0.0));
            // A bare point gets a small ring centred on it.
            let (x, y, w, h) = if w <= 0.0 || h <= 0.0 { (x - 20.0, y - 20.0, 40.0, 40.0) } else { (x, y, w, h) };
            let label: String = args["label"].as_str().unwrap_or("").chars().take(40).collect();
            ui.point(x, y, w, h, label);
            Ok(format!("Circled {w}x{h} at {x},{y} on the user's screen."))
        }
        "clear" => {
            ui.clear_pointer();
            Ok("Cleared.".into())
        }
        "remember" => {
            let fact = args["fact"].as_str().unwrap_or("").trim();
            if fact.is_empty() {
                return Err(anyhow!("fact is required"));
            }
            Ok(format!("Remembered as #{}.", memory.add(fact)?))
        }
        "forget" => {
            let id = args["id"].as_i64().ok_or_else(|| anyhow!("id is required"))?;
            Ok(if memory.forget(id)? { format!("Forgot #{id}.") } else { format!("No memory #{id}.") })
        }
        "memories" => {
            let b = memory.brief();
            Ok(if b.is_empty() { "Nothing remembered yet.".into() } else { b })
        }
        other => Err(anyhow!("unknown tool {other}")),
    }
}

fn tools() -> Value {
    json!([
        {
            "name": "point_at",
            "description": "Circle something on the user's screen so they know where to look. Pass the element's frame from coseat see: the @x,y,w,h numbers, in screen points. label is 2 to 4 words shown above it, such as \"Click Share\". Replaces the previous circle.",
            "inputSchema": {"type": "object", "properties": {
                "x": {"type": "number"}, "y": {"type": "number"},
                "width": {"type": "number"}, "height": {"type": "number"},
                "label": {"type": "string"}
            }, "required": ["x", "y"]}
        },
        {"name": "clear", "description": "Remove the circle from the screen.", "inputSchema": {"type": "object", "properties": {}}},
        {
            "name": "remember",
            "description": "Save a lasting fact about the user for future conversations: their name, skill level, the apps they use, their goals, how they like to learn. Never passwords, keys or other secrets.",
            "inputSchema": {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}
        },
        {
            "name": "forget",
            "description": "Delete a remembered fact by its number, when it is wrong or the user asks.",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}
        },
        {"name": "memories", "description": "List everything remembered about the user, with numbers.", "inputSchema": {"type": "object", "properties": {}}}
    ])
}

/// `coseat teach-mcp`: the MCP stdio server the agent runs.
pub fn run_stdio() -> Result<()> {
    let stdin = std::io::stdin();
    let mut out = std::io::stdout().lock();
    let mut app: Option<BufReader<UnixStream>> = None;
    for line in stdin.lock().lines() {
        let line = line?;
        let Ok(msg) = serde_json::from_str::<Value>(&line) else { continue };
        let Some(id) = msg.get("id").cloned() else { continue };
        let params = &msg["params"];
        let reply = match msg["method"].as_str().unwrap_or("") {
            "initialize" => json!({"result": {
                "protocolVersion": params["protocolVersion"].as_str().unwrap_or("2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "coseat-teach", "version": env!("CARGO_PKG_VERSION")}
            }}),
            "ping" => json!({"result": {}}),
            "tools/list" => json!({"result": {"tools": tools()}}),
            "tools/call" => {
                // Only the listed tools: never `control`, which drives the app.
                let name = params["name"].as_str().unwrap_or("");
                let listed = tools().as_array().is_some_and(|t| t.iter().any(|t| t["name"] == name));
                let result = if listed { relay(&mut app, name, &params["arguments"]) } else { Err(anyhow!("unknown tool {name}")) };
                let (text, is_error) = match result {
                    Ok(t) => (t, false),
                    Err(e) => {
                        app = None;
                        (format!("{e:#}"), true)
                    }
                };
                json!({"result": {"content": [{"type": "text", "text": text}], "isError": is_error}})
            }
            m => json!({"error": {"code": -32601, "message": format!("unknown method {m}")}}),
        };
        let mut reply = reply;
        reply["jsonrpc"] = json!("2.0");
        reply["id"] = id;
        writeln!(out, "{reply}")?;
        out.flush()?;
    }
    Ok(())
}

/// `coseat ctl <command>`: send one command line to the running app.
pub fn control(line: &str) -> Result<()> {
    let mut app = None;
    relay(&mut app, "control", &json!({ "line": line })).map(|_| ())
}

fn relay(app: &mut Option<BufReader<UnixStream>>, tool: &str, args: &Value) -> Result<String> {
    if app.is_none() {
        let s = UnixStream::connect(socket_path()).map_err(|_| anyhow!("The coseat app is not running."))?;
        *app = Some(BufReader::new(s));
    }
    let conn = app.as_mut().expect("connected");
    writeln!(conn.get_mut(), "{}", json!({"tool": tool, "args": args}))?;
    let mut line = String::new();
    conn.read_line(&mut line)?;
    let v: Value = serde_json::from_str(&line)?;
    match v["error"].as_str() {
        Some(e) => Err(anyhow!("{e}")),
        None => Ok(v["text"].as_str().unwrap_or("").to_string()),
    }
}
