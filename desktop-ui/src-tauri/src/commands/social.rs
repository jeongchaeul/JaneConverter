use crate::facebook_capture;
use crate::model::{
    ConverterEvent, FacebookCaptureResult, FacebookPhoto, FacebookPhotoManifest,
    SocialCaptureResult,
};
use crate::paths;
use crate::process::{emit_event, terminate_child};
use crate::social_photo_capture;
use crate::{AppState, FacebookCaptureSession, FacebookRefreshWaiters};
use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

pub fn valid_capture_id(value: &str) -> bool {
    value.len() == 36
        && value.chars().enumerate().all(|(index, character)| {
            if matches!(index, 8 | 13 | 18 | 23) {
                character == '-'
            } else {
                character.is_ascii_hexdigit()
            }
        })
}

pub fn valid_refresh_request_id(value: &str) -> bool {
    value.len() == 32 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

pub fn valid_facebook_photo_id(value: &str) -> bool {
    (5..=30).contains(&value.len()) && value.bytes().all(|byte| byte.is_ascii_digit())
}

pub fn refresh_facebook_candidates(
    captures: &Arc<Mutex<std::collections::HashMap<String, FacebookCaptureSession>>>,
    capture_id: &str,
    request_id: &str,
    photo_id: &str,
) -> Result<Vec<String>, String> {
    if !valid_capture_id(capture_id)
        || !valid_refresh_request_id(request_id)
        || !valid_facebook_photo_id(photo_id)
    {
        return Err("The Facebook rendition refresh request was invalid.".into());
    }
    let session = captures
        .lock()
        .map_err(|_| "The Facebook capture registry is unavailable.")?
        .get(capture_id)
        .cloned()
        .ok_or_else(|| "The Facebook guest session has expired.".to_string())?;
    if session.created.elapsed() >= Duration::from_secs(600)
        || !session.in_use.load(Ordering::Relaxed)
    {
        return Err("The Facebook guest session has expired.".into());
    }

    let (sender, receiver) = mpsc::channel();
    {
        let mut waiters = session
            .refresh_waiters
            .lock()
            .map_err(|_| "The Facebook rendition refresh is unavailable.")?;
        if !waiters.is_empty() || waiters.contains_key(request_id) {
            return Err("A Facebook rendition refresh is already in progress.".into());
        }
        waiters.insert(request_id.to_owned(), (photo_id.to_owned(), sender));
    }

    let function = serde_json::to_string(&session.refresh_function)
        .map_err(|_| "The Facebook rendition refresh could not be prepared.")?;
    let request = serde_json::to_string(request_id)
        .map_err(|_| "The Facebook rendition refresh could not be prepared.")?;
    let photo = serde_json::to_string(photo_id)
        .map_err(|_| "The Facebook rendition refresh could not be prepared.")?;
    if let Err(error) = session
        .window
        .eval(format!("window[{function}]({request},{photo});"))
    {
        if let Ok(mut waiters) = session.refresh_waiters.lock() {
            waiters.remove(request_id);
        }
        return Err(format!(
            "Could not refresh the Facebook photo rendition: {error}"
        ));
    }

    match receiver.recv_timeout(Duration::from_secs(10)) {
        Ok(urls) => Ok(urls),
        Err(_) => {
            if let Ok(mut waiters) = session.refresh_waiters.lock() {
                waiters.remove(request_id);
            }
            Ok(Vec::new())
        }
    }
}

pub fn close_facebook_capture_session(
    captures: &Arc<Mutex<std::collections::HashMap<String, FacebookCaptureSession>>>,
    capture_id: &str,
) {
    let session = captures
        .lock()
        .ok()
        .and_then(|mut values| values.remove(capture_id));
    if let Some(session) = session {
        let _ = session.window.close();
        clean_facebook_capture_profile(&session.profile);
    }
}

pub fn close_idle_facebook_captures(
    captures: &Arc<Mutex<std::collections::HashMap<String, FacebookCaptureSession>>>,
    keep_capture_id: Option<&str>,
) {
    let removed = captures.lock().ok().map(|mut values| {
        let keys: Vec<String> = values
            .iter()
            .filter(|(id, session)| {
                keep_capture_id != Some(id.as_str()) && !session.in_use.load(Ordering::Relaxed)
            })
            .map(|(id, _)| id.clone())
            .collect();
        keys.into_iter()
            .filter_map(|key| values.remove(&key))
            .collect::<Vec<_>>()
    });
    for session in removed.unwrap_or_default() {
        let _ = session.window.close();
        clean_facebook_capture_profile(&session.profile);
    }
}

pub fn close_all_facebook_captures(
    captures: &Arc<Mutex<std::collections::HashMap<String, FacebookCaptureSession>>>,
) {
    let removed = captures.lock().ok().map(|mut values| {
        values
            .drain()
            .map(|(_, session)| session)
            .collect::<Vec<_>>()
    });
    for session in removed.unwrap_or_default() {
        let _ = session.window.close();
        clean_facebook_capture_profile(&session.profile);
    }
}

pub fn close_all_social_captures(
    captures: &Arc<Mutex<std::collections::HashMap<String, WebviewWindow>>>,
) {
    let removed = captures
        .lock()
        .ok()
        .map(|mut values| values.drain().map(|(_, window)| window).collect::<Vec<_>>());
    for window in removed.unwrap_or_default() {
        let _ = window.close();
    }
}

fn recv_with_pause<T>(
    receiver: &mpsc::Receiver<T>,
    timeout: Duration,
    paused: &AtomicBool,
) -> Result<T, mpsc::RecvTimeoutError> {
    let step = Duration::from_millis(250);
    let mut active_elapsed = Duration::ZERO;
    loop {
        match receiver.recv_timeout(step) {
            Ok(value) => return Ok(value),
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err(mpsc::RecvTimeoutError::Disconnected);
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if !paused.load(Ordering::Relaxed) {
                    active_elapsed += step;
                    if active_elapsed >= timeout {
                        return Err(mpsc::RecvTimeoutError::Timeout);
                    }
                }
            }
        }
    }
}

