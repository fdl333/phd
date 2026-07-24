"""Tkinter desktop GUI for PH Downloader.

This file owns the visible queue, browser handoff socket, saved settings, and
the background yt-dlp worker. The worker never touches Tk widgets directly; it
posts small event dictionaries into `self.events`, and the Tk thread consumes
those events in `_handle_event`.
"""

from __future__ import annotations

import queue
import json
import os
import socket
import sys
import threading
import time
import traceback
import tkinter as tk
import webbrowser
from urllib.parse import parse_qs, urlparse
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ph_downloader import DEFAULT_FORMAT, DEFAULT_OUTPUT_DIR, DEFAULT_TEMPLATE


APP_VERSION = "1.0.0"
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
LOG_FILE = APP_DIR / "ph_downloader_debug.log"
CONFIG_FILE = APP_DIR / "config.json"
BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 49273
SAVED_QUEUE_KEY = "saved_queue"


class DownloadCanceled(Exception):
    """Raised inside yt-dlp's progress hook when the user cancels an item."""

    pass


def write_log(message: str) -> None:
    """Append one timestamped diagnostic line beside the source or frozen EXE."""
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOG_FILE.open("a", encoding="utf-8") as log_file:
        log_file.write(f"[{timestamp}] {message}\n")


def load_config() -> dict[str, str]:
    """Load persisted settings and the optional saved queue."""
    if not CONFIG_FILE.exists():
        return {}
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        write_log(f"Unable to load config: {exc}")
        return {}
    return data if isinstance(data, dict) else {}


def save_config(config: dict[str, str]) -> None:
    """Persist settings without crashing the GUI if the file cannot be written."""
    try:
        CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")
    except OSError as exc:
        write_log(f"Unable to save config: {exc}")


def parse_startup_urls(args: list[str]) -> list[str]:
    """Extract URLs passed either directly or through the phdownloader:// scheme."""
    urls: list[str] = []
    for arg in args:
        cleaned = arg.strip()
        if not cleaned:
            continue

        parsed = urlparse(cleaned)
        if parsed.scheme == "phdownloader":
            target = parse_qs(parsed.query).get("url", [""])[0].strip()
            if target:
                urls.append(target)
        elif parsed.scheme in {"http", "https"}:
            urls.append(cleaned)

    return urls


def send_urls_to_running_instance(urls: list[str]) -> bool:
    """Forward URLs to an existing GUI through the local bridge socket."""
    if not urls:
        return False

    try:
        with socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=0.5) as client:
            payload = json.dumps({"type": "enqueue_urls", "urls": urls}).encode("utf-8")
            client.sendall(payload + b"\n")
        return True
    except OSError:
        return False


class YtdlpLogger:
    """Route yt-dlp messages into the app log instead of stdout/stderr."""

    def debug(self, message: str) -> None:
        """Record yt-dlp debug lines only when yt-dlp labels them as debug."""
        if message.startswith("[debug] "):
            write_log(message)

    def warning(self, message: str) -> None:
        """Record non-fatal yt-dlp warnings."""
        write_log(f"yt-dlp warning: {message}")

    def error(self, message: str) -> None:
        """Record yt-dlp errors before the worker reports failure to the GUI."""
        write_log(f"yt-dlp error: {message}")


@dataclass
class DownloadItem:
    """All UI state and metadata for one row in the download list."""

    url: str
    status_var: tk.StringVar
    detail_var: tk.StringVar
    progress_var: tk.DoubleVar
    canceled: bool = False
    removed: bool = False
    row: ttk.Frame | None = None
    detail_label: ttk.Label | None = None
    progress_bar: ttk.Progressbar | None = None
    file_path: Path | None = None


class GuiProgress:
    """Convert yt-dlp progress-hook updates into GUI-thread events."""

    def __init__(self, events: queue.Queue, item_index: int, worker_id: int, is_canceled):
        """Store the row index, worker generation, and cancel callback."""
        self.events = events
        self.item_index = item_index
        self.worker_id = worker_id
        self.is_canceled = is_canceled
        self.last_emit_time = 0.0
        self.last_percent = -1.0
        self.finished_path: Path | None = None
        self.finished_paths: list[Path] = []
        self.finished_count = 0

    def hook(self, data: dict) -> None:
        """Receive yt-dlp progress data and send lightweight UI events."""
        if self.is_canceled():
            raise DownloadCanceled("Download canceled")

        status = data.get("status")

        if status == "downloading":
            downloaded = int(data.get("downloaded_bytes") or 0)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            total = int(total) if total else 0
            percent = (downloaded / total * 100) if total else 0
            now = time.monotonic()
            if percent < 100 and now - self.last_emit_time < 0.25 and abs(percent - self.last_percent) < 0.5:
                return
            self.last_emit_time = now
            self.last_percent = percent

            speed = data.get("speed")
            eta = data.get("eta")
            filename = Path(data.get("filename") or "").name

            details: list[str] = []
            if filename:
                details.append(filename)
            if speed:
                details.append(f"{speed / 1024 / 1024:.2f} MiB/s")
            if eta is not None:
                details.append(f"ETA {round(float(eta))}s")

            self.events.put(
                {
                    "type": "progress",
                    "index": self.item_index,
                    "worker_id": self.worker_id,
                    "percent": percent,
                    "detail": " | ".join(details),
                }
            )

        elif status == "finished":
            filename = data.get("filename")
            self.finished_path = Path(filename) if filename else None
            if self.finished_path:
                self.finished_paths.append(self.finished_path)
            self.finished_count += 1
            detail = f"Finished file: {self.finished_path.name}" if self.finished_path else "Finished file"
            self.events.put(
                {
                    "type": "file_finished",
                    "index": self.item_index,
                    "worker_id": self.worker_id,
                    "percent": 100,
                    "detail": detail,
                }
            )


