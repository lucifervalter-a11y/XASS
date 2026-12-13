from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import platform
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tempfile
import webbrowser
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
from tkinter import ttk
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from desktop_widgets import (
    ACCENT, ACCENT_SOFT, AMBER, BG, CARD, FIELD, GREEN, HOVER, LINE, MUTED, RED, SIDEBAR, TEXT,
    EmptyState, ModernButton, NavButton, RoundedPanel, icon_badge, page_header,
    winui_font, WinUICard, winui_badge,
)
CARD_HOVER = HOVER
ACCENT_HOVER = ACCENT_SOFT

try:
    import winui_frame
except ModuleNotFoundError:
    try:
        from pc_client import winui_frame
    except ModuleNotFoundError:
        winui_frame = None
from desktop_home import build_home
from desktop_music import build_music
from music_player import MusicPlayer
from desktop_sections import build_connection, build_updates, build_commands

try:
    from themes import (
        ALL_THEMES, THEME_CYBER, THEME_TOKYO, THEME_NORDIC, THEME_MATRIX, THEME_CLASSIC,
        THEME_ALIASES, apply_theme_colors, get_theme, resolve_theme_name,
    )
    from hermes_client import (
        DEFAULT_HERMES_URL, check_hermes_status, send_hermes_prompt,
    )
except ModuleNotFoundError:
    from pc_client.themes import (
        ALL_THEMES, THEME_CYBER, THEME_TOKYO, THEME_NORDIC, THEME_MATRIX, THEME_CLASSIC,
        THEME_ALIASES, apply_theme_colors, get_theme, resolve_theme_name,
    )
    from pc_client.hermes_client import (
        DEFAULT_HERMES_URL, check_hermes_status, send_hermes_prompt,
    )

import psutil

try:
    import pystray
    from PIL import Image
except ImportError:  # Source checkout can still run before optional UI deps are installed.
    pystray = None
    Image = None

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    DND_FILES = None
    TkinterDnD = None

from client_agent import (
    claim_pair_code,
    discover_backend_url,
    ensure_minimal_defaults,
    load_config,
    normalize_server_url,
    require_secret_transport,
    save_config,
)
from e2e_crypto import can_seal, ensure_agent_keys
from secret_store import cipher_label
from client_update import (
    DATA_ROOT,
    UPDATE_MARKER,
    UPDATE_RESULT,
    current_revision,
    current_version,
    download_installer_update,
    download_update,
    is_installer_build,
    launch_installer_update,
    launch_update_helper,
    load_agent_status,
    load_update_state,
    update_in_progress,
    update_operation,
    write_agent_status,
)
from connection_file import ConnectionProfile, load_connection_file, parse_connection_text
from archive_store import archive_root, archive_status, cleanup_archive, conversation_rows
from network_client import create_http_client
from transcription_worker import read_status_file as read_transcription_status, status_text as transcription_status_text
from remote_tools import ROOT_LABELS, clipboard_get, list_files
try:
    from runtime_state import acquire_single_instance, append_log, configure_utf8_logging, read_log_tail
except ModuleNotFoundError:
    from pc_client.runtime_state import acquire_single_instance, append_log, configure_utf8_logging, read_log_tail

ROOT = Path(__file__).resolve().parent
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
LOG_DRAIN_BATCH = 64
LOG_DRAIN_IDLE_MS = 120
LOG_DRAIN_BACKLOG_MS = 16


def miniapp_entry_url(server: str, config: Any) -> str:
    """Use the server's canonical web origin, never send an agent key to a browser."""
    if not isinstance(config, dict):
        raise ValueError("Invalid web configuration")
    candidate = str(config.get("web_app_url") or "").strip()
    if not candidate:
        host = str(config.get("domain") or "").strip()
        if not host or any(char in host for char in "/\\?#@"):
            raise ValueError("Web origin is not configured")
        requirements = config.get("requirements") or {}
        if not isinstance(requirements, dict):
            raise ValueError("Invalid web requirements")
        scheme = "https" if requirements.get("https") is True else urlsplit(server).scheme
        candidate = f"{scheme}://{host}/miniapp.php?standalone=1"
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in candidate):
        raise ValueError("Invalid web application URL")
    parsed = urlsplit(candidate)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("Invalid web application URL")
    # Accessing .port performs urllib's numeric/range validation; :0 and an empty
    # explicit port are not usable public origins either.
    if parsed.netloc.endswith(":") or parsed.port == 0:
        raise ValueError("Invalid web application port")
    # No arbitrary query, path or fragment from a remote response enters the browser.
    return urlunsplit((parsed.scheme, parsed.netloc, "/miniapp.php", "standalone=1", ""))


def connection_snapshot(
    payload: dict[str, Any] | None,
    *,
    active_pid: int,
    started_at: float = 0,
    interval_sec: float = 30,
    now: float | None = None,
) -> dict[str, Any]:
    """A status file is evidence of a live connection only while it is fresh."""
    now = time.time() if now is None else now
    try:
        report = payload if isinstance(payload, dict) else {}
        updated_at = float(report.get("updated_at") or 0)
        status_pid = int(report.get("process_id") or 0)
        interval = max(5.0, float(interval_sec))
        latency = float(report.get("latency_ms") or 0)
        if not all(math.isfinite(value) for value in (updated_at, interval, latency)):
            raise ValueError("invalid status number")
    except (ValueError, TypeError, OverflowError):
        return {"state": "connecting", "age": None, "latency_ms": 0}
    if not active_pid or status_pid != active_pid or updated_at <= 0 or updated_at < started_at or updated_at > now + 5:
        return {"state": "connecting", "age": None, "latency_ms": 0}
    age = max(0, int(now - updated_at))
    state = str(report.get("state") or "connecting").lower()
    if age > max(45, interval * 3 + 15):
        state = "stale"
    return {"state": state, "age": age, "latency_ms": max(0, latency)}


class ArchiveSnapshotJob:
    """Read archive metadata and SQLite rows without blocking Tk."""

    def __init__(self, config: dict[str, Any], *, limit: int = 500) -> None:
        self.done = threading.Event()
        self.status: dict[str, Any] = {}
        self.rows: list[dict[str, Any]] = []
        self.error = ""
        self.thread = threading.Thread(
            target=self._run,
            args=(dict(config), max(1, min(int(limit), 2000))),
            name="xass-archive-view",
            daemon=True,
        )
        self.thread.start()

    def _run(self, config: dict[str, Any], limit: int) -> None:
        try:
            self.status = archive_status(config)
            self.rows = conversation_rows(config, limit)
        except Exception as exc:
            self.error = str(exc)[:500]
        finally:
            self.done.set()