fn clean_profile_directory_delayed(path: PathBuf, prefix: &'static str) {
    let _ = std::thread::Builder::new()
        .name("jane-clean-profile".into())
        .spawn(move || {
            let Ok(temp_root) = fs::canonicalize(std::env::temp_dir()) else {
                return;
            };
            let Some(name) = path.file_name().and_then(|value| value.to_str()) else {
                return;
            };
            if !name.starts_with(prefix)
                || path
                    .parent()
                    .and_then(|parent| fs::canonicalize(parent).ok())
                    .as_deref()
                    != Some(temp_root.as_path())
            {
                return;
            }
            for attempt in 0..6 {
                if !path.exists() {
                    break;
                }
                if let Ok(metadata) = fs::symlink_metadata(&path) {
                    if metadata.file_type().is_dir() && !metadata.file_type().is_symlink() {
                        if fs::remove_dir_all(&path).is_ok() {
                            break;
                        }
                    } else {
                        break;
                    }
                }
                std::thread::sleep(Duration::from_millis(100 * (1 << attempt.min(3))));
            }
        });
}

fn schedule_expiry(delay: Duration, task: impl FnOnce() + Send + 'static) {
    type ExpiryQueue = (
        Mutex<(Vec<(Instant, Box<dyn FnOnce() + Send>)>, bool)>,
        std::sync::Condvar,
    );
    static QUEUE: std::sync::OnceLock<ExpiryQueue> = std::sync::OnceLock::new();
    let (mutex, condvar) =
        QUEUE.get_or_init(|| (Mutex::new((Vec::new(), false)), std::sync::Condvar::new()));
    let deadline = Instant::now() + delay;
    let should_spawn = {
        let Ok(mut guard) = mutex.lock() else {
            return;
        };
        guard.0.push((deadline, Box::new(task)));
        guard.0.sort_by_key(|(at, _)| *at);
        let spawn = !guard.1;
        guard.1 = true;
        condvar.notify_one();
        spawn
    };
    if should_spawn {
        let _ = std::thread::Builder::new()
            .name("jane-capture-expiry".into())
            .spawn(move || loop {
                let (mutex, condvar) = QUEUE.get().unwrap();
                let ready = {
                    let Ok(mut guard) = mutex.lock() else {
                        return;
                    };
                    loop {
                        let now = Instant::now();
                        if guard.0.first().is_some_and(|(at, _)| *at <= now) {
                            break guard.0.remove(0).1;
                        }
                        if let Some((next_at, _)) = guard.0.first() {
                            let wait = next_at.saturating_duration_since(now);
                            let (next_guard, _) = match condvar.wait_timeout(guard, wait) {
                                Ok(pair) => pair,
                                Err(_) => return,
                            };
                            guard = next_guard;
                        } else {
                            guard.1 = false;
                            return;
                        }
                    }
                };
                ready();
            });
    }
}

fn clean_facebook_capture_profile(path: &Path) {
    if path.file_name().and_then(|value| value.to_str()) == Some("JaneConverter-guest-webview") {
        return;
    }
    clean_profile_directory_delayed(path.to_path_buf(), "JaneConverter-facebook-");
}

pub fn guest_webview_profile_dir() -> Result<PathBuf, String> {
    let dir = std::env::temp_dir().join("JaneConverter-guest-webview");
    fs::create_dir_all(&dir)
        .map_err(|error| format!("Could not prepare the guest browser profile: {error}"))?;
    Ok(dir)
}

pub fn parse_probe_progress_line(line: &str) -> Option<(f32, String)> {
    let rest = line.strip_prefix("__JANE_CAPTURE_PROGRESS__\t")?;
    let (pct_str, msg) = rest.split_once('\t')?;
    let pct = pct_str.trim().parse::<f32>().ok()?;
    if !pct.is_finite() {
        return None;
    }
    let clean_msg = msg.trim();
    if clean_msg.is_empty() {
        return None;
    }
    Some((pct.clamp(0.01, 0.99), clean_msg.to_owned()))
}

