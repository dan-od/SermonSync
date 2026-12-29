// Learn more about Tauri commands at https://tauri.app/develop/calling-rust/
use std::sync::Mutex;

use tauri::{Emitter, Manager, WindowEvent};
mod audio_import;
mod commands;
mod media_import;
mod sidecar;
mod song_search;
mod window_geometry;

use sidecar::{spawn_sidecar, stop_sidecar, SidecarState};
use window_geometry::{restore_or_fit, MonitorWorkArea, SavedGeometry};


/// SS-092: the console window's remembered size and position.
///
/// It is kept in memory while the app runs and written once on close, rather
/// than on every `Moved`/`Resized` event — those fire continuously through a
/// drag, and a settings file rewritten a hundred times a second is a worse
/// problem than losing the geometry of a run that crashed.
#[derive(Default)]
struct WindowGeometryState(Mutex<Option<SavedGeometry>>);

const WINDOW_STATE_FILE: &str = "window-state.json";

fn window_state_path(app: &tauri::AppHandle) -> Option<std::path::PathBuf> {
    app.path().app_config_dir().ok().map(|dir| dir.join(WINDOW_STATE_FILE))
}

fn read_saved_geometry(app: &tauri::AppHandle) -> Option<SavedGeometry> {
    let path = window_state_path(app)?;
    let raw = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&raw).ok()
}

fn write_saved_geometry(app: &tauri::AppHandle, geometry: SavedGeometry) {
    let Some(path) = window_state_path(app) else { return };
    if let Some(parent) = path.parent() {
        if std::fs::create_dir_all(parent).is_err() {
            return;
        }
    }
    match serde_json::to_string(&geometry) {
        Ok(raw) => {
            if let Err(error) = std::fs::write(&path, raw) {
                eprintln!("[window] could not save window geometry: {error}");
            }
        }
        Err(error) => eprintln!("[window] could not encode window geometry: {error}"),
    }
}

/// Every connected monitor's usable area, in the physical units Tauri reports
/// them in. The work area excludes the menu bar, the Dock and the taskbar, which
/// is why it and not the full monitor size is what a window is fitted against.
fn monitor_work_areas(window: &tauri::WebviewWindow) -> Vec<MonitorWorkArea> {
    window
        .available_monitors()
        .unwrap_or_default()
        .iter()
        .map(|monitor| {
            let work_area = monitor.work_area();
            MonitorWorkArea {
                x: work_area.position.x,
                y: work_area.position.y,
                width: work_area.size.width,
                height: work_area.size.height,
                scale_factor: monitor.scale_factor(),
            }
        })
        .collect()
}

/// SS-092: size and place the console window before it is first shown.
///
/// `tauri.conf.json` asks for 1920x1080, which is a preference and not a
/// promise: on a smaller or scaled display that is larger than the screen, and
/// the window used to open that way every launch with its corners off the
/// display. The configured size is read back from the window itself so the
/// config stays the single place it is written down.
///
/// The window is configured hidden and shown here, so the operator never sees
/// it open oversized and snap back. Every path through this function shows the
/// window, including the ones that fail: a console that is the wrong size is a
/// nuisance, and a console that never appears is a dead app.
fn restore_main_window_geometry(app: &tauri::AppHandle, window: &tauri::WebviewWindow) {
    let scale = window.scale_factor().unwrap_or(1.0);
    let scale = if scale > 0.0 { scale } else { 1.0 };
    let (preferred_width, preferred_height) = match window.inner_size() {
        Ok(size) => (f64::from(size.width) / scale, f64::from(size.height) / scale),
        Err(_) => (1920.0, 1080.0),
    };

    let monitors = monitor_work_areas(window);
    let primary = window.primary_monitor().ok().flatten().map(|monitor| {
        let work_area = monitor.work_area();
        MonitorWorkArea {
            x: work_area.position.x,
            y: work_area.position.y,
            width: work_area.size.width,
            height: work_area.size.height,
            scale_factor: monitor.scale_factor(),
        }
    });

    let target = restore_or_fit(
        read_saved_geometry(app),
        &monitors,
        primary.as_ref().or_else(|| monitors.first()),
        preferred_width,
        preferred_height,
    );

    if let Err(error) = window.set_size(tauri::LogicalSize::new(target.width, target.height)) {
        eprintln!("[window] could not size the console window: {error}");
    }
    if let Err(error) = window.set_position(tauri::LogicalPosition::new(target.x, target.y)) {
        eprintln!("[window] could not place the console window: {error}");
    }
    if let Err(error) = window.show() {
        eprintln!("[window] could not show the console window: {error}");
    }
}