class DownloaderGui(tk.Tk):
    """Main application window and coordinator for downloads."""

    def __init__(self, initial_urls: list[str] | None = None) -> None:
        """Create the window, restore settings, and start event/bridge polling."""
        super().__init__()
        self.title(f"PH Downloader v{APP_VERSION}")
        self.minsize(860, 560)
        self.report_callback_exception = self._log_tk_exception

        self.events: queue.Queue = queue.Queue()
        self.download_queue: queue.Queue[tuple[int, str]] = queue.Queue()
        self.items: list[DownloadItem] = []
        self._scroll_region_after_id: str | None = None
        self.worker: threading.Thread | None = None
        self.worker_generation = 0
        self.is_downloading = False
        self.config = load_config()
        self._closing = False

        self.output_var = tk.StringVar(value=self.config.get("output_dir", str(DEFAULT_OUTPUT_DIR)))
        self.cookies_var = tk.StringVar(value=self.config.get("cookies_file", ""))
        self.summary_var = tk.StringVar(value="Ready")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._start_bridge_server()
        self.after(100, self._process_events)
        self.after(200, lambda: self.restore_startup_queue(initial_urls or []))
        write_log("GUI started")

    def _build_ui(self) -> None:
        """Create the controls, queue canvas, styles, and bottom status bar."""
        self.style = ttk.Style(self)
        app_bg = "#eef0f4"
        panel_bg = "#ffffff"
        row_bg = "#f8f9fb"
        input_bg = "#ffffff"
        border = "#aeb4c0"
        text = "#20242c"
        muted = "#687080"
        accent = "#d91f6d"
        accent_hover = "#b9185a"
        danger_bg = "#ffe6ee"
        danger_hover = "#ffd2e0"
        queued_bar = "#c7ccd6"
        running = "#b98500"
        running_bar = "#f2b705"
        done = "#16834a"
        done_bar = "#2fbf71"
        failed = "#c02645"
        failed_bar = "#e05267"
        stopped_bar = "#9aa3af"

        self.configure(bg=app_bg)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass

        self.style.configure(".", background=app_bg, foreground=text, fieldbackground=input_bg)
        self.style.configure("TFrame", background=app_bg)
        self.style.configure("Panel.TFrame", background=panel_bg)
        self.style.configure("Queue.TFrame", background=row_bg)
        self.style.configure("TLabel", background=app_bg, foreground=text)
        self.style.configure("Muted.TLabel", background=row_bg, foreground=muted)
        self.style.configure("QueuedFile.TLabel", background=row_bg, foreground=text)
        self.style.configure("RunningFile.TLabel", background=row_bg, foreground=running)
        self.style.configure("DoneFile.TLabel", background=row_bg, foreground=done)
        self.style.configure("FailedFile.TLabel", background=row_bg, foreground=failed)
        self.style.configure("CanceledFile.TLabel", background=row_bg, foreground=muted)
        self.style.configure("TButton", background="#e4e7ee", foreground=text, borderwidth=0, padding=(10, 5))
        self.style.map("TButton", background=[("active", "#d8dde8"), ("disabled", "#edf0f5")], foreground=[("disabled", "#8b93a1")])
        self.style.configure("Accent.TButton", background=accent, foreground="#ffffff")
        self.style.map("Accent.TButton", background=[("active", accent_hover), ("disabled", "#f3bed2")])
        self.style.configure("Danger.TButton", background=danger_bg, foreground=failed, padding=(8, 3))
        self.style.map("Danger.TButton", background=[("active", danger_hover), ("disabled", "#edf0f5")], foreground=[("disabled", "#8b93a1")])
        self.style.configure("TEntry", fieldbackground=input_bg, foreground=text, bordercolor=border, lightcolor=border, darkcolor=border)
        self.style.configure("Queued.Horizontal.TProgressbar", troughcolor="#e3e6ed", background=queued_bar, bordercolor="#e3e6ed", lightcolor=queued_bar, darkcolor=queued_bar)
        self.style.configure("Downloading.Horizontal.TProgressbar", troughcolor="#e3e6ed", background=running_bar, bordercolor="#e3e6ed", lightcolor=running_bar, darkcolor=running_bar)
        self.style.configure("Done.Horizontal.TProgressbar", troughcolor="#e3e6ed", background=done_bar, bordercolor="#e3e6ed", lightcolor=done_bar, darkcolor=done_bar)
        self.style.configure("Stopped.Horizontal.TProgressbar", troughcolor="#e3e6ed", background=stopped_bar, bordercolor="#e3e6ed", lightcolor=stopped_bar, darkcolor=stopped_bar)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        top = ttk.Frame(self, padding=(14, 10, 14, 8), style="Panel.TFrame")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)

        url_shell = tk.Frame(top, bg=border, padx=1, pady=1)
        url_shell.grid(row=0, column=0, sticky="ew")
        url_shell.columnconfigure(0, weight=1)
        self.url_text = tk.Text(
            url_shell,
            height=1,
            wrap="word",
            undo=True,
            bg=input_bg,
            fg=text,
            insertbackground=accent,
            relief="flat",
            padx=8,
            pady=5,
        )
        self.url_text.grid(row=0, column=0, sticky="ew")
        self.url_text.focus_set()
        self.url_text.bind("<Return>", self.add_urls_from_enter)
        self.url_text.bind("<Shift-Return>", self.insert_newline)

        buttons = ttk.Frame(top)
        buttons.grid(row=0, column=1, sticky="ns", padx=(10, 0))
        self.add_button = ttk.Button(buttons, text="Add", command=self.add_urls, style="Accent.TButton")
        self.add_button.configure(default="active")
        self.add_button.grid(row=0, column=0, sticky="ew")
        ttk.Button(buttons, text="Paste", command=self.paste_urls).grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Button(buttons, text="Clear Text", command=self.clear_text).grid(row=2, column=0, sticky="ew", pady=(4, 0))
        self.bind("<Alt-a>", lambda _event: self.add_urls())

        options = ttk.Frame(self, padding=(14, 8, 14, 10), style="Panel.TFrame")
        options.grid(row=1, column=0, sticky="ew")
        options.columnconfigure(1, weight=1)

        ttk.Label(options, text="Download location").grid(row=0, column=0, sticky="w")
        output_shell = tk.Frame(options, bg=border, padx=1, pady=1)
        output_shell.grid(row=0, column=1, sticky="ew", padx=(8, 8))
        output_shell.columnconfigure(0, weight=1)
        tk.Entry(
            output_shell,
            textvariable=self.output_var,
            bg=input_bg,
            fg=text,
            insertbackground=accent,
            relief="flat",
            borderwidth=0,
        ).grid(row=0, column=0, sticky="ew")
        ttk.Button(options, text="Browse", command=self.choose_output).grid(row=0, column=2)

        ttk.Label(options, text="Cookies").grid(row=1, column=0, sticky="w", pady=(8, 0))
        cookies_shell = tk.Frame(options, bg=border, padx=1, pady=1)
        cookies_shell.grid(row=1, column=1, sticky="ew", padx=(8, 8), pady=(8, 0))
        cookies_shell.columnconfigure(0, weight=1)
        tk.Entry(
            cookies_shell,
            textvariable=self.cookies_var,
            bg=input_bg,
            fg=text,
            insertbackground=accent,
            relief="flat",
            borderwidth=0,
        ).grid(row=0, column=0, sticky="ew")
        ttk.Button(options, text="Browse", command=self.choose_cookies).grid(row=1, column=2, pady=(8, 0))

        queue_shell = ttk.Frame(self, padding=(14, 10, 14, 8), style="TFrame")
        queue_shell.grid(row=2, column=0, sticky="nsew")
        queue_shell.columnconfigure(0, weight=1)
        queue_shell.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(queue_shell, highlightthickness=0, bg=app_bg)
        scrollbar = ttk.Scrollbar(queue_shell, orient="vertical", command=self.canvas.yview)
        self.list_frame = ttk.Frame(self.canvas)
        self.list_frame.columnconfigure(0, weight=1)
        self.list_window = self.canvas.create_window((0, 0), window=self.list_frame, anchor="nw")

        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.list_frame.bind("<Configure>", self._sync_scroll_region)
        self.canvas.bind("<Configure>", self._sync_canvas_width)
        self.canvas.bind("<Enter>", self._bind_mousewheel)
        self.canvas.bind("<Leave>", self._unbind_mousewheel)

        bottom = ttk.Frame(self, padding=(14, 0, 14, 14), style="Panel.TFrame")
        bottom.grid(row=3, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1)

        ttk.Label(bottom, textvariable=self.summary_var).grid(row=0, column=0, sticky="w")
        self.remove_button = ttk.Button(bottom, text="Remove Completed", command=self.remove_completed)
        self.remove_button.grid(row=0, column=1, padx=(8, 0))
        self.clear_button = ttk.Button(bottom, text="Clear Queue", command=self.clear_queue)
        self.clear_button.grid(row=0, column=2, padx=(8, 0))

    def paste_urls(self) -> None:
        """Paste clipboard text into the URL box if the clipboard contains text."""
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return
        self.url_text.insert("insert", text)

    def add_urls_from_enter(self, _event: tk.Event) -> str:
        """Use Enter as the quick Add shortcut in the URL box."""
        self.add_urls()
        return "break"

    def insert_newline(self, _event: tk.Event) -> str:
        """Allow Shift+Enter to add multiple URLs manually."""
        self.url_text.insert("insert", "\n")
        return "break"

    def clear_text(self) -> None:
        """Clear the URL input box."""
        self.url_text.delete("1.0", "end")

    def restore_startup_queue(self, initial_urls: list[str]) -> None:
        """Restore saved unfinished URLs, then append any URLs from app startup."""
        saved_urls = self.config.get(SAVED_QUEUE_KEY, [])
        if not isinstance(saved_urls, list):
            saved_urls = []

        restore_urls: list[str] = []
        if saved_urls and messagebox.askyesno("Restore Queue", f"Restore {len(saved_urls)} saved download(s) from last time?"):
            restore_urls.extend(str(url) for url in saved_urls if str(url).strip())

        if saved_urls:
            self.config.pop(SAVED_QUEUE_KEY, None)
            save_config(self.config)

        restore_urls.extend(initial_urls)
        if restore_urls:
            self.queue_urls(restore_urls)

    def add_urls(self) -> None:
        """Parse whitespace-separated URLs from the input box and queue them."""
        raw = self.url_text.get("1.0", "end")
        urls = [part.strip() for part in raw.split() if part.strip()]
        if self.queue_urls(urls):
            self.clear_text()

    def queue_urls(self, urls: list[str]) -> bool:
        """Add new URLs to the visible list and worker queue, skipping duplicates."""
        if not urls:
            return False

        existing = {item.url for item in self.items if not item.removed}
        added = 0
        for url in urls:
            if url in existing:
                continue
            index = self._add_item(url)
            self.download_queue.put((index, url))
            existing.add(url)
            added += 1

        if added:
            self._set_summary()
            self.ensure_worker_running()
            return True

        return False

    def _add_item(self, url: str) -> int:
        """Create one queue row and return its stable item index."""
        index = len(self.items)
        item = DownloadItem(
            url=url,
            status_var=tk.StringVar(value="Queued"),
            detail_var=tk.StringVar(value=url),
            progress_var=tk.DoubleVar(value=0),
        )
        self.items.append(item)

        row = ttk.Frame(self.list_frame, padding=(8, 4, 8, 4), style="Queue.TFrame")
        item.row = row
        row.columnconfigure(1, weight=1)

        progress = ttk.Progressbar(row, variable=item.progress_var, maximum=100, style="Queued.Horizontal.TProgressbar", length=118)
        progress.grid(row=0, column=0, sticky="w", padx=(0, 10))
        item.progress_bar = progress
        detail_label = ttk.Label(row, textvariable=item.detail_var, wraplength=560, style="QueuedFile.TLabel")
        detail_label.grid(row=0, column=1, sticky="ew")
        detail_label.bind("<Double-Button-1>", lambda _event, current=item: self.open_download(current))
        item.detail_label = detail_label
        status_label = ttk.Label(row, textvariable=item.status_var, width=12, anchor="e", style="Muted.TLabel")
        status_label.grid(row=0, column=2, sticky="e", padx=(10, 0))
        self._bind_item_context_menu(item, row, progress, detail_label, status_label)
        self._set_item_visual_state(item, "queued")
        self._refresh_item_order()
        return index

    def choose_output(self) -> None:
        """Let the user choose the destination folder and save the setting."""
        folder = filedialog.askdirectory(initialdir=self.output_var.get() or str(DEFAULT_OUTPUT_DIR))
        if folder:
            self.output_var.set(folder)
            self.save_settings()

    def choose_cookies(self) -> None:
        """Let the user select an optional cookies.txt file for yt-dlp."""
        file_path = filedialog.askopenfilename(
            title="Choose cookies.txt",
            filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
        )
        if file_path:
            self.cookies_var.set(file_path)
            self.save_settings()

    def clear_queue(self) -> None:
        """Remove every visible item when no download is currently running."""
        if self.is_downloading:
            return
        self.items.clear()
        self._clear_pending_downloads()
        for child in self.list_frame.winfo_children():
            child.destroy()
        self._set_summary()

    def remove_completed(self) -> None:
        """Remove finished rows while preserving any still-active queue entries."""
        if self.is_downloading:
            return

        remaining = [
            item
            for item in self.items
            if not item.removed and item.status_var.get() not in {"Done", "Failed", "Canceled"}
        ]
        self.items.clear()
        for child in self.list_frame.winfo_children():
            child.destroy()
        for item in remaining:
            index = self._add_item(item.url)
            if item.status_var.get() == "Queued":
                self.download_queue.put((index, item.url))
        self._set_summary()

    def cancel_item(self, item: DownloadItem) -> None:
        """Mark a queued or running item as canceled."""
        if item.status_var.get() in {"Done", "Failed", "Canceled"}:
            return

        item.canceled = True
        item.status_var.set("Canceling" if item.status_var.get() == "Downloading" else "Canceled")
        item.detail_var.set(Path(item.file_path).name if item.file_path else item.url)
        item.progress_var.set(0)
        self._set_item_progress_style(item, "Stopped.Horizontal.TProgressbar")
        self._set_item_visual_state(item, "canceled")
        self._set_summary()

    def remove_item(self, item: DownloadItem) -> None:
        """Hide a terminal row without changing indexes used by worker events."""
        if item.status_var.get() not in {"Done", "Failed", "Canceled"}:
            return
        item.removed = True
        if item.row:
            item.row.destroy()
            item.row = None
        self._refresh_item_order()
        self._set_summary()

    def _bind_item_context_menu(self, item: DownloadItem, *widgets: tk.Widget) -> None:
        """Attach the same right-click menu to every visible part of a row."""
        for widget in widgets:
            widget.bind("<Button-3>", lambda event, current=item: self._show_item_menu(event, current))

    def _show_item_menu(self, event: tk.Event, item: DownloadItem) -> str:
        """Show row actions that make sense for the item's current state."""
        menu = tk.Menu(self, tearoff=False)
        status = item.status_var.get()
        has_file = bool(item.file_path and item.file_path.exists())

        if has_file:
            menu.add_command(label="Open File", command=lambda current=item: self.open_download(current))
        else:
            menu.add_command(label="Open File", state="disabled")

        menu.add_command(label="Go to Original", command=lambda current=item: self.open_original(current))

        if status not in {"Done", "Failed", "Canceled"}:
            menu.add_separator()
            menu.add_command(label="Cancel", command=lambda current=item: self.cancel_item(current))
        else:
            menu.add_separator()
            menu.add_command(label="Remove from List", command=lambda current=item: self.remove_item(current))

        if status == "Done":
            if has_file:
                menu.add_command(label="Delete File", command=lambda current=item: self.delete_downloaded_file(current))
            else:
                menu.add_command(label="Delete File", state="disabled")

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def ensure_worker_running(self) -> None:
        """Start one background downloader thread if queued work is waiting."""
        if self.is_downloading:
            return

        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            messagebox.showerror(
                "Missing dependency",
                "Install dependencies first:\n\npython -m pip install -r requirements.txt",
            )
            return

        if self.download_queue.empty():
            return

        output_dir = Path(self.output_var.get() or str(DEFAULT_OUTPUT_DIR))
        cookies = Path(self.cookies_var.get()) if self.cookies_var.get().strip() else None
        self.save_settings()

        self.is_downloading = True
        # Every new worker gets a generation id so old/stale events can be ignored.
        self.worker_generation += 1
        worker_id = self.worker_generation
        self.clear_button.configure(state="disabled")
        self.remove_button.configure(state="disabled")
        self._set_summary("Starting downloads...")
        write_log(f"Starting queue; output={output_dir}; cookies={cookies or ''}")

        self.worker = threading.Thread(
            target=self._download_worker,
            args=(output_dir, cookies, worker_id),
            daemon=True,
        )
        self.worker.start()

    def _download_worker(
        self,
        output_dir: Path,
        cookies: Path | None,
        worker_id: int,
    ) -> None:
        """Run yt-dlp in a background thread and report progress through events."""
        import yt_dlp

        try:
            output_dir.mkdir(parents=True, exist_ok=True)

            while True:
                try:
                    index, url = self.download_queue.get_nowait()
                except queue.Empty:
                    break

                item = self.items[index] if 0 <= index < len(self.items) else None
                if item and item.canceled:
                    self.events.put({"type": "canceled", "index": index, "worker_id": worker_id})
                    self.download_queue.task_done()
                    continue

                write_log(f"Download {index + 1} started: {url}")
                self.events.put({"type": "status", "index": index, "worker_id": worker_id, "status": "Downloading", "detail": url})
                progress = GuiProgress(self.events, index, worker_id, lambda item_index=index: self._is_item_canceled(item_index))

                # Keep yt-dlp options local to the worker so GUI changes are saved
                # before a queue starts and then stay consistent for that run.
                ydl_opts = {
                    "format": DEFAULT_FORMAT,
                    "outtmpl": str(output_dir / DEFAULT_TEMPLATE),
                    "noplaylist": True,
                    "continuedl": True,
                    "retries": 10,
                    "fragment_retries": 10,
                    "progress_hooks": [progress.hook],
                    "logger": YtdlpLogger(),
                    "quiet": True,
                    "no_warnings": False,
                }
                if cookies:
                    ydl_opts["cookiefile"] = str(cookies)

                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                        prepared_path = Path(ydl.prepare_filename(info)) if info else None
                    file_path = self._resolve_downloaded_path(info, progress.finished_path, prepared_path)
                except DownloadCanceled:
                    write_log(f"Download {index + 1} canceled")
                    self.events.put({"type": "canceled", "index": index, "worker_id": worker_id})
                except Exception as exc:
                    write_log(f"Download {index + 1} failed: {exc}\n{traceback.format_exc()}")
                    self.events.put(
                        {
                            "type": "failed",
                            "index": index,
                            "worker_id": worker_id,
                            "detail": str(exc),
                        }
                    )
                else:
                    write_log(f"Download {index + 1} finished: {file_path or ''}")
                    self.events.put(
                        {
                            "type": "done",
                            "index": index,
                            "worker_id": worker_id,
                            "file_path": str(file_path) if file_path else "",
                            "file_count": progress.finished_count,
                        }
                    )
                finally:
                    self.download_queue.task_done()
        except Exception:
            write_log(f"Worker crashed:\n{traceback.format_exc()}")
            self.events.put(
                {
                    "type": "fatal",
                    "worker_id": worker_id,
                    "detail": f"Worker crashed. See {LOG_FILE.name}.",
                }
            )
        finally:
            # The Tk thread decides whether the whole queue is really idle.
            self.events.put({"type": "all_done", "worker_id": worker_id})

    def _process_events(self) -> None:
        """Poll worker/bridge events on the Tk thread."""
        try:
            try:
                while True:
                    event = self.events.get_nowait()
                    self._handle_event(event)
            except queue.Empty:
                pass
        except Exception:
            write_log(f"Event loop handler crashed:\n{traceback.format_exc()}")
            messagebox.showerror("Error", f"The GUI hit an error. See {LOG_FILE.name}.")
        finally:
            self.after(100, self._process_events)

    def _handle_event(self, event: dict) -> None:
        """Apply one queued event to the visible row state."""
        event_type = event.get("type")
        index = event.get("index")
        worker_id = event.get("worker_id")
        worker_event_types = {"status", "progress", "file_finished", "done", "failed", "canceled", "fatal", "all_done"}
        # Ignore messages from an earlier worker if a new queue run has begun.
        if event_type in worker_event_types and worker_id != self.worker_generation:
            return
        item = self.items[index] if isinstance(index, int) and index < len(self.items) else None
        if item and item.removed:
            item = None

        if event_type == "status" and item:
            item.status_var.set(event["status"])
            item.detail_var.set(event["detail"])
            item.progress_var.set(0)
            self._set_item_progress_style(item, "Downloading.Horizontal.TProgressbar")
            self._set_item_visual_state(item, "running")
            self._set_summary(f"Downloading {index + 1} of {len(self.items)}")
        elif event_type == "progress" and item:
            if item.status_var.get() != "Downloading":
                return
            item.progress_var.set(event["percent"])
            if event.get("detail"):
                item.detail_var.set(event["detail"])
        elif event_type == "file_finished" and item:
            if item.status_var.get() != "Downloading":
                return
            # yt-dlp sends "finished" per file, not per URL. Keep the row yellow
            # until the worker emits the final "done" event for the whole link.
            item.progress_var.set(event["percent"])
            if event.get("detail"):
                item.detail_var.set(event["detail"])
        elif event_type == "done" and item:
            item.status_var.set("Done")
            item.progress_var.set(100)
            file_path = Path(event["file_path"]) if event.get("file_path") else None
            file_count = int(event.get("file_count") or 0)
            self._set_item_file(item, file_path)
            if file_count > 1:
                if file_path:
                    item.detail_var.set(f"Completed {file_count} files | Last: {file_path.name}")
                else:
                    item.detail_var.set(f"Completed {file_count} files")
            self._set_item_progress_style(item, "Done.Horizontal.TProgressbar")
            self._set_item_visual_state(item, "done")
            self._refresh_item_order()
            self._set_summary()
        elif event_type == "failed" and item:
            item.status_var.set("Failed")
            item.detail_var.set(event["detail"])
            self._set_item_progress_style(item, "Stopped.Horizontal.TProgressbar")
            self._set_item_visual_state(item, "failed")
            self._set_summary()
        elif event_type == "canceled" and item:
            item.canceled = True
            item.status_var.set("Canceled")
            item.progress_var.set(0)
            self._set_item_progress_style(item, "Stopped.Horizontal.TProgressbar")
            self._set_item_visual_state(item, "canceled")
            self._set_summary()
        elif event_type == "fatal":
            self.summary_var.set(event["detail"])
            messagebox.showerror("Download Error", event["detail"])
        elif event_type == "all_done":
            if self.download_queue.empty() and not self.has_active_downloads():
                self.is_downloading = False
                self.clear_button.configure(state="normal")
                self.remove_button.configure(state="normal")
                self._set_summary("Finished queue")
            else:
                self.is_downloading = False
                self.ensure_worker_running()
        elif event_type == "enqueue_urls":
            self.queue_urls(event.get("urls") or [])
            self.lift()
            self.focus_force()

    def _log_tk_exception(self, exc_type, exc_value, exc_traceback) -> None:
        """Log unexpected Tk callback errors before showing the user a dialog."""
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        write_log(f"Tk callback crashed:\n{details}")
        messagebox.showerror("Error", f"The GUI hit an error. See {LOG_FILE.name}.")

    def _set_summary(self, text: str | None = None) -> None:
        """Update the bottom status text, either explicitly or from row counts."""
        if text is not None:
            self.summary_var.set(text)
            return
        total = len(self.items)
        visible_items = [item for item in self.items if not item.removed]
        total = len(visible_items)
        done = sum(1 for item in visible_items if item.status_var.get() == "Done")
        failed = sum(1 for item in visible_items if item.status_var.get() == "Failed")
        canceled = sum(1 for item in visible_items if item.status_var.get() == "Canceled")
        active = total - done - failed - canceled
        self.summary_var.set(f"{total} total | {active} active | {done} done | {failed} failed | {canceled} canceled")

    def _sync_scroll_region(self, _event: tk.Event) -> None:
        """Schedule a canvas scroll-region refresh after row layout changes."""
        self._schedule_scroll_region_sync()

    def _sync_canvas_width(self, event: tk.Event) -> None:
        """Keep queue rows as wide as the canvas and adjust filename wrapping."""
        self.canvas.itemconfigure(self.list_window, width=event.width)
        wraplength = max(260, event.width - 280)
        for item in self.items:
            if item.detail_label:
                item.detail_label.configure(wraplength=wraplength)
        self._schedule_scroll_region_sync()

    def _refresh_item_order(self) -> None:
        """Grid newest visible rows at the top without deleting hidden items."""
        for visual_row, item in enumerate(item for item in reversed(self.items) if not item.removed):
            if item.row:
                item.row.grid(row=visual_row, column=0, sticky="ew")
        self._schedule_scroll_region_sync()

    def _schedule_scroll_region_sync(self) -> None:
        """Coalesce frequent resize/layout changes into one scroll update."""
        if self._scroll_region_after_id is not None:
            self.after_cancel(self._scroll_region_after_id)
        self._scroll_region_after_id = self.after_idle(self._update_scroll_region)

    def _update_scroll_region(self) -> None:
        """Recalculate the scrollable area from the current row layout."""
        self._scroll_region_after_id = None
        self.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _bind_mousewheel(self, _event: tk.Event) -> None:
        """Route mouse-wheel movement to the queue while the pointer is over it."""
        self.bind_all("<MouseWheel>", self._on_mousewheel)
        self.bind_all("<Button-4>", self._on_mousewheel)
        self.bind_all("<Button-5>", self._on_mousewheel)

    def _unbind_mousewheel(self, _event: tk.Event) -> None:
        """Stop capturing the mouse wheel when the pointer leaves the queue."""
        self.unbind_all("<MouseWheel>")
        self.unbind_all("<Button-4>")
        self.unbind_all("<Button-5>")

    def _on_mousewheel(self, event: tk.Event) -> str:
        """Scroll the queue canvas using Windows and X11 mouse-wheel events."""
        if getattr(event, "num", None) == 4:
            delta = -3
        elif getattr(event, "num", None) == 5:
            delta = 3
        else:
            delta = -int(event.delta / 120) if event.delta else 0
        if delta:
            self.canvas.yview_scroll(delta, "units")
        return "break"

    def _clear_pending_downloads(self) -> None:
        """Discard work that is still waiting in the background queue."""
        while True:
            try:
                self.download_queue.get_nowait()
            except queue.Empty:
                break
            else:
                self.download_queue.task_done()

    def _is_item_canceled(self, index: int) -> bool:
        """Return whether a worker item should stop at the next progress hook."""
        return 0 <= index < len(self.items) and self.items[index].canceled

    def unfinished_items(self) -> list[DownloadItem]:
        """Return rows that should be offered for save-on-close."""
        finished = {"Done", "Failed", "Canceled"}
        return [item for item in self.items if not item.removed and item.status_var.get() not in finished and not item.canceled]

    def has_active_downloads(self) -> bool:
        """Return True while any visible row can still change state."""
        return any(
            not item.removed and item.status_var.get() in {"Downloading", "Canceling"}
            for item in self.items
        )

    def on_close(self) -> None:
        """Ask about saving unfinished URLs, then close the GUI."""
        if self._closing:
            return

        unfinished = self.unfinished_items()
        if unfinished:
            answer = messagebox.askyesnocancel(
                "Save Queue",
                f"There are {len(unfinished)} unfinished download(s).\n\nSave them for the next run?",
            )
            if answer is None:
                return
            if answer:
                self.config[SAVED_QUEUE_KEY] = [item.url for item in unfinished]
            else:
                self.config.pop(SAVED_QUEUE_KEY, None)
            save_config(self.config)

        for item in unfinished:
            item.canceled = True

        self._closing = True
        self.destroy()

    def _start_bridge_server(self) -> None:
        """Start the localhost listener used by the browser/native host path."""
        thread = threading.Thread(target=self._bridge_server, daemon=True)
        thread.start()

    def _bridge_server(self) -> None:
        """Accept URL enqueue requests from native host or second app launches."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind((BRIDGE_HOST, BRIDGE_PORT))
                server.listen()
                write_log(f"Bridge listening on {BRIDGE_HOST}:{BRIDGE_PORT}")

                while True:
                    conn, _addr = server.accept()
                    with conn:
                        data = conn.recv(65536)
                    if not data:
                        continue
                    try:
                        message = json.loads(data.decode("utf-8").strip())
                    except json.JSONDecodeError as exc:
                        write_log(f"Bridge ignored invalid message: {exc}")
                        continue
                    if message.get("type") == "enqueue_urls":
                        urls = [str(url).strip() for url in message.get("urls") or [] if str(url).strip()]
                        if urls:
                            self.events.put({"type": "enqueue_urls", "urls": urls})
        except OSError as exc:
            write_log(f"Bridge server unavailable: {exc}")

    def _set_item_file(self, item: DownloadItem, file_path: Path | None) -> None:
        """Store a finished file path and make the row double-clickable."""
        item.file_path = file_path
        if file_path:
            item.detail_var.set(file_path.name)
            if item.detail_label:
                item.detail_label.configure(cursor="hand2")
        elif item.detail_label:
            item.detail_label.configure(cursor="")

    def _set_item_progress_style(self, item: DownloadItem, style_name: str) -> None:
        """Apply one of the configured progress-bar styles to a row."""
        if item.progress_bar:
            item.progress_bar.configure(style=style_name)

    def _set_item_visual_state(self, item: DownloadItem, state: str) -> None:
        """Apply filename coloring for queued/running/done/failed/canceled rows."""
        label_styles = {
            "queued": "QueuedFile.TLabel",
            "running": "RunningFile.TLabel",
            "done": "DoneFile.TLabel",
            "failed": "FailedFile.TLabel",
            "canceled": "CanceledFile.TLabel",
        }
        if item.detail_label:
            item.detail_label.configure(style=label_styles.get(state, "QueuedFile.TLabel"))

    def open_download(self, item: DownloadItem) -> None:
        """Open the downloaded file with the Windows default application."""
        if not item.file_path:
            return

        try:
            os.startfile(item.file_path)
        except OSError as exc:
            write_log(f"Unable to open downloaded file: {exc}")
            messagebox.showerror("Open File", f"Unable to open:\n{item.file_path}\n\n{exc}")

    def open_original(self, item: DownloadItem) -> None:
        """Open the original source URL in the user's default browser."""
        try:
            webbrowser.open(item.url)
        except Exception as exc:
            write_log(f"Unable to open original URL: {exc}")
            messagebox.showerror("Open Original", f"Unable to open:\n{item.url}\n\n{exc}")

    def delete_downloaded_file(self, item: DownloadItem) -> None:
        """Delete a completed file from disk, then remove its row from the list."""
        file_path = item.file_path
        if not file_path:
            return

        if not messagebox.askyesno("Delete File", f"Delete this file from disk?\n\n{file_path}"):
            return

        try:
            if file_path.exists():
                file_path.unlink()
        except OSError as exc:
            write_log(f"Unable to delete downloaded file: {exc}")
            messagebox.showerror("Delete File", f"Unable to delete:\n{file_path}\n\n{exc}")
            return

        self.remove_item(item)

    @staticmethod
    def _resolve_downloaded_path(
        info: dict | None,
        finished_path: Path | None,
        prepared_path: Path | None,
    ) -> Path | None:
        """Find the actual media file path from yt-dlp's sometimes-varied metadata."""
        candidates: list[Path] = []

        def add_candidate(value: object) -> None:
            """Collect path-like strings without trusting every metadata field."""
            if isinstance(value, str) and value:
                candidates.append(Path(value))

        if info:
            add_candidate(info.get("filepath"))
            add_candidate(info.get("filename"))

            for download in info.get("requested_downloads") or []:
                if isinstance(download, dict):
                    add_candidate(download.get("filepath"))
                    add_candidate(download.get("filename"))

            files_to_move = info.get("__files_to_move") or {}
            if isinstance(files_to_move, dict):
                for value in files_to_move.values():
                    add_candidate(value)

        if finished_path:
            candidates.append(finished_path)
        if prepared_path:
            candidates.append(prepared_path)

        for candidate in candidates:
            if candidate.exists() and candidate.is_file():
                return candidate.resolve()

        for candidate in candidates:
            if not candidate.parent.exists():
                continue
            matches = sorted(
                path
                for path in candidate.parent.glob(f"{candidate.stem}.*")
                if path.is_file() and not path.name.endswith((".part", ".ytdl"))
            )
            if matches:
                return matches[0].resolve()

        return candidates[0].resolve() if candidates else None

    def save_settings(self) -> None:
        """Persist destination folder and cookies file selection."""
        self.config["output_dir"] = self.output_var.get().strip() or str(DEFAULT_OUTPUT_DIR)
        self.config["cookies_file"] = self.cookies_var.get().strip()
        save_config(self.config)


def main() -> None:
    """App entry point for both source runs and the frozen executable."""
    initial_urls = parse_startup_urls(sys.argv[1:])
    if send_urls_to_running_instance(initial_urls):
        return

    app = DownloaderGui(initial_urls)
    app.mainloop()


if __name__ == "__main__":
    main()