fn is_grid_only_facebook_url(url: &url::Url) -> bool {
    let path = url.path().to_ascii_lowercase();
    let query = url.query().unwrap_or_default().to_ascii_lowercase();
    path.contains("/media/set") || path.contains("/photos") || query.contains("sk=photos")
}

fn try_fast_facebook_guest_probe(
    app: &tauri::AppHandle,
    source_url: &url::Url,
    source_raw: &str,
    cancel_flag: &AtomicBool,
) -> Option<facebook_capture::CaptureOutcome> {
    if is_grid_only_facebook_url(source_url) || cancel_flag.load(Ordering::Relaxed) {
        return None;
    }

    let engine = paths::find_python();
    let mut command = Command::new(&engine);
    if !paths::packaged_engine(&engine) {
        command.args(["run", "--locked", "janeconverter"]);
    }
    command
        .args(["--facebook-guest-probe", source_raw.trim()])
        .current_dir(paths::project_root())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    paths::prepare_command(&mut command);

    let mut child = command.spawn().ok()?;
    crate::process::register_child_process(&child);
    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();

    let app_for_stderr = app.clone();
    let stderr_handle = std::thread::spawn(move || {
        if let Some(pipe) = stderr_pipe {
            let reader = BufReader::new(pipe);
            for line in reader.lines().map_while(Result::ok) {
                if let Some((progress, message)) = parse_probe_progress_line(&line) {
                    emit_event(
                        &app_for_stderr,
                        ConverterEvent {
                            job_id: "capture".into(),
                            kind: "progress".into(),
                            message,
                            progress: Some(progress),
                            output: None,
                        },
                    );
                }
            }
        }
    });

    let stdout_handle = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(pipe) = stdout_pipe {
            let _ = pipe.take(4 * 1024 * 1024).read_to_end(&mut buf);
        }
        buf
    });

    let started = Instant::now();
    let deadline = Duration::from_secs(25);
    let exited_ok = loop {
        if cancel_flag.load(Ordering::Relaxed) || started.elapsed() >= deadline {
            terminate_child(&mut child);
            let _ = stdout_handle.join();
            let _ = stderr_handle.join();
            return None;
        }
        match child.try_wait() {
            Ok(Some(status)) => break status.success(),
            Ok(None) => std::thread::sleep(Duration::from_millis(35)),
            Err(_) => {
                terminate_child(&mut child);
                let _ = stdout_handle.join();
                let _ = stderr_handle.join();
                return None;
            }
        }
    };

    let stdout_bytes = stdout_handle.join().unwrap_or_default();
    let _ = stderr_handle.join();
    if !exited_ok || cancel_flag.load(Ordering::Relaxed) {
        return None;
    }

    let payload: serde_json::Value = serde_json::from_slice(&stdout_bytes).ok()?;
    if payload.get("ok").and_then(serde_json::Value::as_bool) != Some(true) {
        return None;
    }

    let media_kind = payload
        .get("media_kind")
        .and_then(serde_json::Value::as_str)
        .unwrap_or("");
    let title: String = payload
        .get("title")
        .and_then(serde_json::Value::as_str)
        .unwrap_or("Facebook Post")
        .chars()
        .take(500)
        .collect();

    if media_kind == "video" {
        return Some(facebook_capture::CaptureOutcome::Video(title));
    }
    if media_kind != "photo" {
        return None;
    }

    let raw_photos = payload.get("photos")?.as_array()?;
    if raw_photos.is_empty() || raw_photos.len() > 10000 {
        return None;
    }

    let mut accumulator = facebook_capture::CaptureAccumulator::default();
    for entry in raw_photos {
        let id = entry.get("id").and_then(serde_json::Value::as_str)?.trim();
        let url = entry.get("url").and_then(serde_json::Value::as_str)?.trim();
        if !(5..=30).contains(&id.len())
            || !id.bytes().all(|b| b.is_ascii_digit())
            || !facebook_capture::validate_photo_url(url)
        {
            return None;
        }
        let width = entry
            .get("width")
            .and_then(serde_json::Value::as_u64)
            .unwrap_or(1080)
            .min(20_000) as u32;
        let alternates = entry
            .get("alternates")
            .and_then(serde_json::Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(serde_json::Value::as_str)
                    .filter(|alt| facebook_capture::validate_photo_url(alt))
                    .map(str::to_owned)
                    .take(3)
                    .collect()
            })
            .unwrap_or_default();
        accumulator.add_photo(FacebookPhoto {
            id: id.to_owned(),
            url: url.to_owned(),
            width,
            alternates,
        });
    }

    let photos = accumulator.ordered_photos();
    if photos.is_empty() {
        return None;
    }
    Some(facebook_capture::CaptureOutcome::Photos(
        FacebookPhotoManifest { title, photos },
    ))
}

