#!/usr/bin/env python3
"""CodexSwapper desktop entry point (pywebview + Edge WebView2)."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

import webview

from backend import SwapperAPI, apply_windows_titlebar_theme, get_system_is_dark, resource_path


def main() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CodexSwapper.Desktop.App")
        except Exception:
            pass

    api = SwapperAPI()
    ui_index = resource_path("ui/index.html")
    icon_ico = resource_path("app_icon.ico")

    settings = api._load_settings()
    theme = settings.get("theme", "dark")
    is_dark = get_system_is_dark() if theme == "system" else (theme != "light")
    bg_color = "#000000" if theme == "oled" else ("#FFFFFF" if not is_dark else "#0A0B0E")

    window = webview.create_window(
        title="CodexSwapper",
        url=str(ui_index),
        js_api=api,
        width=880,
        height=580,
        min_size=(340, 420),
        background_color=bg_color,
        text_select=False,
    )
    api.attach_window(window)

    def on_shown() -> None:
        apply_windows_titlebar_theme(window, is_dark)

    window.events.shown += on_shown

    webview.start(
        gui="edgechromium",
        icon=str(icon_ico) if icon_ico.exists() else None,
        debug=False,
    )


if __name__ == "__main__":
    main()