/// Read the window's current geometry in logical units, for saving.
fn current_geometry(window: &tauri::WebviewWindow) -> Option<SavedGeometry> {
    let scale = window.scale_factor().ok()?;
    let scale = if scale > 0.0 { scale } else { 1.0 };
    let size = window.inner_size().ok()?;
    let position = window.outer_position().ok()?;
    Some(SavedGeometry {
        x: f64::from(position.x) / scale,
        y: f64::from(position.y) / scale,
        width: f64::from(size.width) / scale,
        height: f64::from(size.height) / scale,
    })
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(SidecarState(Mutex::new(None)))
        .manage(WindowGeometryState::default())
        .manage(song_search::SongSearchRegistry::default())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        // The projector-output window is created lazily from the frontend
        // (WebviewWindow, not declared in tauri.conf.json), so granting camera
        // permission has to happen on page load rather than in `setup`.
        .on_page_load(|webview, _payload| {
            #[cfg(target_os = "linux")]
            commands::camera::allow_camera_permission(webview);
        })
        .setup(|app| {
            if let Err(error) = media_import::clean_interrupted_jobs(app.handle()) {
                eprintln!("[media-import] could not clean interrupted jobs: {error}");
            }
            let video_cache_dir = app.path().app_config_dir()?.join("video-cache");
            let video_cache_dir = video_cache_dir.to_string_lossy().into_owned();
            let managed_video_dir = app.path().app_data_dir()?.join("media").join("videos").join("assets");
            let managed_video_dir = managed_video_dir.to_string_lossy().into_owned();
            let managed_audio_dir = app.path().app_data_dir()?.join("media").join("audio").join("assets");
            let managed_audio_dir = managed_audio_dir.to_string_lossy().into_owned();
            let window_handle = app.handle().clone();
            if let Some(window) = app.get_webview_window("main") {
                restore_main_window_geometry(app.handle(), &window);
                let geometry_window = window.clone();
                window.on_window_event(move |event| {
                    match event {
                        // SS-092: remember where the operator put the window.
                        // Kept in memory here and written once on close.
                        WindowEvent::Moved(_) | WindowEvent::Resized(_) => {
                            if let Some(geometry) = current_geometry(&geometry_window) {
                                if let Ok(mut held) =
                                    window_handle.state::<WindowGeometryState>().0.lock()
                                {
                                    *held = Some(geometry);
                                }
                            }
                        }
                        WindowEvent::CloseRequested { api, .. } => {
                            api.prevent_close();
                            let saved = window_handle
                                .state::<WindowGeometryState>()
                                .0
                                .lock()
                                .ok()
                                .and_then(|held| *held)
                                .or_else(|| current_geometry(&geometry_window));
                            if let Some(geometry) = saved {
                                write_saved_geometry(&window_handle, geometry);
                            }
                            if let Some(projector) = window_handle.get_webview_window("projector-output") {
                                let _ = projector.close();
                            }
                            let _ = window_handle.emit("app://close-requested", ());
                        }
                        _ => {}
                    }
                });
            }

            spawn_sidecar(app, &video_cache_dir, &managed_video_dir, &managed_audio_dir)?;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::app::greet,
            commands::display::list_display_info,
            commands::display::place_projector_window,
            commands::app::check_sidecar_health,
            commands::media::stage_template_video,
            commands::media::read_template_image_file,
            commands::media::import_overlay_png,
            commands::media::create_media_thumbnail,
            audio_import::import_audio_asset,
            audio_import::get_audio_waveform,
            media_import::import_video_asset,
            media_import::get_ready_video_asset,
            media_import::cancel_video_import,
            commands::keyring::load_provider_key,
            commands::keyring::save_provider_key,
            song_search::start_song_search,
            song_search::cancel_song_search,
            commands::bible::import_bible_file,
            commands::settings::load_template_themes,
            commands::settings::save_template_themes,
            commands::settings::load_app_settings,
            commands::settings::save_app_settings,
            commands::app::save_text_file,
            commands::app::close_app
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit) {
                if let Some(projector) = app.get_webview_window("projector-output") {
                    let _ = projector.close();
                }
                stop_sidecar(&app.state::<SidecarState>());
            }
        });
}