pub fn sweep_stale_webview_profiles_sync() {
    let temp = std::env::temp_dir();
    let Ok(entries) = fs::read_dir(&temp) else {
        return;
    };
    let max_age = Duration::from_secs(15 * 60);
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with("JaneConverter-facebook-") || name.starts_with("JaneConverter-social-")
        {
            let path = entry.path();
            if let Ok(metadata) = fs::symlink_metadata(&path) {
                if metadata.file_type().is_dir() && !metadata.file_type().is_symlink() {
                    let is_stale = metadata
                        .modified()
                        .ok()
                        .and_then(|m| m.elapsed().ok())
                        .is_some_and(|elapsed| elapsed > max_age);
                    if is_stale {
                        let _ = fs::remove_dir_all(&path);
                    }
                }
            }
        }
    }
}

#[tauri::command]
pub async fn capture_facebook_album(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    source: String,
    capture_id: String,
) -> Result<FacebookCaptureResult, String> {
    let source_url = facebook_capture::validate_post_url(&source)?;
    if !valid_capture_id(&capture_id) {
        return Err("The Facebook capture session is invalid. Please try again.".into());
    }
    if state
        .active_job
        .lock()
        .map_err(|_| "The conversion registry is unavailable.")?
        .is_some()
    {
        return Err(
            "Finish or cancel the current conversion before starting an album capture.".into(),
        );
    }

    state.active_paused.store(false, Ordering::Relaxed);
    state
        .facebook_manifests
        .lock()
        .map_err(|_| "The Facebook photo manifest registry is unavailable.")?
        .retain(|_, (_, _, created)| created.elapsed() < Duration::from_secs(600));

    close_idle_facebook_captures(&state.facebook_captures, None);
    close_all_social_captures(&state.social_captures);

    let probe_cancel = Arc::new(AtomicBool::new(false));
    state
        .facebook_probe_cancels
        .lock()
        .map_err(|_| "The Facebook capture registry is unavailable.")?
        .insert(capture_id.clone(), Arc::clone(&probe_cancel));
    let app_for_probe = app.clone();
    let url_for_probe = source_url.clone();
    let source_for_probe = source.clone();
    let cancel_for_probe = Arc::clone(&probe_cancel);
    let fast_probe = tauri::async_runtime::spawn_blocking(move || {
        try_fast_facebook_guest_probe(
            &app_for_probe,
            &url_for_probe,
            &source_for_probe,
            &cancel_for_probe,
        )
    })
    .await
    .ok()
    .flatten();
    if let Ok(mut cancels) = state.facebook_probe_cancels.lock() {
        cancels.remove(&capture_id);
    }
    if probe_cancel.load(Ordering::Relaxed) {
        return Err("Facebook photo capture was cancelled.".into());
    }
    if let Some(outcome) = fast_probe {
        match outcome {
            facebook_capture::CaptureOutcome::Photos(manifest) => {
                let registered_at = Instant::now();
                let result = FacebookCaptureResult {
                    capture_id: capture_id.clone(),
                    title: manifest.title.clone(),
                    photo_count: manifest.photos.len(),
                    media_kind: "photo",
                };
                state
                    .facebook_manifests
                    .lock()
                    .map_err(|_| "The Facebook photo manifest registry is unavailable.")?
                    .insert(
                        capture_id.clone(),
                        (source.trim().to_string(), manifest, registered_at),
                    );
                let manifests = Arc::clone(&state.facebook_manifests);
                let expiry_capture_id = capture_id;
                schedule_expiry(Duration::from_secs(600), move || {
                    if let Ok(mut values) = manifests.lock() {
                        let is_expired =
                            values
                                .get(&expiry_capture_id)
                                .is_some_and(|(_, _, created)| {
                                    created.elapsed() >= Duration::from_secs(600)
                                });
                        if is_expired {
                            values.remove(&expiry_capture_id);
                        }
                    }
                });
                return Ok(result);
            }
            facebook_capture::CaptureOutcome::Video(title) => {
                return Ok(FacebookCaptureResult {
                    capture_id,
                    title,
                    photo_count: 0,
                    media_kind: "video",
                });
            }
        }
    }

    let sequence = state.sequence.fetch_add(1, Ordering::Relaxed);
    let nonce = format!("{}-{sequence}", paths::now_stamp());
    let label = format!("facebook-capture-{sequence}");
    let profile = guest_webview_profile_dir()?;

    let (sender, receiver) = mpsc::channel::<Result<facebook_capture::CaptureOutcome, String>>();
    let accumulator = Arc::new(Mutex::new(facebook_capture::CaptureAccumulator::default()));
    let accumulator_for_title = Arc::clone(&accumulator);
    let refresh_waiters = Arc::new(Mutex::new(FacebookRefreshWaiters::new()));
    let refresh_waiters_for_title = Arc::clone(&refresh_waiters);
    let nonce_for_title = nonce.clone();
    let refresh_function = format!("__JANE_FACEBOOK_REFRESH__{nonce}");
    let sender_for_title = sender.clone();
    let app_for_title = app.clone();
    let initial_script = facebook_capture::initialization_script(&nonce);
    let builder = WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(source_url))
        .title("Reading public Facebook album")
        .inner_size(940.0, 700.0)
        .visible(false)
        .incognito(true)
        .additional_browser_args(crate::LEAN_WEBVIEW_ARGS)
        .data_directory(profile.clone())
        .initialization_script(&initial_script)
        .on_navigation(|url| facebook_capture::is_facebook_navigation(url.as_str()))
        .on_document_title_changed(move |window, title| {
            let Some(message) = facebook_capture::message_from_title(&title, &nonce_for_title)
            else {
                return;
            };
            match message.kind.as_str() {
                "photos" => {
                    if message.photos.is_empty()
                        || message.photos.len() > 2
                        || message.sequence == 0
                    {
                        return;
                    }
                    let sequence = message.sequence;
                    let count = {
                        let Ok(mut collected) = accumulator_for_title.lock() else {
                            return;
                        };
                        if !message.title.is_empty() && message.title.chars().count() <= 500 {
                            collected.title.clone_from(&message.title);
                        }
                        for mut photo in message.photos {
                            if photo.id.len() < 5
                                || photo.id.len() > 30
                                || !photo.id.bytes().all(|byte| byte.is_ascii_digit())
                                || !facebook_capture::validate_photo_url(&photo.url)
                            {
                                continue;
                            }
                            photo
                                .alternates
                                .retain(|url| facebook_capture::validate_photo_url(url));
                            photo.alternates.truncate(3);
                            collected.add_photo(photo);
                        }
                        collected.photos.len()
                    };
                    let _ = window.set_title(&format!("Found {count} public Facebook photos..."));
                    let expected = message.expected_count.filter(|&v| v > 0);
                    let progress_msg = if let Some(total) = expected {
                        format!("Found {count} of {total} public Facebook photos...")
                    } else {
                        format!("Found {count} public Facebook photos...")
                    };
                    let progress_val = if let Some(total) = expected {
                        0.03 + 0.22 * ((count.min(total) as f32) / (total as f32))
                    } else {
                        (0.03 + (count as f32 * 0.02)).min(0.22)
                    };
                    emit_event(
                        &app_for_title,
                        ConverterEvent {
                            job_id: "capture".into(),
                            kind: "progress".into(),
                            message: progress_msg,
                            progress: Some(progress_val),
                            output: None,
                        },
                    );
                    let ack_key =
                        serde_json::to_string(&format!("__JANE_FACEBOOK_ACK__{nonce_for_title}"))
                            .unwrap_or_else(|_| {
                                format!("\"__JANE_FACEBOOK_ACK__{nonce_for_title}\"")
                            });
                    let _ = window.eval(format!("window[{ack_key}] = {sequence};"));
                }
                "done" => {
                    let result = accumulator_for_title
                        .lock()
                        .map_err(|_| "The Facebook photo list became unavailable.".to_string())
                        .and_then(|collected| {
                            facebook_capture::validate_completion(
                                &message,
                                collected.photos.len(),
                            )?;
                            let title = if !message.title.is_empty() {
                                message.title.chars().take(500).collect()
                            } else {
                                collected.title.clone()
                            };
                            Ok(facebook_capture::CaptureOutcome::Photos(
                                FacebookPhotoManifest {
                                    title,
                                    photos: collected.ordered_photos(),
                                },
                            ))
                        });
                    let _ = sender_for_title.send(result);
                }
                "refresh" => {
                    if !valid_refresh_request_id(&message.request_id) {
                        return;
                    }
                    let waiter = refresh_waiters_for_title
                        .lock()
                        .ok()
                        .and_then(|mut waiters| waiters.remove(&message.request_id));
                    if let Some((expected_photo_id, sender)) = waiter {
                        let urls = facebook_capture::refreshed_candidate_urls(
                            &message,
                            &expected_photo_id,
                        );
                        let _ = sender.send(urls);
                    }
                }
                "video" => {
                    let has_photos = accumulator_for_title
                        .lock()
                        .map(|collected| !collected.photos.is_empty())
                        .unwrap_or(true);
                    if !has_photos {
                        let title = message.title.chars().take(500).collect();
                        let _ = sender_for_title
                            .send(Ok(facebook_capture::CaptureOutcome::Video(title)));
                        let _ = window.close();
                    }
                }
                "error" => {
                    let message = if message.error.chars().count() <= 400 {
                        message.error
                    } else {
                        "Facebook could not show this album to a logged-out visitor.".into()
                    };
                    let _ = sender_for_title.send(Err(message));
                    let _ = window.close();
                }
                _ => {}
            }
        });

    let window = match builder.build() {
        Ok(window) => window,
        Err(error) => {
            return Err(format!(
                "Could not open the isolated Facebook capture window: {error}"
            ));
        }
    };
    drop(sender);
    state
        .facebook_captures
        .lock()
        .map_err(|_| "The Facebook capture registry is unavailable.")?
        .insert(
            capture_id.clone(),
            FacebookCaptureSession {
                window: window.clone(),
                profile: profile.clone(),
                refresh_waiters,
                refresh_function,
                created: Instant::now(),
                in_use: Arc::new(AtomicBool::new(false)),
            },
        );

    let paused_flag = Arc::clone(&state.active_paused);
    let received = tauri::async_runtime::spawn_blocking(move || {
        recv_with_pause(&receiver, Duration::from_secs(210), &paused_flag)
    })
    .await;
    state.active_paused.store(false, Ordering::Relaxed);
    let capture_result = match received {
        Ok(Ok(result)) => result,
        Ok(Err(mpsc::RecvTimeoutError::Timeout)) => {
            Err("Facebook did not finish loading the public album within 210 seconds.".into())
        }
        Ok(Err(mpsc::RecvTimeoutError::Disconnected)) => {
            Err("Facebook photo capture was cancelled.".into())
        }
        Err(_) => Err("The Facebook photo capture could not finish.".into()),
    };

    match capture_result {
        Ok(facebook_capture::CaptureOutcome::Photos(manifest)) => {
            let registered_at = Instant::now();
            let session_active = state
                .facebook_captures
                .lock()
                .map_err(|_| "The Facebook capture registry is unavailable.")?
                .get_mut(&capture_id)
                .map(|session| {
                    session.created = registered_at;
                })
                .is_some();
            if !session_active {
                return Err("Facebook photo capture was cancelled.".into());
            }
            let result = FacebookCaptureResult {
                capture_id: capture_id.clone(),
                title: manifest.title.clone(),
                photo_count: manifest.photos.len(),
                media_kind: "photo",
            };
            state
                .facebook_manifests
                .lock()
                .map_err(|_| "The Facebook photo manifest registry is unavailable.")?
                .insert(
                    capture_id.clone(),
                    (source.trim().to_string(), manifest, registered_at),
                );
            let captures = Arc::clone(&state.facebook_captures);
            let manifests = Arc::clone(&state.facebook_manifests);
            let expiry_capture_id = capture_id;
            schedule_expiry(Duration::from_secs(600), move || {
                let expired = captures.lock().ok().and_then(|mut sessions| {
                    let is_expired = sessions.get(&expiry_capture_id).is_some_and(|session| {
                        session.created.elapsed() >= Duration::from_secs(600)
                            && !session.in_use.load(Ordering::Relaxed)
                    });
                    is_expired
                        .then(|| sessions.remove(&expiry_capture_id))
                        .flatten()
                });
                if let Some(session) = expired {
                    let _ = session.window.close();
                    clean_facebook_capture_profile(&session.profile);
                }
                if let Ok(mut values) = manifests.lock() {
                    let is_expired =
                        values
                            .get(&expiry_capture_id)
                            .is_some_and(|(_, _, created)| {
                                created.elapsed() >= Duration::from_secs(600)
                            });
                    if is_expired {
                        values.remove(&expiry_capture_id);
                    }
                }
            });
            Ok(result)
        }
        Ok(facebook_capture::CaptureOutcome::Video(title)) => {
            close_facebook_capture_session(&state.facebook_captures, &capture_id);
            Ok(FacebookCaptureResult {
                capture_id,
                title,
                photo_count: 0,
                media_kind: "video",
            })
        }
        Err(message) => {
            close_facebook_capture_session(&state.facebook_captures, &capture_id);
            Err(message)
        }
    }
}

