use std::path::PathBuf;
use std::sync::{atomic::{AtomicBool, Ordering}, Mutex};
use std::time::Duration;
#[cfg(not(debug_assertions))]
use std::time::Instant;
use tauri::{Manager, RunEvent};
use tauri_plugin_shell::process::CommandChild;
#[cfg(not(debug_assertions))]
use tauri_plugin_shell::{process::CommandEvent, ShellExt};

#[cfg(any(not(debug_assertions), test))]
const MANIFESTO_ENV_LOCKS: [(&str, &str); 5] = [
    ("PRUMO_EXIT_ON_STDIN_EOF", "1"),
    ("PRUMO_SEED", "42"),
    ("PYTHONHASHSEED", "42"),
    ("PRUMO_FAIL_CLOSED", "true"),
    ("PRUMO_ORDERS_ENABLED", "false"),
];

struct EngineSupervisor {
    child: Mutex<Option<CommandChild>>,
    stopping: AtomicBool,
}

/// Mesmo diretório de dados do serviço Python (`PRUMO_DATA_DIR` tem prioridade).
fn data_root() -> Result<PathBuf, String> {
    if let Ok(custom) = std::env::var("PRUMO_DATA_DIR") {
        if !custom.trim().is_empty() { return Ok(PathBuf::from(custom)); }
    }
    if let Ok(base) = std::env::var("LOCALAPPDATA") {
        if !base.trim().is_empty() { return Ok(PathBuf::from(base).join("Prumo")); }
    }
    if let Ok(xdg) = std::env::var("XDG_DATA_HOME") {
        if !xdg.trim().is_empty() { return Ok(PathBuf::from(xdg).join("prumo")); }
    }
    let home = std::env::var("HOME").map_err(|_| "LOCALAPPDATA/HOME não disponível".to_string())?;
    Ok(PathBuf::from(home).join(".local").join("share").join("prumo"))
}

fn token_path() -> Result<PathBuf, String> { Ok(data_root()?.join("session.token")) }

/// Remove o token da execução anterior: sem isso a UI leria um token velho antes de o novo serviço
/// escrever o seu (e receberia 401).
#[cfg(not(debug_assertions))]
fn clear_stale_token() {
    if let Ok(path) = token_path() { let _ = std::fs::remove_file(path); }
}

#[cfg(not(debug_assertions))]
fn is_stopping(app: &tauri::AppHandle) -> bool {
    app.try_state::<EngineSupervisor>().is_some_and(|s| s.stopping.load(Ordering::SeqCst))
}

#[cfg(not(debug_assertions))]
fn start_engine(app: tauri::AppHandle) {
    tauri::async_runtime::spawn(async move {
        let mut retry_seconds = 1u64;
        let mut consecutive_quick_failures = 0u32;
        loop {
            if is_stopping(&app) { break; }
            clear_stale_token();
            let mut ran_for = Duration::ZERO;
            let command = app.shell().sidecar("prumo-engine").map(|cmd| {
                // Injeta as travas imutáveis do MANIFESTO PRUMO QUANT e garante encerramento sem órfãos no EOF do stdin.
                let mut configured = cmd.args(["--port", "18741"]);
                for (k, v) in MANIFESTO_ENV_LOCKS {
                    configured = configured.env(k, v);
                }
                configured
            });
            match command.and_then(|cmd| cmd.spawn()) {
                Ok((mut events, child)) => {
                    let started = Instant::now();
                    if let Some(state) = app.try_state::<EngineSupervisor>() {
                        if let Ok(mut current) = state.child.lock() { *current = Some(child); }
                    }
                    while let Some(event) = events.recv().await {
                        if is_stopping(&app) { break; }
                        match event {
                            CommandEvent::Terminated(payload) => {
                                eprintln!("Prumo Engine terminou: {:?}", payload);
                                break;
                            }
                            CommandEvent::Error(error) => eprintln!("Prumo Engine: {}", error),
                            _ => {}
                        }
                    }
                    ran_for = started.elapsed();
                    if let Some(state) = app.try_state::<EngineSupervisor>() {
                        if let Ok(mut current) = state.child.lock() { *current = None; }
                        if state.stopping.load(Ordering::SeqCst) { break; }
                    }
                }
                Err(error) => eprintln!("Não foi possível iniciar Prumo Engine: {}", error),
            }
            if is_stopping(&app) { break; }
            // Execução estável (>60 s) zera o backoff; falhas rápidas seguidas aumentam o intervalo e são sinalizadas.
            if ran_for >= Duration::from_secs(60) {
                retry_seconds = 1;
                consecutive_quick_failures = 0;
            } else {
                consecutive_quick_failures += 1;
                if consecutive_quick_failures >= 5 {
                    eprintln!("Prumo Engine falhou {} vezes seguidas em menos de 60 s; verifique o log do serviço.", consecutive_quick_failures);
                }
            }
            tokio::time::sleep(Duration::from_secs(retry_seconds)).await;
            if ran_for < Duration::from_secs(60) { retry_seconds = (retry_seconds * 2).min(30); }
        }
    });
}

#[tauri::command]
async fn get_engine_token() -> Result<String, String> {
    let token_path = token_path()?;
    for _ in 0..150 {
        if let Ok(token) = std::fs::read_to_string(&token_path) {
            let token = token.trim().to_string();
            if !token.is_empty() { return Ok(token); }
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    Err("Prumo Engine não criou o token local dentro do prazo".to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .manage(EngineSupervisor { child: Mutex::new(None), stopping: AtomicBool::new(false) })
        .invoke_handler(tauri::generate_handler![get_engine_token])
        .setup(|app| {
            #[cfg(not(debug_assertions))]
            {
                // Antes de qualquer chamada da UI: garante que get_engine_token só enxergue token novo.
                clear_stale_token();
                start_engine(app.handle().clone());
            }
            #[cfg(debug_assertions)]
            let _ = app;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("erro ao construir o Prumo Desktop")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                if let Some(state) = app.try_state::<EngineSupervisor>() {
                    state.stopping.store(true, Ordering::SeqCst);
                    if let Ok(mut child) = state.child.lock() {
                        if let Some(process) = child.take() { let _ = process.kill(); }
                    }
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manifesto_env_locks_are_permanently_enforced() {
        let map: std::collections::HashMap<&str, &str> = MANIFESTO_ENV_LOCKS.into_iter().collect();
        assert_eq!(map.get("PRUMO_SEED"), Some(&"42"));
        assert_eq!(map.get("PYTHONHASHSEED"), Some(&"42"));
        assert_eq!(map.get("PRUMO_FAIL_CLOSED"), Some(&"true"));
        assert_eq!(map.get("PRUMO_ORDERS_ENABLED"), Some(&"false"));
        assert_eq!(map.get("PRUMO_EXIT_ON_STDIN_EOF"), Some(&"1"));
    }

    #[test]
    fn token_path_resolves_inside_data_root() {
        let tp = token_path().expect("token_path deve resolver diretório de dados");
        assert_eq!(tp.file_name().and_then(|n| n.to_str()), Some("session.token"));
    }
}
