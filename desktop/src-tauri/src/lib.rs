mod commands;
mod dpapi;
mod redact;
mod runner;
mod store;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            commands::get_doctor,
            commands::get_config,
            commands::update_config,
            commands::get_history,
            commands::remove_history,
            commands::start_build,
            commands::submit_resolve,
            commands::run_project_verify,
            commands::read_text_file,
            commands::read_json_file,
            commands::open_in_shell,
            commands::reveal_in_folder,
        ])
        .run(tauri::generate_context!())
        .expect("error while running PinSeal workbench");
}