#[tauri::command]
pub fn cancel_facebook_album(state: State<'_, AppState>, capture_id: String) -> Result<(), String> {
    if !valid_capture_id(&capture_id) {
        return Err("The Facebook capture session is invalid.".into());
    }
    state.active_paused.store(false, Ordering::Relaxed);
    if let Ok(cancels) = state.facebook_probe_cancels.lock() {
        if let Some(flag) = cancels.get(&capture_id) {
            flag.store(true, Ordering::Relaxed);
        }
    }
    let session = state
        .facebook_captures
        .lock()
        .map_err(|_| "The Facebook capture registry is unavailable.")?
        .remove(&capture_id);
    if let Some(session) = session {
        session
            .window
            .close()
            .map_err(|error| format!("Could not cancel Facebook capture: {error}"))?;
        clean_facebook_capture_profile(&session.profile);
    }
    if let Ok(mut manifests) = state.facebook_manifests.lock() {
        manifests.remove(&capture_id);
    }
    Ok(())
}

#[tauri::command]
pub async fn capture_social_post_photos(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    source: String,
    capture_id: String,
) -> Result<SocialCaptureResult, String> {
    let (platform, source_url) = social_photo_capture::validate_post_url(&source)?;
    if !valid_capture_id(&capture_id) {
        return Err("The photo capture session is invalid. Please try again.".into());
    }
    if state
        .active_job
        .lock()
        .map_err(|_| "The conversion registry is unavailable.")?
        .is_some()
    {
        return Err(
            "Finish or cancel the current conversion before starting a photo capture.".into(),
        );
    }
    state.active_paused.store(false, Ordering::Relaxed);
    state
        .social_manifests
        .lock()
        .map_err(|_| "The public photo manifest registry is unavailable.")?
        .retain(|_, (_, _, created)| created.elapsed() < Duration::from_secs(600));
    close_all_social_captures(&state.social_captures);
    close_idle_facebook_captures(&state.facebook_captures, None);

    let sequence = state.sequence.fetch_add(1, Ordering::Relaxed);
    let nonce = format!("{}-{sequence}", paths::now_stamp());
    let label = format!("social-photo-capture-{sequence}");
    let profile = guest_webview_profile_dir()?;

    let (sender, receiver) =
        mpsc::channel::<Result<social_photo_capture::CaptureOutcome, String>>();
    let accumulator = Arc::new(Mutex::new(
        social_photo_capture::CaptureAccumulator::default(),
    ));
    let accumulator_for_title = Arc::clone(&accumulator);
    let nonce_for_title = nonce.clone();
    let sender_for_title = sender.clone();
    let app_for_title = app.clone();
    let platform_for_title = platform;
    let initial_script =
        social_photo_capture::initialization_script(&nonce, platform, source_url.as_str());
    let builder = WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(source_url))
        .title(format!("Reading public {} photos", platform.label()))
        .inner_size(940.0, 700.0)
        .visible(false)
        .incognito(true)
        .additional_browser_args(crate::LEAN_WEBVIEW_ARGS)
        .data_directory(profile.clone())
        .initialization_script(&initial_script)
        .on_navigation(move |url| {
            social_photo_capture::is_allowed_navigation(url.as_str(), platform)
        })
        .on_document_title_changed(move |window, title| {
            let Some(message) = social_photo_capture::message_from_title(&title, &nonce_for_title)
            else {
                return;
            };
            if message.platform != platform_for_title.key() {
                return;
            }
            match message.kind.as_str() {
                "photos" => {
                    if message.photos.is_empty()
                        || message.photos.len() > 25
                        || message.sequence == 0
                    {
                        return;
                    }
                    let capture_count = {
                        let Ok(mut collected) = accumulator_for_title.lock() else {
                            return;
                        };
                        if !message.title.is_empty() && message.title.chars().count() <= 500 {
                            collected.title.clone_from(&message.title);
                        }
                        for photo in message.photos {
                            if photo.id.is_empty()
                                || photo.id.len() > 200
                                || !photo.id.bytes().all(|byte| {
                                    byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-')
                                })
                                || !social_photo_capture::validate_photo_url(
                                    &photo.url,
                                    platform_for_title,
                                )
                            {
                                continue;
                            }
                            if let Some(index) = collected.photo_indexes.get(&photo.id).copied() {
                                if collected.photos[index].width < photo.width {
                                    collected.photos[index] = photo;
                                }
                            } else {
                                let index = collected.photos.len();
                                collected.photo_indexes.insert(photo.id.clone(), index);
                                collected.photos.push(photo);
                            }
                        }
                        collected.photos.len()
                    };
                    let _ = window.set_title(&format!(
                        "Found {capture_count} {} photos...",
                        platform_for_title.label()
                    ));
                    let progress_msg = format!(
                        "Found {capture_count} {} photos...",
                        platform_for_title.label()
                    );
                    let progress_val = (0.03 + (capture_count as f32 * 0.03)).min(0.22);
                    emit_event(
                        &app_for_title,
                        ConverterEvent {
                            job_id: "capture".into(),
                            kind: "progress".into(),
                            message: progress_msg,
                            progress: Some(progress_val),
                            output: None,
                        },
                    );
                    let ack_key = serde_json::to_string(&format!(
                        "__JANE_SOCIAL_PHOTO_ACK__{nonce_for_title}"
                    ))
                    .unwrap_or_else(|_| format!("\"__JANE_SOCIAL_PHOTO_ACK__{nonce_for_title}\""));
                    let _ = window.eval(format!("window[{ack_key}] = {};", message.sequence));
                }
                "done" => {
                    let result = accumulator_for_title
                        .lock()
                        .map_err(|_| "The public photo list became unavailable.".to_string())
                        .and_then(|collected| {
                            social_photo_capture::validate_completion(
                                &message,
                                collected.photos.len(),
                            )?;
                            let title = if !message.title.is_empty() {
                                message.title.chars().take(500).collect()
                            } else {
                                collected.title.clone()
                            };
                            Ok(social_photo_capture::CaptureOutcome::Photos(
                                social_photo_capture::manifest(
                                    platform_for_title,
                                    title,
                                    collected.photos.clone(),
                                ),
                            ))
                        });
                    let _ = sender_for_title.send(result);
                    let _ = window.close();
                }
                "video" => {
                    let title = message.title.chars().take(500).collect();
                    let _ = sender_for_title
                        .send(Ok(social_photo_capture::CaptureOutcome::Video(title)));
                    let _ = window.close();
                }
                "no_photos"
                    if platform_for_title == social_photo_capture::SocialPlatform::Twitter =>
                {
                    let _ = sender_for_title.send(Err("NO_PUBLIC_PHOTOS".into()));
                    let _ = window.close();
                }
                "error" => {
                    let error = if message.error.chars().count() <= 400 {
                        message.error
                    } else {
                        format!(
                            "{} could not show this post to a logged-out visitor.",
                            platform_for_title.label()
                        )
                    };
                    let _ = sender_for_title.send(Err(error));
                    let _ = window.close();
                }
                _ => {}
            }
        });

    let window = match builder.build() {
        Ok(window) => window,
        Err(error) => {
            return Err(format!(
                "Could not open the isolated {} guest session: {error}",
                platform.label()
            ));
        }
    };
    drop(sender);
    state
        .social_captures
        .lock()
        .map_err(|_| "The public photo capture registry is unavailable.")?
        .insert(capture_id.clone(), window.clone());

    let paused_flag = Arc::clone(&state.active_paused);
    let received = tauri::async_runtime::spawn_blocking(move || {
        recv_with_pause(&receiver, Duration::from_secs(90), &paused_flag)
    })
    .await;
    state.active_paused.store(false, Ordering::Relaxed);
    if let Ok(mut captures) = state.social_captures.lock() {
        captures.remove(&capture_id);
    }
    let _ = window.close();

    match received {
        Ok(Ok(Ok(social_photo_capture::CaptureOutcome::Photos(manifest)))) => {
            let result = SocialCaptureResult {
                capture_id: capture_id.clone(),
                title: manifest.title.clone(),
                photo_count: manifest.photos.len(),
                media_kind: "photo",
            };
            state
                .social_manifests
                .lock()
                .map_err(|_| "The public photo manifest registry is unavailable.")?
                .insert(
                    capture_id.clone(),
                    (
                        source.trim().to_string(),
                        manifest,
                        std::time::Instant::now(),
                    ),
                );
            let manifests = Arc::clone(&state.social_manifests);
            let expiry_capture_id = capture_id;
            schedule_expiry(Duration::from_secs(600), move || {
                if let Ok(mut values) = manifests.lock() {
                    let is_expired =
                        values
                            .get(&expiry_capture_id)
                            .is_some_and(|(_, _, created)| {
                                created.elapsed() >= Duration::from_secs(600)
                            });
                    if is_expired {
                        values.remove(&expiry_capture_id);
                    }
                }
            });
            Ok(result)
        }
        Ok(Ok(Ok(social_photo_capture::CaptureOutcome::Video(title)))) => Ok(SocialCaptureResult {
            capture_id,
            title,
            photo_count: 0,
            media_kind: "video",
        }),
        Ok(Ok(Err(message))) => Err(message),
        Ok(Err(mpsc::RecvTimeoutError::Timeout)) => Err(format!(
            "{} did not finish showing its public photos within 90 seconds.",
            platform.label()
        )),
        Ok(Err(mpsc::RecvTimeoutError::Disconnected)) => {
            Err("Public photo capture was cancelled.".into())
        }
        Err(_) => Err("The public photo capture could not finish.".into()),
    }
}

