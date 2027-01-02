// 데스크톱 화면에 없는 설정은 웹에서 연다. 화면 코드(WebView)는 주소를 갖지 않고 경로만 넘기며,
// 주소 조립과 브라우저 실행은 여기서 허용 목록으로 제한한다.
use crate::native_session::PUBLIC_GATEWAY;

const ALLOWED_PATHS: &[&str] = &[
    "/settings/license",
    "/settings/model-connections",
    "/organization/join",
    "/settings/organization",
    "/admin",
    "/organization-admin",
    "/settings/tts-engines",
    "/settings/knowledge-connectors",
    "/settings/answer-comparison",
    "/settings/mcp-connections",
    "/settings/account",
    "/operations",
    "/notifications",
];

pub fn web_settings_url(path: &str) -> Option<String> {
    ALLOWED_PATHS.contains(&path).then(|| format!("{PUBLIC_GATEWAY}{path}"))
}

#[tauri::command]
pub fn open_web_settings(path: String) -> Result<(), String> {
    let url = web_settings_url(&path).ok_or_else(|| "WEB_SETTINGS_PATH_INVALID".to_owned())?;
    open_in_browser(&url).map_err(|_| "WEB_SETTINGS_OPEN_FAILED".to_owned())
}

#[cfg(windows)]
fn open_in_browser(url: &str) -> std::io::Result<()> {
    std::process::Command::new("rundll32").args(["url.dll,FileProtocolHandler", url]).spawn().map(|_| ())
}

#[cfg(target_os = "macos")]
fn open_in_browser(url: &str) -> std::io::Result<()> {
    std::process::Command::new("open").arg(url).spawn().map(|_| ())
}

#[cfg(all(unix, not(target_os = "macos")))]
fn open_in_browser(url: &str) -> std::io::Result<()> {
    std::process::Command::new("xdg-open").arg(url).spawn().map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allowed_path_becomes_gateway_url() {
        assert_eq!(web_settings_url("/settings/license").as_deref(), Some("https://daon2-user.sinsan.kr/settings/license"));
        assert_eq!(web_settings_url("/notifications").as_deref(), Some("https://daon2-user.sinsan.kr/notifications"));
    }

    #[test]
    fn other_paths_are_refused() {
        for path in ["", "/", "/settings", "//evil.example", "/settings/license?x=1", "https://evil.example", "/admin/../x"] {
            assert_eq!(web_settings_url(path), None, "{path}");
        }
    }
}