class ArchiveCleanupJob:
    """Apply archive cleanup policy away from the Tk event loop."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.done = threading.Event()
        self.result = {"removed_files": 0, "freed_bytes": 0}
        self.error = ""
        self.thread = threading.Thread(
            target=self._run,
            args=(dict(config),),
            name="xass-archive-cleanup",
            daemon=True,
        )
        self.thread.start()

    def _run(self, config: dict[str, Any]) -> None:
        try:
            self.result = cleanup_archive(config, force=True)
        except Exception as exc:
            self.error = str(exc)[:500]
        finally:
            self.done.set()


class ResponsiveColumns(tk.Frame):
    """Keep panels readable at normal Windows zoom and narrow window widths."""

    def __init__(self, parent: tk.Misc, *, breakpoint: int = 850, **options: Any) -> None:
        super().__init__(parent, **options)
        self.breakpoint = breakpoint
        self.panels: list[tk.Widget] = []
        self._wide: bool | None = None
        self.bind("<Configure>", self._arrange)

    def add(self, panel: tk.Widget) -> None:
        self.panels.append(panel)
        self._wide = None
        self._arrange()

    def _arrange(self, _event: Any = None) -> None:
        wide = self.winfo_width() >= self.breakpoint
        if wide == self._wide:
            return
        self._wide = wide
        for column in range(len(self.panels)):
            self.columnconfigure(column, weight=1 if wide or column == 0 else 0, uniform="panels" if wide else "")
        for index, panel in enumerate(self.panels):
            panel.grid(
                row=0 if wide else index,
                column=index if wide else 0,
                sticky="nsew",
                padx=(0 if index == 0 or not wide else 8, 0 if index == len(self.panels) - 1 or not wide else 8),
                pady=(0, 0 if wide or index == len(self.panels) - 1 else 16),
            )


class DarkScrolledText(tk.Frame):
    """Text widget with a themeable, dark scrollbar."""

    def __init__(self, parent: tk.Misc, **options: Any) -> None:
        background = str(options.get("bg") or CARD)
        super().__init__(parent, bg=background, highlightthickness=0, borderwidth=0)
        self.text = tk.Text(self, **options)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.text.yview, style="XASS.Vertical.TScrollbar")
        self.text.configure(yscrollcommand=self.vbar.set)
        self.vbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

    def insert(self, *args: Any, **kwargs: Any) -> Any:
        return self.text.insert(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        return self.text.delete(*args, **kwargs)

    def see(self, *args: Any, **kwargs: Any) -> Any:
        return self.text.see(*args, **kwargs)

    def configure(self, cnf: Any = None, **kwargs: Any) -> Any:
        if not hasattr(self, "text"):
            return super().configure(cnf, **kwargs)
        return self.text.configure(cnf, **kwargs)

    config = configure


def _configure_windows_process() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("XASS.Desktop.Agent")
    except Exception:
        pass
    if winui_frame is not None:
        winui_frame.configure_winui_dpi_awareness(None)
    else:
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass


def _resource_path(relative: str) -> Path:
    return RESOURCE_ROOT / relative


class XassDesktop:
    def __init__(self, root: tk.Tk, *, minimized: bool = False, preview: bool = False) -> None:
        self.root = root
        self.preview = preview
        self._install_after_guard()
        if winui_frame is not None:
            winui_frame.configure_winui_dpi_awareness(self.root)
        self.root.title("XASS — предпросмотр" if preview else "XASS")
        screen_width = max(960, self.root.winfo_screenwidth())
        screen_height = max(700, self.root.winfo_screenheight())
        width = min(1520, max(1040, screen_width - 100))
        height = min(940, max(700, screen_height - 90))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(900, 620)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.option_add("*Font", winui_font("body", 10))
        self.root.after(100, self._style_window_frame)
        self.root.option_add("*Scrollbar.background", CARD_HOVER)
        self.root.option_add("*Scrollbar.troughColor", BG)
        self.root.option_add("*Scrollbar.activeBackground", ACCENT)
        self.root.option_add("*Scrollbar.borderWidth", 0)
        self.root.option_add("*Scrollbar.width", 8)
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "XASS.Vertical.TScrollbar",
            gripcount=0,
            background=CARD_HOVER,
            darkcolor=CARD_HOVER,
            lightcolor=CARD_HOVER,
            troughcolor=BG,
            bordercolor=BG,
            arrowcolor=MUTED,
            relief="flat",
            width=8,
        )
        style.map("XASS.Vertical.TScrollbar", background=[("active", ACCENT)])
        style.configure("XASS.Horizontal.TProgressbar", background=ACCENT, troughcolor=FIELD, bordercolor=FIELD, lightcolor=ACCENT, darkcolor=ACCENT, thickness=6)
        icon_path = _resource_path("assets/xass.ico")
        if icon_path.is_file():
            try:
                self.root.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass
        self.brand_image: tk.PhotoImage | None = None
        brand_path = _resource_path("assets/xass-icon.png")
        if brand_path.is_file():
            try:
                self.brand_image = tk.PhotoImage(file=str(brand_path)).subsample(10, 10)
            except tk.TclError:
                self.brand_image = None

        self.config = ensure_minimal_defaults({"server_url": "https://your-server.example", "source_name": "Мой компьютер"} if preview else load_config())
        if preview:
            self.config["archive_folder"] = str(Path(tempfile.gettempdir()) / f"xass-preview-{os.getpid()}")
        self.config["desktop_managed"] = True
        self.process: subprocess.Popen[str] | None = None
        self.external_agent_pid = 0
        self._external_agent_started_at = 0.0
        self._agent_started_at = 0.0
        self._start_after_id: str | None = None
        self._closing = False
        self._hidden_to_tray = False
        self._restart_failures: list[float] = []
        self._update_checking = False
        self._pairing = False
        self._connection_checking = False
        self._update_notice = ""
        self._archive_cancel = threading.Event()
        self._archive_moving = False
        self._archive_cleanup_running = False
        self._archive_cleanup_generation = 0
        self._archive_poll: str | None = None
        self._archive_render_after: str | None = None
        self._archive_cleanup_poll: str | None = None
        self.tray_icon: Any | None = None
        self._expected_stop_pids: set[int] = set()
        self.log_queue: queue.Queue[str] = queue.Queue()
        self._log_persist_queue: queue.Queue[str | None] = queue.Queue(maxsize=2048)
        self._log_persist_thread: threading.Thread | None = None
        self.history: list[str] = []
        self._home_events_refresh_after: str | None = None
        self.current_view = "overview"
        self.nav_buttons: dict[str, NavButton] = {}
        self._seen_reveal: int | None = None

        self.server_var = tk.StringVar(value=str(self.config.get("server_url") or "http://127.0.0.1:8001"))
        self.name_var = tk.StringVar(value=str(self.config.get("source_name") or socket.gethostname()))
        self.owner_var = tk.StringVar(value=str(self.config.get("owner_name") or "red!"))
        self.pair_var = tk.StringVar()
        self.interval_var = tk.StringVar(value=str(self.config.get("interval_sec") or 30))
        self.auto_update_var = tk.BooleanVar(value=bool(self.config.get("auto_update", True)))
        self.transcription_var = tk.BooleanVar(value=bool(self.config.get("transcription_enabled", False)))
        self.transcription_state_var = tk.StringVar(value="")
        self._transcription_error = False
        self._transcription_retry: Any | None = None
        self.archive_folder_var = tk.StringVar(value=str(self.config.get("archive_folder") or archive_root(self.config)))
        self.archive_max_gb_var = tk.StringVar(value=str(self.config.get("archive_max_gb") or ""))
        self.archive_retention_days_var = tk.StringVar(value=str(self.config.get("archive_retention_days") or ""))
        self.archive_state_var = tk.StringVar(value="Локальный архив ещё не синхронизирован")
        self.connection_var = tk.StringVar(value="Остановлен")
        self.last_seen_var = tk.StringVar(value="Ожидаем первый ответ")
        self.latency_var = tk.StringVar(value="—")
        self.agent_version_var = tk.StringVar(value=current_version())
        self.agent_pid_var = tk.StringVar(value="—")
        self.update_state_var = tk.StringVar(value="Готово к проверке")
        self.update_detail_var = tk.StringVar(value="Проверяйте обновления вручную или включите автоматическую установку в настройках.")
        self.last_error_var = tk.StringVar(value="Ошибок нет")
        self.server_state_var = tk.StringVar(value="Не проверен")
        self.import_status_var = tk.StringVar(value="Выберите файл .xass, скачанный в Telegram Mini App")
        self.status_color = AMBER
        self.cpu_var = tk.StringVar(value="—")
        self.memory_var = tk.StringVar(value="—")
        self.disk_var = tk.StringVar(value="—")
        self.memory_detail_var = tk.StringVar(value="—")
        self.disk_detail_var = tk.StringVar(value="—")
        self.uptime_var = tk.StringVar(value="—")
        self.local_time_var = tk.StringVar(value="—")
        self.metric_bars: dict[str, tuple[tk.Canvas, int]] = {}
        self._process_rows: list[dict[str, Any]] = []
        self._process_sampling = False
        self._process_sampled_at = 0.0
        self._metrics_results: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        self._metrics_sampling = False

        self.theme_var = tk.StringVar(value=str(self.config.get("theme") or THEME_CYBER))
        self.sync_server_theme_var = tk.BooleanVar(value=bool(self.config.get("sync_server_theme", True)))
        self.hermes_url_var = tk.StringVar(value=str(self.config.get("hermes_url") or DEFAULT_HERMES_URL))
        self._hermes_online: bool = False
        self._last_hermes_check: float = 0.0
        self._hermes_dialog: Any | None = None
        self._hermes_status_text_var = tk.StringVar(value="Проверка связи…")

        # Apply initial theme palette to desktop modules before building UI shell
        apply_theme_colors(self.theme_var.get())

        self._build_shell()
        if not preview:
            self._log_persist_thread = threading.Thread(
                target=self._persist_logs,
                name="xass-desktop-log-writer",
                daemon=True,
            )
            self._log_persist_thread.start()
        self.set_theme(self.theme_var.get(), save=False, initial=True)
        if not preview:
            self._setup_tray()
        self.show_view("overview" if self.config.get("api_key") or preview else "connection")
        self.root.after(120, self._drain_logs)
        self.root.after(450, self._refresh_agent_status)
        self.root.after(700, self._refresh_update_status)
        self.root.after(220, self._refresh_local_metrics)
        self.root.after(900, self._refresh_transcription_status)
        if preview:
            self._set_status("Предпросмотр", ACCENT)
            self.last_seen_var.set("Агент не запущен в режиме предпросмотра")
            self.server_state_var.set("Без подключения")
        else:
            self._schedule_start(250)
        if minimized:
            self.root.after(900, self.close)

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        *,
        kind: str = "secondary",
        width: int | None = None,
    ) -> ModernButton:
        palette = {
            "primary": (ACCENT, "#11121a", ACCENT_HOVER),
            "secondary": (CARD_HOVER, TEXT, "#41414a"),
            "ghost": (CARD, MUTED, CARD_HOVER),
            "danger": ("#2b1720", "#ffadb7", "#3a1b26"),
        }
        background, foreground, active = palette[kind]
        button = ModernButton(
            parent,
            text=text,
            command=command,
            bg=background,
            fg=foreground,
            activebackground=active,
            activeforeground=foreground,
            relief="flat",
            borderwidth=0,
            padx=18,
            pady=10,
            cursor="hand2",
            font=("Segoe UI Semibold", 10),
            width=width or 0,
            border_color=LINE if kind == "secondary" else background,
            disabledforeground=MUTED,
        )
        return button

    def _card(self, parent: tk.Misc, *, padding: int = 20, border_color: str = LINE) -> tk.Frame:
        parent_bg = getattr(parent, "cget", lambda k: BG)("bg")
        return RoundedPanel(
            parent,
            bg=CARD,
            parent_bg=parent_bg,
            padx=padding,
            pady=padding,
            border_color=border_color,
            radius=12,
        )

    def _style_window_frame(self) -> None:
        """Apply WinUI 3 window framing: Mica Alt/Acrylic, rounded corners, theme border & caption."""
        if os.name != "nt":
            return
        try:
            theme_name = self.theme_var.get() if hasattr(self, "theme_var") else None
            if winui_frame is not None:
                winui_frame.apply_winui_window_styling(self.root, theme_name=theme_name)
            else:
                self.root.update_idletasks()
                hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2) or ctypes.windll.user32.GetParent(self.root.winfo_id())
                setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
                setter.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
                pal = get_theme(theme_name)
                caption_color = int(pal.get("DWM_CAPTION", "0x00181414"), 16)
                for attribute, value in ((20, 1), (35, caption_color), (36, 0x00F7F5F5), (33, 2), (38, 4)):
                    setting = ctypes.c_int(value)
                    setter(hwnd, attribute, ctypes.byref(setting), ctypes.sizeof(setting))
        except (AttributeError, OSError, tk.TclError):
            pass  # Older Windows keeps its native non-client frame.

    @staticmethod
    def _style_scrolled_text(widget: DarkScrolledText) -> None:
        try:
            widget.vbar.configure(style="XASS.Vertical.TScrollbar")
        except (AttributeError, tk.TclError):
            pass

    def _build_shell(self) -> None:
        shell = tk.Frame(self.root, bg=BG)
        shell.pack(fill="both", expand=True)

        # Keep the navigation's physical size stable across Windows DPI modes.
        # A fixed 252-pixel rail clips the longer localized labels once Tk's
        # point fonts scale to 150% or 200%.
        try:
            sidebar_width = max(252, int(round(self.root.winfo_fpixels("2.625i"))))
        except tk.TclError:
            sidebar_width = 252
        self.sidebar = tk.Frame(shell, bg=SIDEBAR, width=sidebar_width)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        brand = tk.Frame(self.sidebar, bg=SIDEBAR)
        brand.pack(fill="x", padx=18, pady=(18, 10))
        if self.brand_image is not None:
            tk.Label(brand, image=self.brand_image, bg=SIDEBAR, borderwidth=0).pack(side="left", padx=(0, 10))
        brand_copy = tk.Frame(brand, bg=SIDEBAR)
        brand_copy.pack(side="left", anchor="center")
        tk.Label(brand_copy, text="XASS", bg=SIDEBAR, fg=TEXT, font=("Segoe UI Semibold", 20)).pack(anchor="w")
        tk.Label(brand_copy, text="для Windows", bg=SIDEBAR, fg="#8d8d9a", font=("Segoe UI", 9)).pack(anchor="w", pady=(1, 0))
        tk.Frame(self.sidebar, bg="#2a2a34", height=1).pack(fill="x", padx=18, pady=(2, 6))

        # Reserve the header/footer while the navigation itself can scroll.
        # Point fonts grow with Windows DPI; fixed-height packing otherwise
        # removes the last actions entirely in a compact window.
        navigation = tk.Frame(self.sidebar, bg=SIDEBAR, height=1)
        navigation.pack(fill="both", expand=True)
        self.navigation_canvas = tk.Canvas(navigation, bg=SIDEBAR, height=1, width=1,
                                           highlightthickness=0, borderwidth=0)
        navigation_scrollbar = ttk.Scrollbar(navigation, orient="vertical",
                                             command=self.navigation_canvas.yview,
                                             style="XASS.Vertical.TScrollbar")
        navigation_scrollbar.pack(side="right", fill="y")
        self.navigation_canvas.pack(side="left", fill="both", expand=True)
        self.navigation_canvas.configure(yscrollcommand=navigation_scrollbar.set)
        self.navigation_content = tk.Frame(self.navigation_canvas, bg=SIDEBAR)
        self.navigation_window = self.navigation_canvas.create_window(
            (0, 0), window=self.navigation_content, anchor="nw")
        self.navigation_content.bind("<Configure>", self._on_navigation_content_configure)
        self.navigation_canvas.bind("<Configure>", self._on_navigation_canvas_configure)

        palette = get_theme(getattr(self, "theme_var", None) and self.theme_var.get())
        groups = (
            ("Управление", (
                ("overview", "Главный экран", "home"),
                ("computer", "Этот компьютер", "monitor"),
                ("connection", "Подключение", "link"),
            )),
            ("Агент AI", (
                ("hermes", "XASS AI", "terminal"),
            )),
            ("Библиотека", (
                ("files", "Файлы", "folder"),
                ("music", "Музыка", "music"),
                ("archive", "Архив", "archive"),
            )),
            ("Система", (
                ("journal", "Журнал", "journal"),
                ("updates", "Обновления", "update"),
                ("settings", "Настройки", "settings"),
            )),
        )
        for index, (group, items) in enumerate(groups):
            tk.Label(
                self.navigation_content,
                text=group.upper(),
                bg=SIDEBAR,
                fg="#8d8d9a",
                font=winui_font("caption_strong", 8),
                anchor="w",
            ).pack(fill="x", padx=22, pady=((8 if index else 2), 2))
            for key, label, icon in items:
                button = NavButton(
                    self.navigation_content,
                    text=label,
                    icon=icon,
                    command=lambda item=key: self.show_view(item),
                    anchor="w",
                    bg=SIDEBAR,
                    fg=palette.get("NAV_FG", "#a3a3b0"),
                    activebackground=palette.get("NAV_ACTIVE_BG", "#2a2a34"),
                    activeforeground=TEXT,
                    selectedbackground=palette.get("NAV_SELECTED_BG", "#24242e"),
                    parent_bg=SIDEBAR,
                    relief="flat",
                    borderwidth=0,
                    padx=14,
                    pady=8,
                    cursor="hand2",
                    font=winui_font("body_strong", 11),
                    icon_size=20,
                    radius=6,
                )
                button.pack(fill="x", padx=10, pady=1)
                button.bind("<FocusIn>", lambda _event, item=button: self._reveal_navigation(item), add="+")
                self.nav_buttons[key] = button

        self.sidebar.configure(width=sidebar_width)

        footer = tk.Frame(self.sidebar, bg=SIDEBAR)
        footer.pack(side="bottom", fill="x", padx=12, pady=(6, 12))
        sidebar_card = palette.get("SIDEBAR_CARD", "#1c1c24")
        sidebar_border = palette.get("SIDEBAR_BORDER", "#2e2e3a")
        chip = RoundedPanel(footer, bg=sidebar_card, parent_bg=SIDEBAR, radius=12, padx=12, pady=10, border_color=sidebar_border)
        self.sidebar_chip = chip
        chip.pack(fill="x")
        status_row = tk.Frame(chip, bg="#1c1c24")
        status_row.pack(fill="x")
        self.side_dot = tk.Label(status_row, text="●", bg="#1c1c24", fg=self.status_color, font=("Segoe UI", 10))
        self.side_dot.pack(side="left")
        self.side_status = tk.Label(
            status_row,
            textvariable=self.connection_var,
            bg="#1c1c24",
            fg=TEXT,
            font=("Segoe UI Semibold", 10),
            wraplength=168,
            justify="left",
        )
        self.side_status.pack(side="left", padx=(7, 0))
        tk.Label(chip, text=f"{current_version()}  ·  Windows", bg="#1c1c24", fg="#8d8d9a", font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 0))

        tk.Frame(shell, bg="#2a2a34", width=1).pack(side="left", fill="y")
        body = tk.Frame(shell, bg=BG)
        body.pack(side="left", fill="both", expand=True)
        self.body_canvas = tk.Canvas(body, bg=BG, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(
            body,
            orient="vertical",
            command=self.body_canvas.yview,
            style="XASS.Vertical.TScrollbar",
        )
        self.body_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.body_canvas.pack(side="left", fill="both", expand=True)
        self.content = tk.Frame(self.body_canvas, bg=BG, padx=28, pady=22)
        self.content_window = self.body_canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._on_content_configure)
        self.body_canvas.bind("<Configure>", self._on_canvas_configure)
        self.root.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self.root.bind("<Configure>", self._on_window_resize, add="+")

    def _on_navigation_content_configure(self, _event: tk.Event[Any]) -> None:
        self.navigation_canvas.configure(scrollregion=self.navigation_canvas.bbox("all"))

    def _on_navigation_canvas_configure(self, event: tk.Event[Any]) -> None:
        self.navigation_canvas.itemconfigure(self.navigation_window, width=max(1, event.width))

    def _reveal_navigation(self, button: tk.Widget) -> None:
        canvas = self.navigation_canvas
        top = canvas.canvasy(0)
        bottom = top + canvas.winfo_height()
        start, end = button.winfo_y(), button.winfo_y() + button.winfo_height()
        target = start if start < top else end - canvas.winfo_height() if end > bottom else None
        if target is not None:
            canvas.yview_moveto(max(0, target) / max(1, self.navigation_content.winfo_height()))

    def _on_window_resize(self, event: tk.Event[Any]) -> None:
        if event.widget is self.root:
            padding = 6 if event.height < 700 else 8 if event.height < 820 else 10
            if padding != getattr(self, "_navigation_padding", None):
                self._navigation_padding = padding
                for button in self.nav_buttons.values():
                    button.configure(pady=padding)

    def _on_content_configure(self, _event: tk.Event[Any]) -> None:
        bounds = self.body_canvas.bbox("all")
        if bounds != getattr(self, "_scroll_bounds", None):
            self._scroll_bounds = bounds
            self.body_canvas.configure(scrollregion=bounds)

    def _on_canvas_configure(self, event: tk.Event[Any]) -> None:
        width = max(1, event.width)
        if width != getattr(self, "_content_width", None):
            self._content_width = width
            self.body_canvas.itemconfigure(self.content_window, width=width)

    def _on_mousewheel(self, event: tk.Event[Any]) -> None:
        widget = event.widget
        ancestor = widget
        while ancestor is not None and ancestor is not self.sidebar:
            ancestor = getattr(ancestor, "master", None)
        if ancestor is self.sidebar:
            if self.navigation_canvas.yview() != (0.0, 1.0) and event.delta:
                steps = max(1, min(10, int(abs(event.delta) / 120)))
                self.navigation_canvas.yview_scroll(-steps if event.delta > 0 else steps, "units")
            return
        # Text panes keep their own scroll position; all other content scrolls
        # the page even when the cursor is above a card, label or input.
        if isinstance(widget, (tk.Text, tk.Listbox)):
            return
        while widget is not None and widget is not self.content:
            widget = getattr(widget, "master", None)
        if widget is self.content and self.body_canvas.yview() != (0.0, 1.0):
            steps = max(1, min(10, int(abs(event.delta) / 120)))
            self.body_canvas.yview_scroll(-steps if event.delta > 0 else steps, "units")

    def _clear_content(self) -> None:
        for widget in self.content.winfo_children():
            widget.destroy()

    def show_view(self, name: str) -> None:
        self._view_revision = int(getattr(self, "_view_revision", 0)) + 1
        for attr in ("_file_poll", "_file_render_after", "_archive_poll", "_archive_render_after"):
            callback = getattr(self, attr, None)
            if callback:
                try:
                    self.root.after_cancel(callback)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        self.current_view = name
        for key, button in self.nav_buttons.items():
            button.set_active(key == name or (key == "computer" and name == "commands"))
        self._clear_content()
        if name == "connection":
            self._build_connection()
        elif name == "commands":
            self._build_commands()
        elif name == "computer":
            self._build_computer()
        elif name == "files":
            self._build_files()
        elif name == "music":
            build_music(self)
        elif name == "archive":
            self._build_archive()
        elif name == "updates":
            self._build_updates()
        elif name == "settings":
            self._build_settings()
        elif name == "hermes":
            self._build_hermes()
        elif name in {"journal", "diagnostics"}:
            self._build_diagnostics()
        else:
            self._build_overview()
        self._wrap_labels(self.content)
        self.body_canvas.yview_moveto(0)

    def _wrap_labels(self, parent: tk.Misc) -> None:
        labels = []
        for widget in parent.winfo_children():
            if isinstance(widget, (tk.Label, tk.Checkbutton)) and (widget.cget("text") or widget.cget("textvariable")):
                if not getattr(widget, "_row_value", False):
                    labels.append(widget)
            self._wrap_labels(widget)
        if not labels:
            return
        parent._xass_wrap_labels = labels
        if getattr(parent, "_xass_wrap_bound", False):
            return
        parent._xass_wrap_bound = True

        def resize(event: Any = None) -> None:
            parent_width = event.width if event is not None else parent.winfo_width()
            padding = parent.winfo_pixels(parent.cget("padx"))
            width = max(80, parent_width - 2 * padding - 8)
            if width == getattr(parent, "_xass_wrap_width", None):
                return
            parent._xass_wrap_width = width
            for item in parent._xass_wrap_labels:
                if item.winfo_exists() and item.winfo_pixels(str(item.cget("wraplength") or 0)) != width:
                    item.configure(wraplength=width, justify="left")
        parent.bind("<Configure>", resize, add="+")

    @staticmethod
    def _flow_actions(parent: tk.Frame) -> None:
        buttons = list(parent.winfo_children())
        for button in buttons:
            button.pack_forget()
        def arrange(event: Any = None) -> None:
            available = max(1, parent.winfo_width())
            layout_key = (available, tuple(button.winfo_reqwidth() for button in buttons))
            if layout_key == getattr(parent, "_xass_actions_layout", None):
                return
            parent._xass_actions_layout = layout_key
            column, row, used = 0, 0, 0
            for button in buttons:
                width = button.winfo_reqwidth() + 10
                if used and used + width > available:
                    column, used, row = 0, 0, row + 1
                button.grid(row=row, column=column, sticky="w", padx=(0, 8), pady=(0, 8))
                column, used = column + 1, used + width
        parent.bind("<Configure>", arrange)
        parent.after_idle(arrange)

    def _header(self, title: str, subtitle: str, kicker: str = "") -> None:
        page_header(self.content, title, subtitle, kicker=kicker).pack(fill="x", pady=(2, 20))

    def _set_status(self, text: str, color: str) -> None:
        self.connection_var.set(text)
        self.status_color = color
        if hasattr(self, "side_dot") and self.side_dot.winfo_exists():
            self.side_dot.configure(fg=color)
        for attr in ("hero_dot", "header_dot", "hero_status"):
            widget = getattr(self, attr, None)
            if widget and widget.winfo_exists():
                widget.configure(fg=color)

    def open_miniapp(self) -> None:
        if self.preview:
            self.show_view("connection")
            return
        if getattr(self, "_opening_miniapp", False):
            return
        self._opening_miniapp = True
        server_input = str(self.config.get("server_url") or self.server_var.get())

        def worker() -> None:
            try:
                server = discover_backend_url(server_input)
                with create_http_client(server, timeout=8, trust_env=bool(self.config.get("trust_env_proxy", False))) as client:
                    response = client.get(f"{server.rstrip('/')}/api/pwa/config")
                    response.raise_for_status()
                    config = response.json()
                url = miniapp_entry_url(server, config)
                self.root.after(0, lambda: finish(url, ""))
            except Exception:
                self.root.after(0, lambda: finish("", "Не удалось получить адрес веб-приложения. Проверьте связь с сервером или откройте XASS через Telegram."))

        def finish(url: str, error: str) -> None:
            self._opening_miniapp = False
            if self._closing:
                return
            if error:
                messagebox.showerror("XASS", error, parent=self.root)
            else:
                webbrowser.open(url)

        threading.Thread(target=worker, daemon=True).start()

    def _summary_card(self, parent: tk.Misc, label: str, value: str | tk.StringVar, hint: str) -> tk.Frame:
        card = self._card(parent, padding=17)
        tk.Label(card, text=label.upper(), bg=CARD, fg=MUTED, font=("Segoe UI Semibold", 8)).pack(anchor="w")
        options: dict[str, Any] = {"bg": CARD, "fg": TEXT, "font": ("Segoe UI Semibold", 16)}
        if isinstance(value, tk.StringVar):
            options["textvariable"] = value
        else:
            options["text"] = value
        tk.Label(card, **options).pack(anchor="w", pady=(8, 3))
        tk.Label(card, text=hint, bg=CARD, fg=MUTED, font=("Segoe UI", 8), wraplength=190, justify="left").pack(anchor="w")
        return card

    def _build_overview(self) -> None:
        build_home(self)

    def _build_hermes(self) -> None:
        """Build the XASS AI health and protected prompt view."""
        top = page_header(self.content, "XASS AI", "Локальный ИИ-помощник и проверенное состояние установленной службы", kicker="AI")
        top.pack(fill="x", pady=(0, 20))

        # Status and overview banner
        banner = self._card(self.content, padding=18)
        banner.pack(fill="x", pady=(0, 16))

        b_top = tk.Frame(banner, bg=CARD)
        b_top.pack(fill="x")
        icon_badge(b_top, "terminal", size=24, color=ACCENT).pack(side="left", padx=(0, 14))
        b_info = tk.Frame(b_top, bg=CARD)
        b_info.pack(side="left", fill="x", expand=True)
        tk.Label(b_info, text="XASS AI", bg=CARD, fg=TEXT, font=winui_font("subtitle", 14)).pack(anchor="w")
        status_sub = tk.Frame(b_info, bg=CARD)
        status_sub.pack(anchor="w", pady=(3, 0))
        dot_color = GREEN if self._hermes_online else RED
        configured_url = self.hermes_url_var.get().strip() or DEFAULT_HERMES_URL
        dot_text = f"● В сети ({configured_url})" if self._hermes_online else "● Не в сети"
        self._hermes_view_dot = tk.Label(status_sub, text=dot_text, bg=CARD, fg=dot_color, font=winui_font("caption_strong", 10))
        self._hermes_view_dot.pack(side="left")

        # Action buttons on banner
        btn_row = tk.Frame(b_top, bg=CARD)
        btn_row.pack(side="right")
        self._button(btn_row, "Проверить статус", self._check_hermes_daemon_now, kind="secondary").pack(side="left")

        # Main prompt execution workspace
        work_card = self._card(self.content, padding=20)
        work_card.pack(fill="both", expand=True, pady=(0, 16))

        tk.Label(work_card, text="Интерактивный запуск задач и команд", bg=CARD, fg=TEXT, font=winui_font("subtitle", 13)).pack(anchor="w", pady=(0, 6))
        tk.Label(work_card, text="Команды доступны только через подтверждённый защищённый канал XASS AI.", bg=CARD, fg=MUTED, font=winui_font("body", 10), wraplength=700, justify="left").pack(anchor="w", pady=(0, 14))

        # Quick preset pills
        presets_frame = tk.Frame(work_card, bg=CARD)
        presets_frame.pack(fill="x", pady=(0, 12))
        tk.Label(presets_frame, text="Быстрые сценарии:", bg=CARD, fg=MUTED, font=winui_font("caption_strong", 9)).pack(side="left", padx=(0, 10))

        presets = [
            ("Диагностика ПК", "Выполни полную диагностику системы, проверь память, процессор и дисковое пространство."),
            ("Очистка кэша", "Проанализируй временные файлы и дай рекомендации по очистке диска."),
            ("Статус сети", "Проверь сетевые интерфейсы, задержку и доступность сервера XASS."),
            ("Анализ логов", "Изучи последние записи журнала XASS и выдели предупреждения."),
        ]
        for title, pr_text in presets:
            ModernButton(
                presets_frame,
                text=title,
                command=lambda t=pr_text: self._set_hermes_view_prompt(t),
                bg=FIELD,
                fg=TEXT,
                parent_bg=CARD,
                activebackground=HOVER,
                activeforeground=TEXT,
                font=winui_font("caption", 9),
                padx=10,
                pady=5,
                radius=6,
                border_color=LINE,
            ).pack(side="left", padx=4)

        # Prompt input field
        input_box = RoundedPanel(work_card, bg=FIELD, parent_bg=CARD, radius=8, padx=12, pady=10, border_color=LINE)
        input_box.pack(fill="x", pady=(0, 12))
        self.hermes_view_input = tk.Entry(
            input_box,
            bg=FIELD,
            fg=TEXT,
            insertbackground=TEXT,
            selectbackground=ACCENT,
            relief="flat",
            borderwidth=0,
            font=winui_font("body", 11),
        )
        self.hermes_view_input.pack(fill="x")
        self.hermes_view_input.bind("<Return>", lambda _e: self._run_hermes_view_prompt())
        self.hermes_view_input.bind("<FocusIn>", lambda _e: input_box.configure(border_color=ACCENT))
        self.hermes_view_input.bind("<FocusOut>", lambda _e: input_box.configure(border_color=LINE))

        # Control row
        ctrl_row = tk.Frame(work_card, bg=CARD)
        ctrl_row.pack(fill="x", pady=(0, 14))
        self.hermes_view_run_btn = self._button(ctrl_row, "Отправить задачу", self._run_hermes_view_prompt, kind="primary")
        self.hermes_view_run_btn.pack(side="left")
        self._button(ctrl_row, "Очистить вывод", self._clear_hermes_view_output, kind="secondary").pack(side="left", padx=10)
        self.hermes_view_status_lbl = tk.Label(ctrl_row, text="", bg=CARD, fg=MUTED, font=winui_font("caption", 9))
        self.hermes_view_status_lbl.pack(side="right")

        # Output console
        tk.Label(work_card, text="Ответы XASS AI:", bg=CARD, fg=MUTED, font=winui_font("caption_strong", 9)).pack(anchor="w", pady=(0, 6))
        self.hermes_view_output = DarkScrolledText(work_card, height=14)
        self.hermes_view_output.pack(fill="both", expand=True)
        self._style_scrolled_text(self.hermes_view_output)
        self.hermes_view_output.configure(state="normal")
        self.hermes_view_output.insert(
            "end",
            "XASS AI проверяет локальную службу.\n"
            "Защищённый канал выполнения пока недоступен в этом клиенте.\n",
        )
        self.hermes_view_output.configure(state="disabled")

    def _set_hermes_view_prompt(self, text: str) -> None:
        if hasattr(self, "hermes_view_input") and self.hermes_view_input.winfo_exists():
            self.hermes_view_input.delete(0, "end")
            self.hermes_view_input.insert(0, text)
            self.hermes_view_input.focus_set()

    def _clear_hermes_view_output(self) -> None:
        if hasattr(self, "hermes_view_output") and self.hermes_view_output.winfo_exists():
            self.hermes_view_output.configure(state="normal")
            self.hermes_view_output.delete("1.0", "end")
            self.hermes_view_output.configure(state="disabled")

    def _check_hermes_daemon_now(self) -> None:
        url = self.hermes_url_var.get().strip() if hasattr(self, "hermes_url_var") else DEFAULT_HERMES_URL
        url = url or DEFAULT_HERMES_URL

        def worker() -> None:
            status = check_hermes_status(url)
            online = status.get("online") is True
            verified_url = str(status.get("url") or url)
            def update_ui() -> None:
                self._hermes_online = online
                if hasattr(self, "_hermes_view_dot") and self._hermes_view_dot.winfo_exists():
                    self._hermes_view_dot.configure(
                        text=f"● В сети ({verified_url})" if online else "● Не в сети",
                        fg=GREEN if online else RED,
                    )
                if hasattr(self, "hermes_dot_label") and self.hermes_dot_label.winfo_exists():
                    self.hermes_dot_label.configure(
                        text="● В сети" if online else "● Недоступен",
                        fg=GREEN if online else RED,
                    )
                if hasattr(self, "hermes_view_status_lbl") and self.hermes_view_status_lbl.winfo_exists():
                    lat = status.get("latency_ms", 0.0)
                    self.hermes_view_status_lbl.configure(
                        text=f"Статус обновлён: {'В сети' if online else 'Оффлайн'} ({lat:.1f} мс)" if lat else "Статус обновлён"
                    )
            try:
                self.root.after(0, update_ui)
            except Exception:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _run_hermes_view_prompt(self) -> None:
        if not hasattr(self, "hermes_view_input") or not self.hermes_view_input.winfo_exists():
            return
        prompt = self.hermes_view_input.get().strip()
        if not prompt:
            return
        url = self.hermes_url_var.get() if hasattr(self, "hermes_url_var") else DEFAULT_HERMES_URL
        if hasattr(self, "hermes_view_run_btn") and self.hermes_view_run_btn.winfo_exists():
            self.hermes_view_run_btn.configure(state="disabled", text="Выполнение...")
        if hasattr(self, "hermes_view_status_lbl") and self.hermes_view_status_lbl.winfo_exists():
            self.hermes_view_status_lbl.configure(text="Выполнение запроса...")

        def worker() -> None:
            result = send_hermes_prompt(prompt, hermes_url=url)
            def done() -> None:
                ok = result.get("ok") is True
                error = str(result.get("error") or "Запрос XASS AI недоступен")
                if hasattr(self, "hermes_view_run_btn") and self.hermes_view_run_btn.winfo_exists():
                    self.hermes_view_run_btn.configure(state="normal", text="Отправить задачу")
                if hasattr(self, "hermes_view_status_lbl") and self.hermes_view_status_lbl.winfo_exists():
                    lat = result.get("latency_ms", 0.0)
                    self.hermes_view_status_lbl.configure(
                        text=(f"Завершено за {lat:.1f} мс" if lat else "Завершено") if ok else "Запрос недоступен"
                    )
                if hasattr(self, "hermes_view_output") and self.hermes_view_output.winfo_exists():
                    self.hermes_view_output.configure(state="normal")
                    now = datetime.now().strftime("%H:%M:%S")
                    self.hermes_view_output.insert("end", f"\n[{now}] > {prompt}\n")
                    resp = str(result.get("response") or "") if ok else f"XASS AI: {error}"
                    self.hermes_view_output.insert("end", f"{resp}\n")
                    self.hermes_view_output.see("end")
                    self.hermes_view_output.configure(state="disabled")
            try:
                self.root.after(0, done)
            except Exception:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _build_computer(self) -> None:
        self._header("Этот компьютер", "Агент, ресурсы и соединение с сервером", "Устройство")
        actions = tk.Frame(self.content, bg=BG)
        actions.pack(fill="x", pady=(0, 16))
        self._button(actions, "Команды этого ПК", lambda: self.show_view("commands"), kind="primary").pack(side="left")
        self._button(actions, "Перезапустить агент", self.restart_agent).pack(side="left", padx=10)
        self._flow_actions(actions)
        self.metric_bars = {}

        identity = ResponsiveColumns(self.content, bg=BG, breakpoint=880)
        identity.pack(fill="x", pady=(3, 18))

        primary = self._card(identity, padding=22)
        identity.add(primary)
        tk.Label(primary, text="Ваш компьютер", bg=CARD, fg=ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        copy = tk.Frame(primary, bg=CARD)
        copy.pack(fill="x", pady=(12, 0))
        tk.Label(copy, textvariable=self.name_var, bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 22)).pack(anchor="w")
        status_line = tk.Frame(copy, bg=CARD)
        status_line.pack(anchor="w", pady=(12, 0))
        self.hero_dot = tk.Label(status_line, text="●", bg=CARD, fg=self.status_color, font=("Segoe UI", 12))
        self.hero_dot.pack(side="left")
        self.hero_status = tk.Label(status_line, textvariable=self.connection_var, bg=CARD, fg=self.status_color, font=("Segoe UI Semibold", 13))
        self.hero_status.pack(side="left", padx=(8, 0))
        channel = "TLS-соединение" if self.server_var.get().lower().startswith("https://") else "Локальная разработка без TLS"
        tk.Label(copy, text=channel, bg=CARD, fg=MUTED, font=("Segoe UI", 11)).pack(anchor="w", pady=(8, 16))
        self._button(primary, "Настроить подключение", lambda: self.show_view("connection"), kind="secondary").pack(fill="x", side="bottom")

        system_info = self._card(identity, padding=22)
        identity.add(system_info)
        tk.Label(system_info, text="Система", bg=CARD, fg=ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w", pady=(0, 8))
        self._connection_row(system_info, "Имя компьютера", socket.gethostname())
        self._connection_row(system_info, "Пользователь", os.environ.get("USERNAME") or "—")
        self._connection_row(system_info, "ОС", f"Windows {platform.release()}" if os.name == "nt" else platform.system())
        self._connection_row(system_info, "Время работы", self.uptime_var)
        self._connection_row(system_info, "Локальное время", self.local_time_var)

        middle = ResponsiveColumns(self.content, bg=BG)
        middle.pack(fill="x", pady=(0, 18))

        resources = self._card(middle, padding=22)
        middle.add(resources)
        tk.Label(resources, text="Локальные ресурсы", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 16)).pack(anchor="w", pady=(0, 8))
        self._metric_row(resources, "CPU", self.cpu_var, ACCENT, "cpu")
        self._metric_row(resources, "Память", self.memory_var, ACCENT, "memory", self.memory_detail_var)
        self._metric_row(resources, "Диск", self.disk_var, ACCENT, "disk", self.disk_detail_var)

        connection = self._card(middle, padding=22)
        middle.add(connection)
        tk.Label(connection, text="Соединение с сервером", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 16)).pack(anchor="w", pady=(0, 8))
        server = normalize_server_url(self.server_var.get())
        protocol = "TLS" if server.lower().startswith("https://") else "HTTP"
        self._connection_row(connection, "Сервер", server)
        self._connection_row(connection, "Протокол", protocol)
        self._connection_row(connection, "Доступность", self.server_state_var)
        self._connection_row(connection, "Версия приложения", current_version())
        self._connection_row(connection, "Версия агента", self.agent_version_var)
        self._connection_row(connection, "Задержка", self.latency_var)
        self._connection_row(connection, "Отчёт агента", self.last_seen_var)
        self._connection_row(connection, "Обновление", self.update_state_var)
        self._connection_row(connection, "Автообновления", "Включены" if self.auto_update_var.get() else "Выключены", GREEN if self.auto_update_var.get() else AMBER)
        self._button(connection, "Проверить доступность сервера", self.check_connection, kind="ghost").pack(fill="x", pady=(10, 0))

        tk.Frame(self.content, bg=LINE, height=1).pack(fill="x")
        process_head = tk.Frame(self.content, bg=BG)
        process_head.pack(fill="x", pady=(18, 10))
        tk.Label(process_head, text="Топ-процессы", bg=BG, fg=TEXT, font=("Segoe UI Semibold", 16)).pack(side="left")
        process_card = self._card(self.content, padding=0)
        process_card.pack(fill="x", pady=(0, 4))
        process_rows_frame = tk.Frame(process_card, bg=CARD)
        process_rows_frame.pack(fill="x")
        def process_row(values: tuple[str, ...], *, heading: bool = False) -> None:
            row = tk.Frame(process_rows_frame, bg=CARD)
            row.pack(fill="x", padx=16, pady=(12, 4) if heading else 4)
            for index, value in enumerate(values):
                weight = 3 if index == 0 else 1
                row.columnconfigure(index, weight=weight, uniform="process")
                label = tk.Label(row, text=value, bg=CARD, fg=MUTED if heading else TEXT, font=("Segoe UI", 9), anchor="w", justify="left")
                label._row_value = True
                label.grid(row=0, column=index, sticky="nw", padx=(0, 8))
                row.bind("<Configure>", lambda event, item=label, ratio=weight: item.configure(wraplength=max(32, event.width * ratio // 6 - 12)), add="+")
        def render_processes() -> None:
            if not process_rows_frame.winfo_exists():
                return
            for child in process_rows_frame.winfo_children():
                child.destroy()
            process_row(("Имя", "PID", "CPU", "RAM"), heading=True)
            for proc in self._process_rows:
                process_row((proc["name"], str(proc["pid"]), f"{proc['cpu']:.1f}%", f"{proc['ram_mb']:.0f} МБ"))
            if not self._process_rows:
                if self._process_sampled_at:
                    EmptyState(
                        process_rows_frame,
                        "Процессы недоступны",
                        "Список не удалось прочитать. Откройте раздел ещё раз чуть позже.",
                        icon="cpu",
                        framed=False,
                        bg=CARD,
                        tone="danger",
                    ).pack(fill="x", padx=8, pady=(4, 8))
                else:
                    tk.Label(process_rows_frame, text="Собираем список процессов…", bg=CARD, fg=MUTED, font=("Segoe UI", 11)).pack(anchor="w", padx=16, pady=16)
        render_processes()
        if not self._process_sampling and time.monotonic() - self._process_sampled_at > 10:
            self._process_sampling = True
            def sample_processes() -> None:
                try:
                    self._process_rows = self._top_processes()
                except (psutil.Error, OSError):
                    self._process_rows = []
                finally:
                    self._process_sampled_at = time.monotonic()
                    self._process_sampling = False
            threading.Thread(target=sample_processes, daemon=True).start()
        def refresh_processes() -> None:
            if self._closing or not process_rows_frame.winfo_exists():
                return
            if self._process_sampling:
                self.root.after(150, refresh_processes)
            else:
                render_processes()
        self.root.after(150, refresh_processes)

        tk.Frame(self.content, bg=LINE, height=1).pack(fill="x")
        events_head = tk.Frame(self.content, bg=BG)
        events_head.pack(fill="x", pady=(18, 10))
        tk.Label(events_head, text="Последние события", bg=BG, fg=TEXT, font=("Segoe UI Semibold", 16)).pack(side="left")
        self._button(events_head, "Открыть журнал", lambda: self.show_view("journal"), kind="ghost").pack(side="right")
        log_card = self._card(self.content, padding=2)
        log_card.pack(fill="both", expand=True)
        self.overview_log = DarkScrolledText(
            log_card,
            height=8,
            bg=CARD,
            fg="#d5d7de",
            insertbackground=TEXT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Cascadia Mono", 10),
            padx=16,
            pady=12,
        )
        self.overview_log.pack(fill="both", expand=True)
        self._style_scrolled_text(self.overview_log)
        for line in self.history[-120:]:
            self.overview_log.insert("end", line + "\n")
        if not self.history:
            self.overview_log.insert("end", "События подключения, команды и обновления появятся здесь.\n")
        self.overview_log.see("end")
        self.overview_log.configure(state="disabled")

    def _metric_row(
        self,
        parent: tk.Misc,
        label: str,
        value: tk.StringVar,
        color: str,
        key: str,
        detail: tk.StringVar | None = None,
    ) -> None:
        background = str(parent.cget("bg"))
        row = tk.Frame(parent, bg=background)
        row.pack(fill="x", pady=10)
        head = tk.Frame(row, bg=background)
        head.pack(fill="x")
        tk.Label(head, text=label, bg=background, fg=TEXT, font=("Segoe UI Semibold", 11)).pack(side="left")
        tk.Label(head, textvariable=value, bg=background, fg=TEXT, font=("Segoe UI Semibold", 14)).pack(side="right")
        track = tk.Canvas(row, height=6, bg="#3c3c48", highlightthickness=0)
        track.pack(fill="x", pady=(8, 3))
        bar = track.create_rectangle(0, 0, 0, 6, fill=color, outline=color)
        self.metric_bars[key] = (track, bar)
        if detail is not None:
            tk.Label(row, textvariable=detail, bg=background, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="e")

    def _connection_row(self, parent: tk.Misc, label: str, value: str | tk.StringVar, color: str = TEXT) -> None:
        parent_bg = str(parent.cget("bg"))
        row = tk.Frame(parent, bg=parent_bg)
        row.pack(fill="x", pady=7)
        row.columnconfigure(0, weight=1, uniform="value")
        row.columnconfigure(1, weight=1, uniform="value")
        # A long path must not dictate the requested width of its grid.
        # Otherwise two equal columns can oscillate as the text rewraps.
        key_label = tk.Label(row, text=label, bg=parent_bg, fg=MUTED, font=("Segoe UI", 10),
                             anchor="nw", justify="left", width=1, wraplength=140)
        key_label.grid(row=0, column=0, sticky="new", padx=(0, 12))
        options: dict[str, Any] = {"textvariable": value} if isinstance(value, tk.StringVar) else {"text": value}
        value_label = tk.Label(row, bg=parent_bg, fg=color, font=("Segoe UI Semibold", 10),
                               justify="right", anchor="ne", width=1, wraplength=140, **options)
        value_label.grid(row=0, column=1, sticky="new")
        key_label._row_value = value_label._row_value = True
        def rewrap(event):
            half = event.width // 2
            if half == getattr(row, "_wrapped_half", None):
                return
            row._wrapped_half = half
            key_label.configure(wraplength=max(1, half - 16))
            value_label.configure(wraplength=max(1, half - 4))

        row.bind("<Configure>", rewrap)

    def _refresh_local_metrics(self) -> None:
        if self._closing:
            return
        if not self._metrics_sampling and not self._hidden_to_tray:
            self._metrics_sampling = True
            def sample() -> None:
                try:
                    snapshot = self._collect_local_metrics()
                except Exception:
                    snapshot = {}  # A failed sample must not strand the UI poller.
                self._metrics_results.put_nowait(snapshot)
            threading.Thread(target=sample, daemon=True, name="xass-desktop-metrics").start()
            self.root.after(40, self._apply_local_metrics)
        self.root.after(1800, self._refresh_local_metrics)

    @staticmethod
    def _collect_local_metrics() -> dict[str, Any]:
        # These Windows/system calls can stall; never run them in a Tk callback.
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("C:\\" if os.name == "nt" else "/")
        # A new worker has no previous per-thread psutil CPU sample.
        return {"cpu": float(psutil.cpu_percent(interval=0.1)), "memory": memory,
                "disk": disk, "boot_time": psutil.boot_time()}

    def _apply_local_metrics(self) -> None:
        if self._closing:
            return
        try:
            snapshot = self._metrics_results.get_nowait()
        except queue.Empty:
            self.root.after(40, self._apply_local_metrics)
            return
        self._metrics_sampling = False
        if not snapshot:
            return
        try:
            memory, disk = snapshot["memory"], snapshot["disk"]
            values = {
                "cpu": snapshot["cpu"], "memory": float(memory.percent), "disk": float(disk.percent),
            }
            updates = [(self.cpu_var, f"{values['cpu']:.0f}%"), (self.memory_var, f"{values['memory']:.0f}%"),
                       (self.disk_var, f"{values['disk']:.0f}%"),
                       (self.memory_detail_var, f"{memory.used / (1024**3):.1f} / {memory.total / (1024**3):.1f} ГБ"),
                       (self.disk_detail_var, f"{disk.used / (1024**3):.0f} / {disk.total / (1024**3):.0f} ГБ")]
            uptime = max(0, int(time.time() - snapshot["boot_time"]))
            days, remainder = divmod(uptime, 86400)
            hours, remainder = divmod(remainder, 3600)
            minutes = remainder // 60
            updates.extend([(self.uptime_var, f"{days} д. {hours} ч. {minutes} мин."),
                            (self.local_time_var, datetime.now().strftime("%d.%m.%Y %H:%M:%S"))])
            for variable, value in updates:
                if variable.get() != value:
                    variable.set(value)
            for key, percent in values.items():
                item = self.metric_bars.get(key)
                if not item:
                    continue
                canvas, bar = item
                if not canvas.winfo_exists():
                    continue
                width = max(1, canvas.winfo_width())
                canvas.coords(bar, 0, 0, width * min(100.0, max(0.0, percent)) / 100.0, 6)
        except (OSError, psutil.Error, tk.TclError):
            pass

    def _field(self, parent: tk.Misc, label: str, variable: tk.StringVar, *, secret: bool = False) -> tk.Entry:
        tk.Label(parent, text=label, bg=parent.cget("bg"), fg=MUTED, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(16, 6))
        border = RoundedPanel(parent, bg=FIELD, border_color=LINE, radius=10, padx=12, pady=10)
        border.pack(fill="x")
        entry = tk.Entry(
            border,
            textvariable=variable,
            show="•" if secret else "",
            bg=FIELD,
            fg=TEXT,
            insertbackground=TEXT,
            selectbackground=ACCENT,
            relief="flat",
            borderwidth=0,
            font=("Segoe UI", 11),
        )
        entry.pack(fill="x")
        entry.bind("<FocusIn>", lambda _event: border.configure(border_color=ACCENT))
        entry.bind("<FocusOut>", lambda _event: border.configure(border_color=LINE))
        return entry

    def _top_processes(self) -> list[dict[str, Any]]:
        # psutil Windows fallbacks can hold the GIL for seconds across hundreds
        # of processes. A thread alone cannot isolate that from Tk rendering.
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.append(str(Path(__file__).resolve()))
        try:
            # Windowed PyInstaller executables have no Python stdout. A private,
            # short-lived result file works in both source and frozen builds.
            with tempfile.TemporaryDirectory(prefix="xass-process-sample-") as folder:
                output = Path(folder) / "processes.json"
                result = subprocess.run([*command, "--desktop-process-sample", str(output)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
                payload = json.loads(output.read_text(encoding="utf-8")) if result.returncode == 0 and output.stat().st_size <= 65536 else []
            return payload[:6] if isinstance(payload, list) else []
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []

    @staticmethod
    def _collect_process_rows() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cpu_count = max(1, psutil.cpu_count() or 1)
        processes = list(psutil.process_iter(["pid", "name", "memory_info"]))
        # The isolated helper is short-lived: prime each process counter before
        # measuring, otherwise every first nonblocking CPU result would be zero.
        for proc in processes:
            if proc.info.get("pid"):
                try:
                    proc.cpu_percent(interval=None)
                except psutil.Error:
                    pass
        if processes:
            time.sleep(0.1)
        for proc in processes:
            try:
                info = proc.info
                if not info.get("pid"):
                    continue  # Windows idle time is not an application workload.
                memory = info.get("memory_info")
                rows.append(
                    {
                        "pid": int(info.get("pid") or 0),
                        "name": str(info.get("name") or "—")[:42],
                        "cpu": min(100.0, max(0.0, float(proc.cpu_percent(interval=None) or 0) / cpu_count)),
                        "ram_mb": float(getattr(memory, "rss", 0) or 0) / (1024 * 1024),
                    }
                )
            except (psutil.Error, TypeError, ValueError):
                continue
        rows.sort(key=lambda item: (item["cpu"], item["ram_mb"]), reverse=True)
        return rows[:6]

    def _build_commands(self) -> None:
        build_commands(self)

    def _build_files(self) -> None:
        self._header("Файлы", "Только разрешённые папки. Сервер не забирает байты без запроса.", "Папки")
        self._file_root = getattr(self, "_file_root", "desktop")
        root_name = self._file_root
        revision = int(getattr(self, "_view_revision", 0))
        toolbar = tk.Frame(self.content, bg=BG)
        toolbar.pack(fill="x", pady=(0, 16))
        for key, label in ROOT_LABELS.items():
            kind = "primary" if key == self._file_root else "secondary"
            self._button(
                toolbar,
                label,
                lambda item=key: self._open_file_root(item),
                kind=kind,
            ).pack(side="left", padx=(0, 8))
        self._flow_actions(toolbar)
        card = self._card(self.content, padding=6)
        card.pack(fill="both", expand=True)
        # RoundedPanel owns an internal background canvas. Replace only the
        # dynamic rows/placeholder, never the panel's painting infrastructure.
        file_rows = tk.Frame(card, bg=CARD)
        file_rows.pack(fill="both", expand=True)
        if self.preview:
            EmptyState(
                file_rows,
                "В папке пока пусто",
                "Здесь нет файлов, которые можно показать. Выберите другую папку: рабочий стол, загрузки, документы или XASS Files.",
                icon="folder", framed=False, bg=CARD,
            ).pack(fill="x", padx=10, pady=8)
            return
        loading = EmptyState(
            file_rows,
            "Загружаю файлы…",
            "Окно уже готово — XASS читает содержимое папки в фоне.",
            icon="folder",
            framed=False,
            bg=CARD,
        )
        loading.pack(fill="x", padx=10, pady=8)

        def alive() -> bool:
            return (
                not bool(getattr(self, "_closing", False))
                and self.current_view == "files"
                and revision == int(getattr(self, "_view_revision", -1))
                and bool(card.winfo_exists())
            )

        def render_row(item: dict[str, Any], index: int) -> None:
            if index:
                tk.Frame(file_rows, bg=LINE, height=1).pack(fill="x", padx=12)
            row = tk.Frame(file_rows, bg=CARD)
            row.pack(fill="x", padx=12, pady=10)
            kind = "folder" if item.get("type") == "directory" else "file"
            icon_badge(row, kind, size=18, radius=12).pack(side="left", padx=(0, 12))
            mark = "Папка" if item.get("type") == "directory" else self._format_bytes(int(item.get("size") or 0))
            # Reserve the fixed size/type before allocating the flexible name.
            tk.Label(row, text=mark, bg=CARD, fg=MUTED, font=("Segoe UI", 10)).pack(side="right", padx=(10, 0))
            copy = tk.Frame(row, bg=CARD)
            copy.pack(side="left", fill="x", expand=True)
            tk.Label(copy, text=str(item.get("name") or "—"), bg=CARD, fg=TEXT,
                     font=("Segoe UI Semibold", 11), anchor="w", wraplength=320, justify="left").pack(fill="x")
            self._wrap_labels(copy)

        def render_result(listing: dict[str, Any] | None, error: str = "") -> None:
            if not alive():
                return
            for child in file_rows.winfo_children():
                child.destroy()
            if error:
                EmptyState(
                    file_rows, "Не удалось прочитать папку", error,
                    icon="folder", framed=False, bg=CARD, tone="danger",
                ).pack(fill="x", padx=10, pady=10)
                return
            entries = list((listing or {}).get("entries") or [])
            if not entries:
                EmptyState(
                    file_rows,
                    "В папке пока пусто",
                    "Здесь нет файлов, которые можно показать. Выберите другую папку: рабочий стол, загрузки, документы или XASS Files.",
                    icon="folder", framed=False, bg=CARD,
                ).pack(fill="x", padx=10, pady=8)
                return

            cursor = 0

            def render_batch() -> None:
                nonlocal cursor
                self._file_render_after = None
                if not alive():
                    return
                end = min(len(entries), cursor + 32)
                for index in range(cursor, end):
                    render_row(entries[index], index)
                cursor = end
                if cursor < len(entries):
                    self._file_render_after = self.root.after_idle(render_batch)

            # The first bounded batch replaces the skeleton in the same Tk
            # turn; remaining rows yield between batches so navigation and
            # window painting stay responsive even for the 250-row maximum.
            render_batch()

        results: queue.Queue[tuple[dict[str, Any] | None, str]] = queue.Queue(maxsize=1)

        def load() -> None:
            try:
                results.put((list_files(DATA_ROOT, root_name, ""), ""))
            except Exception as exc:
                results.put((None, str(exc)))

        def poll() -> None:
            self._file_poll = None
            if not alive():
                return
            try:
                listing, error = results.get_nowait()
            except queue.Empty:
                self._file_poll = self.root.after(25, poll)
                return
            render_result(listing, error)

        threading.Thread(target=load, name="xass-file-list", daemon=True).start()
        self._file_poll = self.root.after(25, poll)

    def _open_file_root(self, root_name: str) -> None:
        self._file_root = root_name
        self.show_view("files")

    @staticmethod
    def _format_bytes(size: int) -> str:
        if size < 1024:
            return f"{size} Б"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} КБ"
        return f"{size / (1024 * 1024):.1f} МБ"

    def take_local_screenshot(self) -> None:
        if self.preview:
            return
        try:
            from PIL import ImageGrab
        except ImportError:
            messagebox.showerror("XASS", "Для снимка экрана нужен Pillow.")
            return
        try:
            image = ImageGrab.grab(all_screens=True)
            folder = Path(os.environ.get("USERPROFILE") or Path.home()) / "Pictures" / "XASS"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"xass-{datetime.now().strftime('%Y%m%d-%H%M%S')}.jpg"
            image.convert("RGB").save(path, "JPEG", quality=85)
        except Exception as exc:
            messagebox.showerror("XASS", f"Не удалось снять экран:\n{exc}")
            return
        self._log(f"снимок экрана сохранён: {path}")
        messagebox.showinfo("XASS", f"Снимок сохранён:\n{path}")

    def lock_workstation(self) -> None:
        if self.preview:
            return
        if os.name != "nt":
            messagebox.showinfo("XASS", "Блокировка экрана доступна только на Windows.")
            return
        if not messagebox.askyesno("XASS", "Заблокировать этот компьютер сейчас?", parent=self.root):
            return
        try:
            ctypes.windll.user32.LockWorkStation()
            self._log("экран заблокирован локально")
        except Exception as exc:
            messagebox.showerror("XASS", f"Не удалось заблокировать экран:\n{exc}")

    def show_clipboard(self) -> None:
        if self.preview:
            return
        try:
            text = clipboard_get() or "Буфер пуст"
        except Exception as exc:
            text = str(exc)
        messagebox.showinfo("XASS", text[:1200])

    def _build_connection(self) -> None:
        build_connection(self)

    def _build_settings(self) -> None:
        self._header("Настройки", "Поведение агента и обслуживание приложения", "Приложение")
        columns = ResponsiveColumns(self.content, bg=BG, breakpoint=930)
        columns.pack(fill="both", expand=True)

        runtime = self._card(columns, padding=23)
        columns.add(runtime)
        tk.Label(runtime, text="Агент", bg=CARD, fg=ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        tk.Label(runtime, text="Фоновая работа", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 18)).pack(anchor="w", pady=(8, 4))
        tk.Label(runtime, text="Окно можно свернуть. Связь с сервером и обновления продолжат работать.", bg=CARD, fg=MUTED, justify="left", wraplength=420, font=("Segoe UI", 11)).pack(anchor="w", pady=(0, 16))
        check = tk.Checkbutton(runtime, text="Устанавливать подписанные обновления автоматически", variable=self.auto_update_var, bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT, selectcolor=FIELD, relief="flat", borderwidth=0, font=("Segoe UI", 11))
        check.pack(anchor="w", pady=(6, 4))
        transcription = tk.Checkbutton(runtime, text="Использовать этот ПК для расшифровки текста", variable=self.transcription_var, bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT, selectcolor=FIELD, relief="flat", borderwidth=0, font=("Segoe UI", 11))
        transcription.pack(anchor="w", pady=(4, 2))
        tk.Label(runtime, text="Песни без текста в каталоге распознаются на этом компьютере (Demucs + Whisper) с низким приоритетом. При первом включении XASS сам скачает Python и модели (~3–6 ГБ), права администратора не нужны.", bg=CARD, fg=MUTED, justify="left", wraplength=420, font=("Segoe UI", 11)).pack(anchor="w", pady=(0, 2))
        transcription_status = tk.Frame(runtime, bg=CARD)
        transcription_status.pack(fill="x", pady=(0, 14))
        tk.Label(transcription_status, textvariable=self.transcription_state_var, bg=CARD, fg=AMBER, justify="left", wraplength=420, font=("Segoe UI", 11)).pack(anchor="w")
        self._transcription_retry = self._button(transcription_status, "Повторить установку", self.restart_agent, kind="ghost")
        if self._transcription_error:
            self._transcription_retry.pack(fill="x", pady=(6, 0))
        self._field(runtime, "Имя с визитки", self.owner_var)
        self._field(runtime, "Интервал обновления показателей, секунд", self.interval_var)
        self._field(runtime, "Папка локального архива", self.archive_folder_var)
        self._button(runtime, "Выбрать папку архива", self.choose_archive_folder, kind="ghost").pack(fill="x", pady=(9, 0))
        self._field(runtime, "Лимит архива, ГБ (пусто — без лимита)", self.archive_max_gb_var)
        self._field(runtime, "Хранить медиа, дней (пусто — бессрочно)", self.archive_retention_days_var)
        self._field(runtime, "Локальный URL XASS AI", self.hermes_url_var)
        self._button(runtime, "Сохранить настройки", self.save_settings, kind="primary").pack(fill="x", pady=(20, 0))

        maintenance = self._card(columns, padding=23)
        columns.add(maintenance)
        tk.Label(maintenance, text="Обслуживание", bg=CARD, fg=ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        tk.Label(maintenance, text="Клиент XASS", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 18)).pack(anchor="w", pady=(8, 14))
        self._connection_row(maintenance, "Версия", current_version())
        self._connection_row(maintenance, "Ревизия", current_revision()[:16] or "локальная")
        self._connection_row(maintenance, "Python", f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
        tk.Label(maintenance, text="Команды с телефона доступны, пока компьютер включён и агент работает. Закрытие окна сворачивает XASS в системный трей.", bg=CARD, fg=MUTED, justify="left", font=("Segoe UI", 11)).pack(fill="x", pady=(16, 0))
        on_disk = {}
        try:
            if not self.preview:
                on_disk = json.loads((DATA_ROOT / "config.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError):
            pass
        self._connection_row(maintenance, "Секрет на диске", cipher_label(on_disk) if isinstance(on_disk, dict) else "—")
        self._connection_row(maintenance, "Канал Mini App", "E2E AES-256-GCM" if can_seal(self.config) else "открытый (перепривяжите ПК)")
        self._button(maintenance, "Проверить обновление", self.check_update, kind="ghost").pack(fill="x", pady=(22, 9))
        self._button(maintenance, "Перезапустить агент", self.restart_agent).pack(fill="x")

        # Appearance and XASS AI full-width card
        app_card = self._card(self.content, padding=23)
        app_card.pack(fill="x", pady=(16, 0))

        tk.Label(app_card, text="Оформление и Агент", bg=CARD, fg=ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        tk.Label(app_card, text="Тема интерфейса и XASS AI", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 18)).pack(anchor="w", pady=(8, 4))
        tk.Label(app_card, text="Переключение цветовой схемы клиента и состояние локальной службы XASS AI.", bg=CARD, fg=MUTED, justify="left", font=("Segoe UI", 11)).pack(anchor="w", pady=(0, 14))

        theme_columns = ResponsiveColumns(app_card, bg=CARD, breakpoint=850)
        theme_columns.pack(fill="x")

        theme_left = tk.Frame(theme_columns, bg=CARD)
        theme_right = tk.Frame(theme_columns, bg=CARD)
        theme_columns.add(theme_left)
        theme_columns.add(theme_right)

        tk.Label(theme_left, text="Тема рабочего стола:", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 8))
        themes_bar = tk.Frame(theme_left, bg=CARD)
        themes_bar.pack(fill="x", pady=(0, 10))
        for th_name in ALL_THEMES:
            is_cur = (self.theme_var.get() == th_name)
            b = ModernButton(
                themes_bar,
                text=th_name,
                command=lambda name=th_name: self.set_theme(name, save=True),
                bg=ACCENT if is_cur else HOVER,
                fg="#12131c" if is_cur else TEXT,
                activebackground=ACCENT_SOFT,
                padx=12,
                pady=6,
                font=("Segoe UI Semibold", 9),
            )
            b.pack(side="left", padx=(0, 6))

        sync_check = tk.Checkbutton(
            theme_left,
            text="Синхронизировать тему с сервером XASS",
            variable=self.sync_server_theme_var,
            bg=CARD,
            fg=TEXT,
            activebackground=CARD,
            activeforeground=TEXT,
            selectcolor=FIELD,
            relief="flat",
            borderwidth=0,
            font=("Segoe UI", 11),
        )
        sync_check.pack(anchor="w", pady=(6, 0))

        tk.Label(theme_right, text="XASS AI (локальный порт 9119):", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 8))
        hermes_status_box = tk.Frame(theme_right, bg=CARD)
        hermes_status_box.pack(fill="x", pady=(0, 10))
        self.hermes_dot_label = tk.Label(hermes_status_box, text="●", bg=CARD, fg=GREEN if self._hermes_online else RED, font=("Segoe UI", 10))
        self.hermes_dot_label.pack(side="left")
        self.hermes_status_label = tk.Label(hermes_status_box, textvariable=self._hermes_status_text_var, bg=CARD, fg=TEXT, font=("Segoe UI", 10))
        self.hermes_status_label.pack(side="left", padx=(6, 0))

        hermes_actions = tk.Frame(theme_right, bg=CARD)
        hermes_actions.pack(fill="x")
        self._button(hermes_actions, "Запустить задачу агента", self.open_hermes_prompt_dialog, kind="primary").pack(side="left")
        self._button(hermes_actions, "Проверить", lambda: self._check_hermes_status_async(self._on_hermes_checked), kind="ghost").pack(side="left", padx=(8, 0))
        self._flow_actions(hermes_actions)

    def _build_updates(self) -> None:
        build_updates(self)

    def _build_diagnostics(self) -> None:
        self._header("Журнал", "Статус приложения, агента, сети и обновлений", "Диагностика")
        card = self._card(self.content, padding=21)
        card.pack(fill="x", pady=(0, 14))
        columns = ResponsiveColumns(card, bg=CARD, breakpoint=850)
        columns.pack(fill="x")
        left = tk.Frame(columns, bg=CARD)
        right = tk.Frame(columns, bg=CARD)
        columns.add(left)
        columns.add(right)
        self._connection_row(left, "GUI", "работает")
        self._connection_row(left, "Агент", self.connection_var)
        self._connection_row(left, "PID агента", self.agent_pid_var)
        self._connection_row(left, "Версия", current_version())
        self._connection_row(left, "Путь установки", str(Path(sys.executable).resolve()))
        self._connection_row(right, "Конфигурация", str(DATA_ROOT / "config.json"))
        self._connection_row(right, "Архив", str(archive_root(self.config)))
        self._connection_row(right, "Endpoint", f"{str(self.config.get('server_url') or '').rstrip('/')}/agent/heartbeat")
        self._connection_row(right, "Отчёт агента", self.last_seen_var)
        self._connection_row(right, "Updater", self.update_state_var)
        self._connection_row(right, "Последняя ошибка", self.last_error_var, RED if self.last_error_var.get() != "Ошибок нет" else GREEN)
        actions = tk.Frame(card, bg=CARD)
        actions.pack(fill="x", pady=(20, 0))
        self._button(actions, "Проверить соединение", self.check_connection, kind="primary").pack(side="left")
        self._button(actions, "Перезапустить агент", self.restart_agent, kind="secondary").pack(side="left", padx=(9, 0))
        self._button(actions, "Экспорт отчёта", self.export_diagnostics, kind="ghost").pack(side="right")
        self._flow_actions(actions)

        rows = self.history[-300:] or ([] if self.preview else read_log_tail(300))
        if not rows:
            EmptyState(
                self.content,
                "Журнал пока пуст",
                "События подключения, команды и обновления будут собираться здесь. Проверка соединения запишет первую строку.",
                icon="journal",
            ).pack(fill="x")
        else:
            log_card = self._card(self.content, padding=2)
            log_card.pack(fill="both", expand=True)
            self.full_log = DarkScrolledText(
                log_card,
                height=15,
                bg=CARD,
                fg="#d5d7de",
                insertbackground=TEXT,
                relief="flat",
                borderwidth=0,
                highlightthickness=0,
                font=("Cascadia Mono", 10),
                padx=16,
                pady=14,
            )
            self.full_log.pack(fill="both", expand=True)
            self._style_scrolled_text(self.full_log)
            for line in rows:
                self.full_log.insert("end", line + "\n")
            self.full_log.configure(state="disabled")

    def check_connection(self) -> None:
        if self.preview or self._connection_checking:
            return
        self._connection_checking = True
        self.server_state_var.set("Проверяем доступность…")
        server_input = str(self.config.get("server_url") or self.server_var.get())
        trust_env = bool(self.config.get("trust_env_proxy", False))

        def worker() -> None:
            try:
                server = discover_backend_url(server_input)
                with create_http_client(server, timeout=10, trust_env=trust_env) as client:
                    response = client.get(f"{server.rstrip('/')}/health")
                    response.raise_for_status()
                self.root.after(0, lambda: self._connection_checked(True, f"Сервер доступен: {server}"))
            except Exception as exc:
                self.root.after(0, lambda error=str(exc): self._connection_checked(False, error))

        threading.Thread(target=worker, daemon=True).start()

    def _connection_checked(self, ok: bool, detail: str) -> None:
        self._connection_checking = False
        if ok:
            self.server_state_var.set("Доступен")
            self._log(detail)
        else:
            self.server_state_var.set("Ошибка")
            self.last_error_var.set(detail[-240:])
            messagebox.showerror("XASS", f"Проверка соединения не пройдена:\n{detail}")

    @staticmethod
    def _redact_log(line: str) -> str:
        value = re.sub(r"(?i)(x-api-key|api[_-]?key|token|password)(\s*[:=]\s*)\S+", r"\1\2[скрыто]", str(line))
        return re.sub(r"\b(?:iph_|agt_|pair_)[A-Za-z0-9_-]{12,}\b", "[скрыто]", value)

    def export_diagnostics(self) -> None:
        selected = filedialog.asksaveasfilename(
            parent=self.root,
            title="Сохранить отчёт XASS",
            defaultextension=".json",
            filetypes=(("JSON", "*.json"),),
            initialfile=f"xass-diagnostics-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json",
        )
        if not selected:
            return
        status = load_agent_status() or {}
        report = {
            "created_at": datetime.now().astimezone().isoformat(),
            "app_version": current_version(),
            "agent_version": status.get("agent_version") or current_version(),
            "revision": current_revision(),
            "gui_pid": os.getpid(),
            "agent_pid": status.get("process_id"),
            "install_path": str(Path(sys.executable).resolve()),
            "config_path": str(DATA_ROOT / "config.json"),
            "archive_path": str(archive_root(self.config)),
            "server_endpoint": f"{str(self.config.get('server_url') or '').rstrip('/')}/agent/heartbeat",
            "heartbeat_state": status.get("state"),
            "heartbeat_updated_at": status.get("heartbeat_at"),
            "status_updated_at": status.get("updated_at"),
            "latency_ms": status.get("latency_ms"),
            "last_error": status.get("last_error") or "",
            "updater": load_update_state(),
            "logs": [self._redact_log(line) for line in (self.history[-100:] or read_log_tail(100))],
        }
        try:
            Path(selected).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("XASS", f"Не удалось сохранить отчёт:\n{exc}")
            return
        messagebox.showinfo("XASS", "Диагностический отчёт сохранён без ключей и приватных сообщений.")

    def _build_logs(self) -> None:
        self._header("Журнал событий", "Heartbeat, команды сервера и установка обновлений", "Журнал")
        toolbar = tk.Frame(self.content, bg=BG)
        toolbar.pack(fill="x", pady=(0, 12))
        self._button(toolbar, "Очистить экран", self._clear_log_view, kind="ghost").pack(side="right")
        log_card = self._card(self.content, padding=2)
        log_card.pack(fill="both", expand=True)
        self.full_log = DarkScrolledText(
            log_card,
            bg=CARD,
            fg="#d5d7de",
            insertbackground=TEXT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Cascadia Mono", 10),
            padx=16,
            pady=14,
        )
        self.full_log.pack(fill="both", expand=True)
        self._style_scrolled_text(self.full_log)
        for line in self.history[-500:]:
            self.full_log.insert("end", line + "\n")
        self.full_log.configure(state="disabled")

    def _build_archive(self) -> None:
        self._header("Архив сообщений", "Тексты и файлы чатов остаются на этом компьютере, даже если в Telegram их уже нет.", "Сообщения")
        self.archive_state_var.set("Загрузка локального архива…")
        summary = self._card(self.content, padding=18)
        summary.pack(fill="x", pady=(0, 14))
        tk.Label(summary, text="Локальное хранилище", bg=CARD, fg=ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        tk.Label(summary, textvariable=self.archive_state_var, bg=CARD, fg=MUTED, justify="left", font=("Segoe UI", 11)).pack(anchor="w", pady=(8, 14))
        actions = tk.Frame(summary, bg=CARD)
        actions.pack(fill="x")
        self._button(actions, "Открыть папку", self.open_archive_folder, kind="primary").pack(side="left")
        self._button(actions, "Выбрать другую", self.choose_archive_folder, kind="secondary").pack(side="left", padx=(9, 0))
        self._button(actions, "Тест записи", self.test_archive_folder, kind="ghost").pack(side="left", padx=(9, 0))
        self._button(actions, "Очистить медиа", self.cleanup_archive_files, kind="ghost").pack(side="left", padx=(9, 0))
        if self._archive_moving:
            self._button(actions, "Отменить перенос", self._archive_cancel.set, kind="danger").pack(side="right")
        self._flow_actions(actions)

        body = tk.Frame(self.content, bg=BG)
        body.pack(fill="both", expand=True)
        revision = self._view_revision
        job = ArchiveSnapshotJob(self.config, limit=500)
        self._archive_load_job = job

        def alive() -> bool:
            return (
                not self._closing
                and self.current_view == "archive"
                and self._view_revision == revision
                and body.winfo_exists()
            )

        def poll() -> None:
            if not alive():
                self._archive_poll = None
                return
            if not job.done.is_set():
                self._archive_poll = self.root.after(25, poll)
                return
            self._archive_poll = None
            self._render_archive_snapshot(body, revision, job.status, job.rows, job.error)

        self._archive_poll = self.root.after(25, poll)

    def _render_archive_snapshot(
        self,
        body: tk.Frame,
        revision: int,
        status: dict[str, Any],
        rows: list[dict[str, Any]],
        error: str,
    ) -> None:
        if self._closing or self.current_view != "archive" or self._view_revision != revision or not body.winfo_exists():
            return
        if error:
            self.archive_state_var.set(f"Не удалось загрузить архив: {error}")
            EmptyState(body, "Архив недоступен", "Повторите попытку позже.", icon="archive").pack(fill="x")
            return
        sync_state = "ожидает повторной доставки" if status.get("pending_retry") else "синхронизирован"
        last_sync = str(status.get("last_sync_at") or "никогда").replace("T", " ")[:19]
        error_line = f"\nПоследняя ошибка: {status.get('last_error')}" if status.get("last_error") else ""
        self.archive_state_var.set(
            f"Папка: {status.get('folder')}\nСинхронизировано событий: {status.get('cursor', 0)} · "
            f"Индекс: {int(status.get('database_size', 0)) / 1024:.1f} КБ\n"
            f"Состояние: {sync_state} · последняя синхронизация: {last_sync} · "
            f"свободно {int(status.get('free_bytes', 0)) / (1024 ** 3):.1f} ГБ{error_line}"
        )
        if not rows:
            EmptyState(
                body,
                "Архив ещё пуст",
                "Тексты и вложения появятся здесь, когда этот компьютер выбран целью хранения в Mini App. Папка и синхронизация настраиваются выше.",
                icon="archive",
            ).pack(fill="x")
            return
        log_card = self._card(body, padding=2)
        log_card.pack(fill="both", expand=True)
        self.archive_messages = DarkScrolledText(
            log_card,
            bg=CARD,
            fg="#d8dce4",
            insertbackground=TEXT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 11),
            padx=18,
            pady=14,
        )
        self.archive_messages.pack(fill="both", expand=True)
        self._style_scrolled_text(self.archive_messages)
        rendered = list(reversed(rows))

        def render_batch(index: int = 0) -> None:
            self._archive_render_after = None
            if (
                self._closing
                or self.current_view != "archive"
                or self._view_revision != revision
                or not body.winfo_exists()
                or not self.archive_messages.winfo_exists()
            ):
                return
            for row in rendered[index:index + 32]:
                timestamp = str(row.get("message_date") or row.get("updated_at") or "").replace("T", " ")[:16]
                title = row.get("chat_title") or row.get("from_username") or row.get("chat_id")
                marker = "  [УДАЛЕНО]" if row.get("deleted") else ""
                if row.get("forwarded_from"):
                    marker += f"  [ПЕРЕСЛАНО ОТ {row.get('forwarded_from')}]"
                if row.get("reply_to_message_id"):
                    marker += f"  [ОТВЕТ НА #{row.get('reply_to_message_id')}]"
                direction = "→" if row.get("direction") == "outgoing" else "←"
                text = str(row.get("text_content") or "Медиа / сообщение без текста").replace("\n", " ")
                media = f"  · файлов: {row.get('media_count')}" if row.get("media_count") else ""
                self.archive_messages.insert("end", f"{timestamp}  {direction} {title}{marker}{media}\n{text}\n\n")
            next_index = index + 32
            if next_index < len(rendered):
                self._archive_render_after = self.root.after(1, lambda: render_batch(next_index))
            else:
                self.archive_messages.configure(state="disabled")

        render_batch()

    def choose_archive_folder(self) -> None:
        selected = filedialog.askdirectory(parent=self.root, title="Папка локального архива XASS", initialdir=str(archive_root(self.config)))
        if not selected:
            return
        destination = Path(selected).expanduser().resolve()
        try:
            free = self._validate_archive_folder(destination)
        except OSError as exc:
            messagebox.showerror("XASS", f"В выбранную папку нельзя записывать:\n{exc}")
            return
        source = archive_root(self.config).resolve()
        has_archive = source != destination and source.is_dir() and any(source.iterdir())
        if has_archive and messagebox.askyesno(
            "XASS",
            "Скопировать существующий архив в новую папку? Исходные данные останутся на месте до успешной проверки.",
            parent=self.root,
        ):
            self._start_archive_transfer(source, destination)
            return
        self._finish_archive_folder_change(destination, free)

    def _validate_archive_folder(self, folder: Path) -> int:
        folder.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".xass-write-test-", dir=folder)
        try:
            os.write(descriptor, "Проверка XASS".encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
            Path(temporary).unlink(missing_ok=True)
        return shutil.disk_usage(folder).free

    def test_archive_folder(self) -> None:
        try:
            free = self._validate_archive_folder(archive_root(self.config))
        except OSError as exc:
            messagebox.showerror("XASS", f"Ошибка тестовой записи:\n{exc}")
            return
        messagebox.showinfo("XASS", f"Запись работает. Свободно {free / (1024 ** 3):.1f} ГБ.")

    def _start_archive_transfer(self, source: Path, destination: Path) -> None:
        if self._archive_moving:
            return
        self._archive_moving = True
        self._archive_cancel.clear()
        self.archive_state_var.set("Подготовка безопасного переноса…")

        def worker() -> None:
            try:
                files = [path for path in source.rglob("*") if path.is_file()]
                total = sum(path.stat().st_size for path in files)
                copied = 0
                for item in files:
                    if self._archive_cancel.is_set():
                        raise InterruptedError("перенос отменён")
                    relative = item.relative_to(source)
                    target = destination / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    temporary = target.with_name(target.name + ".xass-copying")
                    try:
                        shutil.copy2(item, temporary)
                        if temporary.stat().st_size != item.stat().st_size:
                            raise OSError(f"не удалось проверить {relative}")
                        os.replace(temporary, target)
                    finally:
                        temporary.unlink(missing_ok=True)
                    copied += item.stat().st_size
                    percent = int(copied * 100 / total) if total else 100
                    self.root.after(0, lambda p=percent: self.archive_state_var.set(f"Перенос архива: {p}%"))
                free = self._validate_archive_folder(destination)
                self.root.after(0, lambda: self._finish_archive_folder_change(destination, free))
            except InterruptedError:
                self.root.after(0, lambda: self.archive_state_var.set("Перенос отменён. Исходный архив не изменён."))
            except Exception as exc:
                self.root.after(0, lambda error=str(exc): messagebox.showerror("XASS", f"Не удалось перенести архив:\n{error}"))
            finally:
                self._archive_moving = False

        threading.Thread(target=worker, daemon=True).start()

    def _finish_archive_folder_change(self, destination: Path, free: int) -> None:
        self.archive_folder_var.set(str(destination))
        self.config["archive_folder"] = str(destination)
        save_config(self.config)
        self._log(f"Папка архива: {destination} · свободно {free / (1024 ** 3):.1f} ГБ")
        self.restart_agent()
        if self.current_view == "archive":
            self.show_view("archive")

    def open_archive_folder(self) -> None:
        folder = archive_root(self.config)
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))
        else:
            subprocess.Popen(["xdg-open", str(folder)])

    def cleanup_archive_files(self) -> None:
        if self._archive_cleanup_running:
            return
        if not messagebox.askyesno(
            "XASS",
            "Удалить локальные медиафайлы архива? Тексты сообщений останутся. Это действие нельзя отменить.",
            parent=self.root,
        ):
            return
        self._archive_cleanup_running = True
        self._archive_cleanup_generation += 1
        generation = self._archive_cleanup_generation
        revision = self._view_revision
        self.archive_state_var.set("Очистка локальных медиафайлов…")
        job = ArchiveCleanupJob(self.config)
        self._archive_cleanup_job = job

        def poll() -> None:
            if self._closing or generation != self._archive_cleanup_generation:
                self._archive_cleanup_poll = None
                return
            if not job.done.is_set():
                self._archive_cleanup_poll = self.root.after(40, poll)
                return
            self._archive_cleanup_poll = None
            self._archive_cleanup_running = False
            if job.error:
                self._log(f"Не удалось очистить архив: {job.error}")
                if self.current_view == "archive" and self._view_revision == revision:
                    self.archive_state_var.set(f"Ошибка очистки: {job.error}")
                return
            result = job.result
            self._log(
                f"Очищено локальных файлов: {result['removed_files']}, "
                f"освобождено: {result['freed_bytes']} байт"
            )
            if self.current_view == "archive" and self._view_revision == revision:
                self.show_view("archive")

        self._archive_cleanup_poll = self.root.after(40, poll)

    def _clear_log_view(self) -> None:
        if hasattr(self, "full_log") and self.full_log.winfo_exists():
            self.full_log.configure(state="normal")
            self.full_log.delete("1.0", "end")
            self.full_log.configure(state="disabled")

    def save_settings(self) -> None:
        if self.preview:
            return
        try:
            interval = max(5, int(self.interval_var.get().strip()))
            max_gb = max(0.0, float(self.archive_max_gb_var.get().strip() or 0))
            retention_days = max(0, int(self.archive_retention_days_var.get().strip() or 0))
        except ValueError:
            messagebox.showerror("XASS", "Интервал, лимит и срок хранения должны быть числами")
            return
        self.config.update(
            {
                "server_url": normalize_server_url(self.server_var.get()),
                "source_name": self.name_var.get().strip() or socket.gethostname(),
                "owner_name": self.owner_var.get().strip() or "red!",
                "source_type": "PC_AGENT",
                "interval_sec": interval,
                "auto_update": self.auto_update_var.get(),
                "transcription_enabled": bool(self.transcription_var.get()),
                "archive_folder": self.archive_folder_var.get().strip(),
                "archive_max_gb": max_gb,
                "archive_retention_days": retention_days,
                "desktop_managed": True,
                "theme": self.theme_var.get().strip() or THEME_CYBER,
                "sync_server_theme": bool(self.sync_server_theme_var.get()),
                "hermes_url": self.hermes_url_var.get().strip() or DEFAULT_HERMES_URL,
            }
        )
        save_config(self.config)
        self._log("Настройки сохранены")
        self.restart_agent()

    def import_connection_file(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self.root,
            title="Выберите файл подключения XASS",
            filetypes=(("Подключение XASS", "*.xass *.xass-connect *.json"), ("Все файлы", "*.*")),
        )
        if not selected:
            return
        self.import_connection_path(Path(selected))

    def _drop_connection_file(self, event: Any) -> None:
        try:
            paths = self.root.tk.splitlist(str(event.data))
        except (tk.TclError, AttributeError):
            paths = (str(getattr(event, "data", "")),)
        selected = next((Path(item) for item in paths if str(item).strip()), None)
        if selected is None:
            return
        self.import_connection_path(selected.expanduser().resolve())

    def import_connection_path(self, selected: Path) -> None:
        if self.preview:
            return
        try:
            profile = load_connection_file(selected)
        except ValueError as exc:
            messagebox.showerror("XASS", str(exc))
            return
        self._apply_connection_profile(profile, selected.name)

    def paste_connection(self) -> None:
        if self.preview:
            return
        try:
            profile = parse_connection_text(self.root.clipboard_get())
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("XASS", f"Не удалось прочитать конфиг из буфера:\n{exc}")
            return
        self._apply_connection_profile(profile, "буфер обмена")

    def _apply_connection_profile(self, profile: ConnectionProfile, source: str) -> None:
        self.server_var.set(profile.server_url)
        self.pair_var.set(profile.pair_code)
        if profile.source_name:
            self.name_var.set(profile.source_name)
        self.auto_update_var.set(profile.auto_update)
        if profile.e2e_public_jwk:
            self.config["owner_e2e_public_jwk"] = profile.e2e_public_jwk
        expires = profile.expires_at.astimezone().strftime("%H:%M")
        self.import_status_var.set(f"Конфиг из {source} принят · ключ действует до {expires}. Подключаю…")
        self._log(f"Импортирован файл подключения: {source}")
        self.root.after(180, self.pair)

    def pair(self) -> None:
        if self.preview or self._pairing:
            return
        code = self.pair_var.get().strip()
        if not code:
            messagebox.showwarning("XASS", "Введите одноразовый ключ или импортируйте xass-connect.xass")
            return
        if hasattr(self, "pair_button") and self.pair_button.winfo_exists():
            self.pair_button.configure(state="disabled", text="Подключение…")
        self._set_status("Подключение…", AMBER)
        server_input = self.server_var.get()
        source_name = self.name_var.get().strip() or socket.gethostname()
        try:
            interval = max(5, int(self.interval_var.get() or 30))
        except ValueError:
            self._pair_failed("Интервал обновления показателей должен быть числом")
            return
        auto_update = self.auto_update_var.get()
        self._pairing = True

        def worker() -> None:
            try:
                server = discover_backend_url(normalize_server_url(server_input))
                ensure_agent_keys(self.config)
                result = claim_pair_code(
                    server_url=server,
                    pair_code=code,
                    source_name=source_name,
                    source_type="PC_AGENT",
                    e2e_public_jwk=self.config.get("e2e_public_jwk"),
                    allow_insecure_http=bool(self.config.get("allow_insecure_http", False)),
                )
                self.config.update(
                    {
                        "server_url": server,
                        "source_name": str(result.get("source_name") or source_name),
                        "source_type": "PC_AGENT",
                        "api_key": str(result.get("agent_api_key") or ""),
                        "interval_sec": interval,
                        "auto_update": auto_update,
                        "desktop_managed": True,
                    }
                )
                if result.get("owner_e2e_public_jwk"):
                    self.config["owner_e2e_public_jwk"] = result.get("owner_e2e_public_jwk")
                save_config(self.config)
                self.root.after(0, lambda: self._paired_ok(server))
            except Exception as exc:
                self.root.after(0, lambda error=str(exc): self._pair_failed(error))

        threading.Thread(target=worker, daemon=True).start()

    def _pair_failed(self, error: str) -> None:
        self._pairing = False
        self._set_status("Ошибка подключения", RED)
        self.import_status_var.set("Не удалось подключиться. Проверьте адрес сервера и срок действия ключа.")
        if hasattr(self, "pair_button") and self.pair_button.winfo_exists():
            self.pair_button.configure(state="normal", text="Подключить")
        messagebox.showerror("XASS", f"Не удалось подключить агент:\n{error}")

    def _paired_ok(self, server: str) -> None:
        self._pairing = False
        self.server_var.set(server)
        self.name_var.set(str(self.config.get("source_name") or ""))
        self.pair_var.set("")
        self.import_status_var.set("Компьютер успешно привязан. Ключ зашифрован на этом Windows-аккаунте.")
        self._log("Pairing выполнен, персональный ключ сохранён локально")
        self._set_status("Подключён", GREEN)
        self.restart_agent()
        self.show_view("overview")
        messagebox.showinfo("XASS", "Компьютер подключён к серверу")

    def start_agent(self) -> None:
        if self._closing or self.preview:
            return
        if self.process and self.process.poll() is None:
            return
        # Always launch from the durable config. This also makes a fast restart
        # pick up a config imported or repaired outside the current GUI object.
        self.config = ensure_minimal_defaults(load_config())
        self.server_var.set(str(self.config.get("server_url") or self.server_var.get()))
        existing_status = load_agent_status() or {}
        try:
            existing_pid = int(existing_status.get("process_id") or 0)
            existing = psutil.Process(existing_pid) if existing_pid > 0 else None
            command = " ".join(existing.cmdline()).casefold() if existing is not None else ""
            if existing is not None and existing.is_running() and ("--agent" in command or "client_agent.py" in command):
                created_at = existing.create_time()
                if float(existing_status.get("updated_at") or 0) < created_at - 2:
                    raise ValueError("status belongs to a previous process")
                self.external_agent_pid = existing_pid
                self._external_agent_started_at = created_at
                self.agent_pid_var.set(str(existing_pid))
                self._set_status("Проверка состояния…", AMBER)
                return
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, TypeError):
            self.external_agent_pid = 0
        update_marker = UPDATE_MARKER
        if update_marker.exists():
            if self._update_is_running(update_marker):
                self._set_status("Устанавливается обновление…", AMBER)
                self._schedule_start(250)
                return
            update_marker.unlink(missing_ok=True)
        if not self.config.get("server_url") or not self.config.get("api_key"):
            self._set_status("Требуется подключение", AMBER)
            return
        args = (
            [sys.executable, "--agent", "--desktop-managed"]
            if is_installer_build()
            else [sys.executable, "-u", str(ROOT / "client_agent.py"), "--desktop-managed"]
        )
        environment = os.environ.copy()
        environment["PYTHONIOENCODING"] = "utf-8"
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONUNBUFFERED"] = "1"
        try:
            process = subprocess.Popen(
                args,
                cwd=str(DATA_ROOT if is_installer_build() else ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=environment,
            )
        except OSError as exc:
            self.last_error_var.set(str(exc))
            self._set_status("Агент не запущен", RED)
            self._log(f"[desktop] не удалось запустить агент: {exc}")
            return
        self.process = process
        self._agent_started_at = time.time()
        write_agent_status(
            "connecting",
            detail="Ожидание первого heartbeat",
            process_id=process.pid,
        )
        self._set_status("Подключение…", AMBER)
        threading.Thread(target=self._read_process, args=(process,), daemon=True).start()

    def _refresh_transcription_status(self) -> None:
        """Stage + percent of the first-time setup, written by the agent to status.json."""
        if self._closing or self.preview:
            return
        try:
            payload = read_transcription_status(DATA_ROOT)
            self.transcription_state_var.set(transcription_status_text(payload, bool(self.config.get("transcription_enabled"))))
            error = bool(payload and payload.get("state") == "error" and self.config.get("transcription_enabled"))
            if error != self._transcription_error:
                self._transcription_error = error
                button = self._transcription_retry
                if button is not None and button.winfo_exists():
                    if error:
                        button.pack(fill="x", pady=(6, 0))
                    else:
                        button.pack_forget()
        except (tk.TclError, OSError, ValueError):
            pass
        self.root.after(1500, self._refresh_transcription_status)

    def _refresh_agent_status(self) -> None:
        if self._closing:
            return
        if self.preview:
            return
        process = self.process
        if self.external_agent_pid:
            try:
                external = psutil.Process(self.external_agent_pid)
                alive = external.is_running() and external.create_time() == self._external_agent_started_at
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                alive = False
            if not alive:
                self.external_agent_pid = 0
                self.agent_pid_var.set("—")
                self.latency_var.set("—")
                self._set_status("Агент остановлен", RED)
                self.server_state_var.set("Не подтверждён")
                if not self._start_after_id:
                    self._schedule_start(750)
        active_pid = process.pid if process is not None and process.poll() is None else self.external_agent_pid
        if active_pid:
            payload = load_agent_status() or {}
            snapshot = connection_snapshot(payload, active_pid=active_pid, started_at=self._external_agent_started_at if self.external_agent_pid else self._agent_started_at, interval_sec=self.config.get("interval_sec") or 30)
            state, age, latency = snapshot["state"], snapshot["age"], snapshot["latency_ms"]
            self.agent_pid_var.set(str(active_pid))
            self.agent_version_var.set(str(payload.get("agent_version") or current_version()))
            self.latency_var.set(f"{latency:.0f} мс" if state == "online" and latency > 0 else "—")
            self.last_seen_var.set("Ожидаем первый ответ" if age is None else ("только что" if age < 3 else f"{age} сек. назад"))
            if not self._pairing:
                if state == "online":
                    self._set_status("В сети", GREEN)
                    self._restart_failures.clear()
                    self.server_state_var.set("Доступен")
                    self.last_error_var.set("Ошибок нет")
                elif state in {"offline", "stale"}:
                    self._set_status("Нет связи" if state == "offline" else "Ответ задерживается", RED if state == "offline" else AMBER)
                    detail = str(payload.get("last_error") or payload.get("detail") or "Сервер не отвечает") if state == "offline" else "Данные агента устарели. Проверьте соединение или перезапустите агент."
                    self.last_error_var.set(detail[-240:])
                    self.server_state_var.set("Нет подтверждения")
                else:
                    self._set_status("Ожидаем ответ…", AMBER)
        elif not self._pairing and not self._start_after_id and not update_in_progress():
            self.agent_pid_var.set("—")
            self.latency_var.set("—")
            self._set_status("Остановлен" if self.config.get("api_key") else "Требуется подключение", AMBER)
        payload_dict = payload if isinstance(locals().get("payload"), dict) else {}
        self._sync_server_theme(payload_dict)

        # Periodic Hermes status poll
        now = time.time()
        if hasattr(self, "_last_hermes_check") and now - getattr(self, "_last_hermes_check", 0) >= 10:
            self._last_hermes_check = now
            self._check_hermes_status_async(getattr(self, "_on_hermes_checked", None))

        try:
            self._surface_cast_playback()
        except Exception:
            pass
        self.root.after(750, self._refresh_agent_status)

    def _sync_server_theme(self, payload: dict[str, Any]) -> None:
        """Apply only a real canonical theme change, not aliases or casing churn."""
        sync_var = getattr(self, "sync_server_theme_var", None)
        theme_var = getattr(self, "theme_var", None)
        if sync_var is None or not sync_var.get() or not isinstance(payload, dict):
            return
        server_theme = payload.get("server_theme") or payload.get("theme")
        if not server_theme:
            return
        raw_server = str(server_theme).strip().lower()
        known_names = {name.lower() for name in ALL_THEMES}
        if raw_server not in THEME_ALIASES and raw_server not in known_names:
            return
        canonical_server = resolve_theme_name(raw_server)
        canonical_current = resolve_theme_name(theme_var.get()) if theme_var is not None else ""
        if canonical_server != canonical_current:
            self.set_theme(canonical_server, save=True)

    def _surface_cast_playback(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "preview", False):
            return
        from music_bridge import read_playback
        status = read_playback()
        if not isinstance(status, dict) or "state" not in status:
            return
        try:
            reveal = int(status.get("reveal") or 0)
        except (TypeError, ValueError):
            reveal = 0
        state = str(status.get("state") or "")
        track = status.get("track_id")
        active = state in {"loading", "playing", "paused", "error"} and isinstance(track, int) and not isinstance(track, bool) and track > 0
        seen = getattr(self, "_seen_reveal", None)
        surface = False
        if seen is None:
            self._seen_reveal = reveal
            surface = active
        elif reveal > seen:
            self._seen_reveal = reveal
            surface = True
        elif reveal < seen:
            self._seen_reveal = reveal
            surface = active
        if not surface:
            return
        self._show_from_tray()
        if getattr(self, "current_view", "") != "music":
            self.show_view("music")
        try:
            self.root.attributes("-topmost", True)
            self.root.after(500, self._drop_topmost)
        except tk.TclError:
            pass
        self._flash_window()

    def _drop_topmost(self) -> None:
        if getattr(self, "_closing", False):
            return
        try:
            self.root.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _flash_window(self) -> None:
        if os.name != "nt":
            return
        try:
            raw = int(self.root.winfo_id())
            parent = int(ctypes.windll.user32.GetParent(raw) or 0)
            hwnd = parent or raw

            class FLASHWINFO(ctypes.Structure):
                _fields_ = (
                    ("cbSize", ctypes.c_uint),
                    ("hwnd", ctypes.c_void_p),
                    ("dwFlags", ctypes.c_uint),
                    ("uCount", ctypes.c_uint),
                    ("dwTimeout", ctypes.c_uint),
                )

            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 3, 4, 0)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception:
            return

    def _refresh_update_status(self) -> None:
        if self._closing:
            return
        state = load_update_state()
        phase = str(state.get("phase") or "")
        labels = {
            "checking": "Проверка обновления",
            "downloading": "Скачивание",
            "verifying": "Проверка пакета",
            "installing": "Установка",
            "restarting": "Перезапуск",
            "health-check": "Проверка запуска",
        }
        in_progress = bool(state and update_in_progress())
        if in_progress:
            message = str(state.get("message") or labels.get(phase) or "Обновление выполняется")
            self.update_state_var.set(labels.get(phase) or "Обновление выполняется")
            self.update_detail_var.set(message)
            self._update_notice = ""
        elif self._update_checking:
            self.update_state_var.set("Проверка обновления…")
        elif self._update_notice:
            self.update_state_var.set(self._update_notice)
        else:
            try:
                result = json.loads(UPDATE_RESULT.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                result = {}
            if isinstance(result, dict) and result:
                result_version = str(result.get("version") or "").strip()
                if result.get("ok") and result_version:
                    self.update_state_var.set(f"Последняя установка: {result_version} · проверка не выполнялась")
                else:
                    self.update_state_var.set(str(result.get("message") or ("Готово" if result.get("ok") else "Ошибка")))
            elif not self._update_checking:
                self.update_state_var.set("Готово к проверке")
        progress = getattr(self, "update_progress", None)
        if progress is not None and progress.winfo_exists():
            busy = in_progress or self._update_checking
            if busy and not getattr(self, "_progress_running", False):
                progress.configure(mode="indeterminate")
                progress.start(15)
            elif not busy:
                progress.stop()
                progress.configure(mode="determinate", value=0)
            self._progress_running = busy
        button = getattr(self, "update_button", None)
        if button is not None and button.winfo_exists():
            button.configure(state="disabled" if in_progress or self._update_checking else "normal")
        self.root.after(700, self._refresh_update_status)

    def _update_is_running(self, marker: Path) -> bool:
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
            pid = int(payload.get("pid") or 0)
            started_at = float(payload.get("started_at") or marker.stat().st_mtime)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            try:
                return time.time() - marker.stat().st_mtime < 30
            except OSError:
                return False
        if pid <= 0:
            return time.time() - started_at < 30
        try:
            process = psutil.Process(pid)
            return process.is_running() and abs(process.create_time() - started_at) < 30
        except psutil.NoSuchProcess:
            return False
        except psutil.AccessDenied:
            return time.time() - started_at < 600

    def _read_process(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            self.log_queue.put(line.rstrip())
        code = process.wait()
        if process.pid in self._expected_stop_pids:
            self.log_queue.put("[desktop] агент остановлен для быстрого перезапуска")
        else:
            self.log_queue.put(f"[desktop] agent stopped with code {code}")
        self.root.after(0, lambda: self._agent_exited(process, code))

    def _agent_exited(self, process: subprocess.Popen[str], code: int) -> None:
        self._expected_stop_pids.discard(process.pid)
        if self.process is not process:
            return
        self.process = None
        if code == 76:
            self._set_status("Установка обновления…", AMBER)
            self._closing = True
            self.root.after(120, self._destroy_for_update)
            return
        self._set_status("Перезапуск…" if code == 75 else "Остановлен", AMBER if code == 75 else RED)
        if code == 75:
            self._schedule_start(120)
            return
        now = time.time()
        self._restart_failures = [stamp for stamp in self._restart_failures if now - stamp < 300]
        self._restart_failures.append(now)
        if len(self._restart_failures) <= 4 and not self._closing:
            delay = min(15_000, 750 * (2 ** (len(self._restart_failures) - 1)))
            self._set_status(f"Восстановление через {delay // 1000 + 1} сек.", AMBER)
            self._schedule_start(delay)
        else:
            self.last_error_var.set(f"Агент завершился с кодом {code}; автоперезапуск остановлен")

    def _schedule_start(self, delay_ms: int) -> None:
        if self._closing or self.preview:
            return
        if self._start_after_id is not None:
            try:
                self.root.after_cancel(self._start_after_id)
            except tk.TclError:
                pass
        self._start_after_id = self.root.after(delay_ms, self._run_scheduled_start)

    def _run_scheduled_start(self) -> None:
        self._start_after_id = None
        self.start_agent()

    def stop_agent(self) -> subprocess.Popen[str] | None:
        if self.preview:
            return None
        if self._start_after_id is not None:
            try:
                self.root.after_cancel(self._start_after_id)
            except tk.TclError:
                pass
            self._start_after_id = None
        process = self.process
        self.process = None
        if process and process.poll() is None:
            self._expected_stop_pids.add(process.pid)
            process.terminate()
        if self.external_agent_pid:
            try:
                external = psutil.Process(self.external_agent_pid)
                if external.create_time() == self._external_agent_started_at:
                    external.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                pass
            self.external_agent_pid = 0
        self._set_status("Остановлен", RED)
        return process

    def restart_agent(self) -> None:
        if self.preview:
            return
        external_pid = self.external_agent_pid
        process = self.stop_agent()
        self._set_status("Быстрый перезапуск…", AMBER)

        def worker() -> None:
            if process and process.poll() is None:
                try:
                    process.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=0.8)
                    except subprocess.TimeoutExpired:
                        pass
            if external_pid:
                try:
                    psutil.Process(external_pid).wait(timeout=1.5)
                except (psutil.NoSuchProcess, psutil.TimeoutExpired, psutil.AccessDenied):
                    pass
            self.root.after(0, lambda: self._schedule_start(80))

        threading.Thread(target=worker, daemon=True).start()

    def check_update(self) -> None:
        if self.preview:
            return
        if not self.config.get("api_key"):
            messagebox.showwarning("XASS", "Сначала подключите компьютер")
            return
        if self._update_checking or update_in_progress():
            messagebox.showinfo("XASS", "Проверка или установка обновления уже выполняется")
            return
        self._update_checking = True
        self._update_notice = ""
        self.update_state_var.set("Проверка обновления…")
        self.update_detail_var.set("Запрашиваем актуальную версию на вашем сервере.")
        button = getattr(self, "update_button", None)
        if button and button.winfo_exists():
            button.configure(state="disabled", text="Проверка…")

        def worker() -> None:
            try:
                server = discover_backend_url(str(self.config.get("server_url")))
                server = require_secret_transport(
                    server, allow_insecure_http=self.config.get("allow_insecure_http") is True,
                )
                with create_http_client(
                    server,
                    timeout=25,
                    trust_env=bool(self.config.get("trust_env_proxy", False)),
                ) as client:
                    response = client.get(
                        f"{server}/agent/update-manifest",
                        headers={"X-Api-Key": self.config["api_key"]},
                        params={"agent_version": current_version(), "agent_revision": current_revision(), "agent_distribution": "installer" if is_installer_build() else "source"},
                    )
                    if response.status_code == 404:
                        raise RuntimeError("Сначала обновите сервер XASS: эта версия сервера не поддерживает отдельную проверку обновлений.")
                    response.raise_for_status()
                    data = response.json()
                manifest_key = "installer_update" if is_installer_build() else "update"
                manifest = data.get(manifest_key) if isinstance(data, dict) else None
                if not isinstance(manifest, dict) or not manifest.get("available"):
                    self.root.after(0, lambda: self._update_checked(None, ""))
                    return
                self.root.after(0, lambda: self._update_checked(manifest, ""))
            except Exception as exc:
                self.root.after(0, lambda error=str(exc): self._update_checked(None, error))

        threading.Thread(target=worker, daemon=True).start()

    def _update_checked(self, manifest: dict[str, Any] | None, error: str) -> None:
        self._update_checking = False
        button = getattr(self, "update_button", None)
        if button and button.winfo_exists():
            button.configure(state="normal", text="Проверить обновление")
        if error:
            self._update_notice = "Ошибка проверки"
            self.update_state_var.set("Ошибка проверки")
            self.update_detail_var.set(error[-240:])
            self.last_error_var.set(error[-240:])
            messagebox.showerror("XASS", f"Не удалось проверить обновление:\n{error}")
            return
        if manifest is None:
            self._update_notice = "Установлена актуальная версия"
            self.update_state_var.set("Установлена актуальная версия")
            self.update_detail_var.set(f"Проверено {datetime.now().strftime('%H:%M')}. Вы используете последнюю доступную версию.")
            messagebox.showinfo("XASS", "Установлена актуальная версия")
            return
        self._confirm_update(manifest)

    def _confirm_update(self, manifest: dict[str, Any]) -> None:
        version = str(manifest.get("version") or "")
        self._update_notice = f"Доступна версия {version}"
        self.update_detail_var.set("Обновление готово к установке. Привязка компьютера и архив сохранятся.")
        if not messagebox.askyesno("XASS", f"Доступна версия {version}. Установить сейчас?"):
            return
        # Do not let the background agent download the same package in parallel
        # with a manual update from the desktop UI.
        self.stop_agent()
        self._set_status("Скачивание обновления…", AMBER)
        self.update_state_var.set("Скачивание обновления…")

        def worker() -> None:
            try:
                version = str(manifest.get("version") or "")
                revision = str(manifest.get("revision") or "")
                with update_operation(version, revision) as operation:
                    def report(message: str) -> None:
                        self.log_queue.put(message)
                        operation.phase("downloading", message)

                    if is_installer_build():
                        installer = download_installer_update(
                            manifest,
                            api_key=str(self.config.get("api_key")),
                            trust_env=bool(self.config.get("trust_env_proxy", False)),
                            allow_insecure_http=self.config.get("allow_insecure_http") is True,
                            progress=report,
                        )
                        operation.phase("verifying", "Установщик проверен")
                        launch_installer_update(
                            installer,
                            wait_pid=os.getpid(),
                            expected_version=version,
                            expected_revision=revision,
                        )
                    else:
                        stage = download_update(
                            manifest,
                            api_key=str(self.config.get("api_key")),
                            trust_env=bool(self.config.get("trust_env_proxy", False)),
                            allow_insecure_http=self.config.get("allow_insecure_http") is True,
                            progress=report,
                        )
                        operation.phase("verifying", "Пакет проверен")
                        launch_update_helper(stage, manifest, command_id=None, restart_target="desktop", minimized=False)
                self.root.after(0, self._destroy_for_update)
            except Exception as exc:
                self.root.after(0, lambda error=str(exc): self._update_failed(error))

        threading.Thread(target=worker, daemon=True).start()

    def _update_failed(self, error: str) -> None:
        self._update_notice = "Ошибка обновления"
        self.update_state_var.set("Ошибка обновления")
        self.update_detail_var.set(error[-240:])
        self.last_error_var.set(error[-240:])
        messagebox.showerror("XASS", f"Обновление не установлено:\n{error}")
        self._schedule_start(120)

    def _drain_logs(self) -> None:
        processed = 0
        while processed < LOG_DRAIN_BATCH:
            try:
                line = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self._log(line, refresh_home=False)
            processed += 1
        if processed:
            self._schedule_home_events_refresh()
        delay = LOG_DRAIN_BACKLOG_MS if not self.log_queue.empty() else LOG_DRAIN_IDLE_MS
        self.root.after(delay, self._drain_logs)

    def _persist_logs(self) -> None:
        while True:
            line = self._log_persist_queue.get()
            if line is None:
                return
            append_log(line)

    def _queue_persisted_log(self, line: str) -> None:
        if getattr(self, "_closing", False):
            return
        try:
            self._log_persist_queue.put_nowait(line)
        except queue.Full:
            try:
                self._log_persist_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._log_persist_queue.put_nowait(line)
            except queue.Full:
                pass

    def _stop_log_persistence(self) -> None:
        writer = getattr(self, "_log_persist_thread", None)
        pending = getattr(self, "_log_persist_queue", None)
        if writer is None or pending is None:
            return
        # Mark the writer stopped before queuing the sentinel so repeated Tk
        # destroy callbacks stay idempotent.  Never join here: append_log may
        # currently be waiting on slow disk I/O and this method runs on Tk.
        self._log_persist_thread = None
        try:
            pending.put_nowait(None)
        except queue.Full:
            try:
                pending.get_nowait()
            except queue.Empty:
                pass
            try:
                pending.put_nowait(None)
            except queue.Full:
                pass

    def _schedule_home_events_refresh(self) -> None:
        if self._closing or self.current_view != "overview":
            return
        if self._home_events_refresh_after is not None:
            return

        def refresh() -> None:
            self._home_events_refresh_after = None
            if self._closing or self.current_view != "overview":
                return
            callback = getattr(self, "_render_home_events", None)
            if callback is not None:
                callback()

        self._home_events_refresh_after = self.root.after_idle(refresh)

    def _log(self, line: str, *, refresh_home: bool = True) -> None:
        stamped = f"{datetime.now().strftime('%H:%M:%S')}  {line}"
        if not self.preview:
            self._queue_persisted_log(stamped)
        self.history.append(stamped)
        self.history = self.history[-1000:]
        if refresh_home:
            self._schedule_home_events_refresh()
        if "Скачивание" in line or "Повторная загрузка" in line:
            self.update_detail_var.set(line.strip())
        elif "heartbeat failed" in line:
            self.last_error_var.set(line[-240:])
        for attr in ("overview_log", "full_log"):
            widget = getattr(self, attr, None)
            if widget and widget.winfo_exists():
                widget.configure(state="normal")
                widget.insert("end", stamped + "\n")
                widget.see("end")
                widget.configure(state="disabled")

    def _setup_tray(self) -> None:
        if pystray is None or Image is None:
            return
        icon_path = _resource_path("assets/xass-icon.png")
        if not icon_path.is_file():
            return
        try:
            image = Image.open(icon_path).convert("RGBA")
            menu = pystray.Menu(
                pystray.MenuItem("Открыть XASS", lambda _icon, _item: self.root.after(0, self._show_from_tray), default=True),
                pystray.MenuItem("XASS AI", pystray.Menu(
                    pystray.MenuItem(self._tray_hermes_status_text, None, enabled=False),
                    pystray.MenuItem("Запустить задачу агента", lambda _icon, _item: self.root.after(0, self.open_hermes_prompt_dialog)),
                )),
                pystray.MenuItem("Проверить соединение", lambda _icon, _item: self.root.after(0, self.check_connection)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Выйти", lambda _icon, _item: self.root.after(0, self.exit_application)),
            )
            self.tray_icon = pystray.Icon("XASS", image, "XASS", menu)
            self.tray_icon.run_detached()
        except Exception as exc:
            self.tray_icon = None
            self._log(f"[desktop] системный трей недоступен: {exc}")

    def _show_from_tray(self) -> None:
        self._hidden_to_tray = False
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass

    def local_music(self):
        player = getattr(self, "_local_music", None)
        if player is None:
            player = MusicPlayer()
            self._local_music = player
        return player

    def _close_local_music(self) -> None:
        player = getattr(self, "_local_music", None)
        if player is not None:
            self._local_music = None
            closer = threading.Thread(
                target=player.close,
                name="xass-desktop-music-close",
                daemon=True,
            )
            self._local_music_close_thread = closer
            closer.start()

    def _install_after_guard(self) -> None:
        # Workers and tray callbacks use root.after to re-enter Tk. Closing the
        # window must reject their late results rather than register commands
        # against an already destroyed root.
        self._tk_after = self.root.after
        self.root.after = self._guarded_after
        self.root.bind("<Destroy>", self._on_root_destroy, add="+")

    def _guarded_after(self, milliseconds, callback=None, *args):
        if getattr(self, "_closing", False):
            return None
        try:
            timer = self._tk_after(milliseconds, callback, *args)
            # Shutdown can race a worker's cross-thread call into Tcl.
            if getattr(self, "_closing", False) and timer is not None:
                self.root.after_cancel(timer)
                return None
            return timer
        except (tk.TclError, RuntimeError):
            if not getattr(self, "_closing", False):
                raise
            return None

    def _on_root_destroy(self, event) -> None:
        if event.widget is self.root:
            self._cancel_after_callbacks()

    def _cancel_after_callbacks(self) -> None:
        self._closing = True
        self._stop_log_persistence()
        # Tk.destroy removes Python Tcl commands, not the pending Tcl timers.
        # Cancel this interpreter's timers first, including widget paint jobs.
        try:
            timers = self.root.tk.call("after", "info")
            for timer in timers:
                # Only cancel the event. Each widget owns its registered Python
                # command and will delete it during destroy; root.after_cancel
                # would delete a child's command twice during that teardown.
                self.root.tk.call("after", "cancel", timer)
        except (tk.TclError, RuntimeError):
            pass
        for attr in ("_music_cast_pump", "_music_local_pump"):
            pump = getattr(self, attr, None)
            if pump is not None:
                pump.close()
                setattr(self, attr, None)

    def close(self) -> None:
        if self.preview:
            self._cancel_after_callbacks()
            self._close_local_music()
            self.root.destroy()
            return
        # Closing the window keeps the background agent alive. A deliberate exit
        # remains available from the tray menu.
        self._hidden_to_tray = True
        if self.tray_icon is not None:
            self.root.withdraw()
            self._log("[desktop] окно скрыто в трей; агент продолжает работу")
        else:
            self.root.iconify()

    def _destroy_for_update(self) -> None:
        self._cancel_after_callbacks()
        self._close_local_music()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()

    def exit_application(self) -> None:
        self._cancel_after_callbacks()
        self._close_local_music()
        self.stop_agent()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()



    def _tray_hermes_status_text(self, _item: Any = None) -> str:
        return "Статус: В сети" if getattr(self, "_hermes_online", False) else "Статус: Не в сети"

    def open_hermes_webui(self) -> None:
        try:
            from hermes_client import get_hermes_webui_url
        except ModuleNotFoundError:
            from pc_client.hermes_client import get_hermes_webui_url
        try:
            current_url = self.hermes_url_var.get().strip() if hasattr(self, "hermes_url_var") else ""
            url = get_hermes_webui_url({"hermes_url": current_url or DEFAULT_HERMES_URL})
        except ValueError as exc:
            messagebox.showerror("XASS AI", str(exc), parent=self.root)
            return
        webbrowser.open(url)
        self._log(f"Открыт XASS AI Web UI: {url}")

    def open_hermes_prompt_dialog(self) -> None:
        self._show_from_tray()
        if self._hermes_dialog is not None:
            try:
                if self._hermes_dialog.winfo_exists():
                    self._hermes_dialog.lift()
                    self._hermes_dialog.focus_force()
                    return
            except tk.TclError:
                self._hermes_dialog = None
        self._hermes_dialog = HermesPromptDialog(self)

    def _check_hermes_status_async(self, callback: Callable[[dict[str, Any]], None] | None = None) -> None:
        url = str(
            getattr(self, "hermes_url_var", None)
            and self.hermes_url_var.get().strip()
            or self.config.get("hermes_url")
            or DEFAULT_HERMES_URL
        )

        def worker() -> None:
            try:
                from hermes_client import check_hermes_status
            except ModuleNotFoundError:
                from pc_client.hermes_client import check_hermes_status
            res = check_hermes_status(url, timeout=2.0)

            def apply_result() -> None:
                self._hermes_online = res.get("online") is True
                if callback is not None:
                    callback(res)

            try:
                self.root.after(0, apply_result)
            except (tk.TclError, AttributeError):
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _on_hermes_checked(self, res: dict[str, Any]) -> None:
        online = res.get("online") is True
        self._hermes_online = online
        if online:
            lat = res.get("latency_ms", 0)
            self._hermes_status_text_var.set(f"В сети · {res.get('url')} · {lat:.0f} мс")
            if hasattr(self, "hermes_dot_label") and self.hermes_dot_label.winfo_exists():
                self.hermes_dot_label.configure(fg=GREEN)
        else:
            self._hermes_status_text_var.set(f"Не в сети ({res.get('url')})")
            if hasattr(self, "hermes_dot_label") and self.hermes_dot_label.winfo_exists():
                self.hermes_dot_label.configure(fg=RED)

    def set_theme(self, theme_name: str, *, save: bool = True, initial: bool = False) -> None:
        try:
            from themes import apply_theme_colors, get_theme, resolve_theme_name
        except ModuleNotFoundError:
            from pc_client.themes import apply_theme_colors, get_theme, resolve_theme_name
        canonical = resolve_theme_name(theme_name)
        self.theme_var.set(canonical)
        palette = apply_theme_colors(canonical)

        if save:
            self.config["theme"] = canonical
            save_config(self.config)
            self._log(f"Тема оформления изменена: {canonical}")

        if not initial:
            # Update root window background
            self.root.configure(bg=palette["BG"])
            self._style_window_frame()

            # Update ttk styles
            style = ttk.Style(self.root)
            style.configure(
                "XASS.Vertical.TScrollbar",
                background=palette["HOVER"],
                darkcolor=palette["HOVER"],
                lightcolor=palette["HOVER"],
                troughcolor=palette["BG"],
                bordercolor=palette["BG"],
                arrowcolor=palette["MUTED"],
            )
            style.map("XASS.Vertical.TScrollbar", background=[("active", palette["ACCENT"])])
            style.configure(
                "XASS.Horizontal.TProgressbar",
                background=palette["ACCENT"],
                troughcolor=palette["FIELD"],
                bordercolor=palette["FIELD"],
                lightcolor=palette["ACCENT"],
                darkcolor=palette["ACCENT"],
            )

            # Re-style sidebar and body canvas
            if hasattr(self, "sidebar") and self.sidebar.winfo_exists():
                self.sidebar.configure(bg=palette["SIDEBAR"])
            if hasattr(self, "navigation_canvas") and self.navigation_canvas.winfo_exists():
                self.navigation_canvas.configure(bg=palette["SIDEBAR"])
            if hasattr(self, "navigation_content") and self.navigation_content.winfo_exists():
                self.navigation_content.configure(bg=palette["SIDEBAR"])
                for child in self.navigation_content.winfo_children():
                    if isinstance(child, tk.Label):
                        child.configure(bg=palette["SIDEBAR"])
            for btn in getattr(self, "nav_buttons", {}).values():
                if btn.winfo_exists():
                    btn.configure(
                        bg=palette["SIDEBAR"],
                        fg=palette.get("NAV_FG", "#a3a3b0"),
                        activebackground=palette.get("NAV_ACTIVE_BG", "#2a2a34"),
                        activeforeground=palette["TEXT"],
                        parent_bg=palette["SIDEBAR"],
                    )
            if hasattr(self, "sidebar_chip") and self.sidebar_chip.winfo_exists():
                self.sidebar_chip.configure(
                    bg=palette.get("SIDEBAR_CARD", "#1c1c24"),
                    parent_bg=palette["SIDEBAR"],
                    border_color=palette.get("SIDEBAR_BORDER", "#2e2e3a"),
                )
            if hasattr(self, "body_canvas") and self.body_canvas.winfo_exists():
                self.body_canvas.configure(bg=palette["BG"])
            if hasattr(self, "content") and self.content.winfo_exists():
                self.content.configure(bg=palette["BG"])

            # Refresh view with new colors
            if hasattr(self, "current_view"):
                self.show_view(self.current_view)



class HermesPromptDialog(tk.Toplevel):
    """Quick prompt dialog for the local XASS AI service."""

    def __init__(self, app: XassDesktop) -> None:
        super().__init__(app.root)
        self.app = app
        self.title("XASS AI — Запрос")
        self.configure(bg=BG)
        self.transient(app.root)
        if winui_frame is not None:
            winui_frame.apply_winui_dialog_styling(self, theme_name=app.theme_var.get())
        self.minsize(580, 500)
        self.geometry("660x540")
        self._executing = False

        card = RoundedPanel(self, bg=CARD, parent_bg=BG, radius=12, padx=24, pady=20, border_color=LINE)
        card.pack(fill="both", expand=True, padx=16, pady=16)

        # Header
        header = tk.Frame(card, bg=CARD)
        header.pack(fill="x", pady=(0, 14))
        icon_badge(header, "terminal", size=24, color=ACCENT).pack(side="left", padx=(0, 12))
        title_box = tk.Frame(header, bg=CARD)
        title_box.pack(side="left", fill="x", expand=True)
        tk.Label(title_box, text="XASS AI", bg=CARD, fg=TEXT, font=winui_font("subtitle", 16)).pack(anchor="w")

        # Live Status
        self.status_var = tk.StringVar(value="Проверка связи…")
        status_row = tk.Frame(title_box, bg=CARD)
        status_row.pack(anchor="w", pady=(3, 0))
        self.status_dot = tk.Label(status_row, text="●", bg=CARD, fg=GREEN if app._hermes_online else RED, font=winui_font("caption", 9))
        self.status_dot.pack(side="left")
        self.status_lbl = tk.Label(status_row, textvariable=self.status_var, bg=CARD, fg=MUTED, font=winui_font("caption", 9))
        self.status_lbl.pack(side="left", padx=(6, 0))

        # Prompt entry
        tk.Label(card, text="Задача или prompt для агента (Ctrl+Enter для запуска):", bg=CARD, fg=TEXT, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(8, 4))
        self.prompt_entry = tk.Text(
            card,
            bg=FIELD,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            height=4,
            font=("Segoe UI", 10),
            padx=10,
            pady=8,
            wrap="word",
        )
        self.prompt_entry.pack(fill="x", pady=(0, 12))
        self.prompt_entry.focus_set()
        self.prompt_entry.bind("<Control-Return>", lambda _e: self.run_task())

        # Action Buttons
        actions = tk.Frame(card, bg=CARD)
        actions.pack(fill="x", pady=(0, 14))
        self.run_btn = ModernButton(actions, text="Запустить задачу", command=self.run_task, bg=ACCENT, fg="#12131c", activebackground=ACCENT_SOFT, padx=16, pady=8)
        self.run_btn.pack(side="left")
        self.check_btn = ModernButton(actions, text="Обновить статус", command=self.refresh_status, bg=HOVER, fg=TEXT, padx=12, pady=8)
        self.check_btn.pack(side="left", padx=(8, 0))
        self.close_btn = ModernButton(actions, text="Закрыть", command=self.destroy, bg=HOVER, fg=MUTED, padx=12, pady=8)
        self.close_btn.pack(side="right")

        # Output / Results
        tk.Label(card, text="Результат выполнения:", bg=CARD, fg=MUTED, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(4, 4))
        self.output_text = DarkScrolledText(card, bg=FIELD, fg=TEXT, font=("Consolas", 10), padx=10, pady=8, relief="flat", wrap="word", height=9)
        self.output_text.pack(fill="both", expand=True)

        self._closed = False
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Destroy>", self._on_dialog_destroy, add="+")
        self.refresh_status()

    def _on_dialog_destroy(self, event: Any = None) -> None:
        if event is None or event.widget is self:
            self._closed = True

    def refresh_status(self) -> None:
        if getattr(self, "_closed", False):
            return
        url = self.app.hermes_url_var.get().strip() or DEFAULT_HERMES_URL
        self.status_var.set(f"Проверка {url}…")
        self.status_dot.configure(fg=AMBER)

        def worker() -> None:
            try:
                from hermes_client import check_hermes_status
            except ModuleNotFoundError:
                from pc_client.hermes_client import check_hermes_status
            res = check_hermes_status(url, timeout=2.0)
            if getattr(self, "_closed", False):
                return
            try:
                if self.winfo_exists():
                    self.after(0, lambda: self._apply_status(res))
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _apply_status(self, res: dict[str, Any]) -> None:
        online = res.get("online") is True
        self.app._hermes_online = online
        if online:
            lat = res.get("latency_ms", 0)
            self.status_var.set(f"В сети ({res.get('url')}) · {lat:.0f} мс")
            self.status_dot.configure(fg=GREEN)
        else:
            self.status_var.set(f"Не в сети ({res.get('url')})")
            self.status_dot.configure(fg=RED)

    def run_task(self) -> None:
        if self._executing:
            return
        prompt = self.prompt_entry.get("1.0", "end").strip()
        if not prompt:
            messagebox.showwarning("XASS AI", "Введите текст запроса", parent=self)
            return

        self._executing = True
        self.run_btn.configure(state="disabled", text="Выполняется…")
        self.output_text.delete("1.0", "end")
        self.output_text.insert("end", "▶ Проверка запроса XASS AI…\n\n")

        url = self.app.hermes_url_var.get().strip() or DEFAULT_HERMES_URL

        def worker() -> None:
            try:
                from hermes_client import send_hermes_prompt
            except ModuleNotFoundError:
                from pc_client.hermes_client import send_hermes_prompt
            result = send_hermes_prompt(prompt, hermes_url=url)
            try:
                self.after(0, lambda: self._apply_result(result))
            except (tk.TclError, AttributeError):
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _apply_result(self, result: dict[str, Any]) -> None:
        self._executing = False
        self.run_btn.configure(state="normal", text="Запустить задачу")
        self.output_text.delete("1.0", "end")
        if result.get("ok") is True:
            resp = result.get("response", "")
            lat = result.get("latency_ms", 0)
            self.output_text.insert("end", f"✓ Завершено за {lat:.0f} мс\n\n{resp}\n")
            preview = (result.get("prompt", "")[:50] + "…") if len(result.get("prompt", "")) > 50 else result.get("prompt", "")
            self.app._log(f"XASS AI: запрос выполнен: {preview}")
        else:
            err = result.get("error", "Неизвестная ошибка")
            self.output_text.insert("end", f"✗ Запрос недоступен:\n{err}\n\nЛокальный адрес: {result.get('url', DEFAULT_HERMES_URL)}")
            self.app._log(f"XASS AI: {err}")

def main() -> None:
    if "--desktop-process-sample" in sys.argv:
        # Private read-only helper: no config loading, GUI, agent or PC actions.
        try:
            index = sys.argv.index("--desktop-process-sample")
            output = Path(sys.argv[index + 1])
            if (output.name != "processes.json" or output.parent.is_symlink()
                    or not output.parent.name.startswith("xass-process-sample-")
                    or output.parent.parent.resolve() != Path(tempfile.gettempdir()).resolve()):
                return
            with output.open("x", encoding="utf-8") as stream:
                json.dump(XassDesktop._collect_process_rows(), stream, ensure_ascii=True)
        except (IndexError, OSError, psutil.Error):
            pass
        return
    if "--health-check" in sys.argv:
        try:
            version = current_version()
            if not version or version == "0.0.0":
                raise ValueError("version metadata is missing")
            config_path = DATA_ROOT / "config.json"
            if config_path.exists():
                payload = json.loads(config_path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("config.json is invalid")
            if "--expected-version" in sys.argv:
                index = sys.argv.index("--expected-version")
                expected = sys.argv[index + 1]
                if version != expected:
                    raise ValueError(f"expected {expected}, got {version}")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            raise SystemExit(1)
        raise SystemExit(0)
    if "--agent" in sys.argv:
        sys.argv = [sys.argv[0], *[arg for arg in sys.argv[1:] if arg != "--agent"]]
        from client_agent import main as agent_main

        agent_main()
        return
    if "--preview" not in sys.argv:
        configure_utf8_logging()
    parser = argparse.ArgumentParser(description="XASS desktop PC agent")
    parser.add_argument("--minimized", action="store_true")
    parser.add_argument("--preview", action="store_true", help="show the interface without starting the agent")
    parser.add_argument("connection_file", nargs="?", help="XASS connection profile to import")
    args = parser.parse_args()
    _configure_windows_process()
    instance = acquire_single_instance("XASS-desktop-preview" if args.preview else "XASS-desktop-GUI")
    if instance is None:
        return
    try:
        root = TkinterDnD.Tk() if TkinterDnD is not None else tk.Tk()
        app = XassDesktop(root, minimized=args.minimized, preview=args.preview)
        if args.connection_file:
            profile_path = Path(args.connection_file).expanduser().resolve()
            root.after(350, lambda: app.import_connection_path(profile_path))
        root.mainloop()
    finally:
        instance.close()


if __name__ == "__main__":
    main()