#[tauri::command]
pub fn cancel_social_post_photos(
    state: State<'_, AppState>,
    capture_id: String,
) -> Result<(), String> {
    if !valid_capture_id(&capture_id) {
        return Err("The photo capture session is invalid.".into());
    }
    state.active_paused.store(false, Ordering::Relaxed);
    let window = state
        .social_captures
        .lock()
        .map_err(|_| "The public photo capture registry is unavailable.")?
        .remove(&capture_id);
    if let Some(window) = window {
        window
            .close()
            .map_err(|error| format!("Could not cancel the photo capture: {error}"))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{guest_webview_profile_dir, parse_probe_progress_line};

    #[test]
    fn guest_webview_profile_dir_is_shared_and_under_temp_dir() {
        let first = guest_webview_profile_dir().expect("guest profile dir");
        let second = guest_webview_profile_dir().expect("guest profile dir");
        assert_eq!(first, second);
        assert!(first.starts_with(std::env::temp_dir()));
        assert_eq!(
            first.file_name().and_then(|n| n.to_str()),
            Some("JaneConverter-guest-webview")
        );
        assert!(first.is_dir());
    }

    #[test]
    fn parses_valid_probe_progress_lines_and_rejects_malformed_input() {
        assert_eq!(
            parse_probe_progress_line(
                "__JANE_CAPTURE_PROGRESS__\t0.1450\tFound 7 of 14 public Facebook photos..."
            ),
            Some((0.145, "Found 7 of 14 public Facebook photos...".to_owned()))
        );
        assert_eq!(parse_probe_progress_line("random stderr line"), None);
        assert_eq!(
            parse_probe_progress_line("__JANE_CAPTURE_PROGRESS__\tNaN\tmsg"),
            None
        );
        assert_eq!(
            parse_probe_progress_line("__JANE_CAPTURE_PROGRESS__\t0.10\t   "),
            None
        );
    }
}
