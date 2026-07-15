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
from urllib.parse import parse_qs, urlparse
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ph_downloader import DEFAULT_FORMAT, DEFAULT_OUTPUT_DIR, DEFAULT_TEMPLATE


APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
LOG_FILE = APP_DIR / "ph_downloader_debug.log"
CONFIG_FILE = APP_DIR / "config.json"
BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 49273


def write_log(message: str) -> None:
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOG_FILE.open("a", encoding="utf-8") as log_file:
        log_file.write(f"[{timestamp}] {message}\n")


def load_config() -> dict[str, str]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        write_log(f"Unable to load config: {exc}")
        return {}
    return data if isinstance(data, dict) else {}


def save_config(config: dict[str, str]) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")
    except OSError as exc:
        write_log(f"Unable to save config: {exc}")


def parse_startup_urls(args: list[str]) -> list[str]:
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
    def debug(self, message: str) -> None:
        if message.startswith("[debug] "):
            write_log(message)

    def warning(self, message: str) -> None:
        write_log(f"yt-dlp warning: {message}")

    def error(self, message: str) -> None:
        write_log(f"yt-dlp error: {message}")


@dataclass
class DownloadItem:
    url: str
    status_var: tk.StringVar
    detail_var: tk.StringVar
    progress_var: tk.DoubleVar
    row: ttk.Frame | None = None
    detail_label: ttk.Label | None = None
    file_path: Path | None = None


class GuiProgress:
    def __init__(self, events: queue.Queue, item_index: int):
        self.events = events
        self.item_index = item_index
        self.last_emit_time = 0.0
        self.last_percent = -1.0
        self.finished_path: Path | None = None

    def hook(self, data: dict) -> None:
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
                    "percent": percent,
                    "detail": " | ".join(details),
                }
            )

        elif status == "finished":
            filename = data.get("filename")
            self.finished_path = Path(filename) if filename else None
            self.events.put(
                {
                    "type": "progress",
                    "index": self.item_index,
                    "percent": 100,
                    "detail": "Download complete",
                }
            )


class DownloaderGui(tk.Tk):
    def __init__(self, initial_urls: list[str] | None = None) -> None:
        super().__init__()
        self.title("PH Downloader")
        self.minsize(860, 560)
        self.report_callback_exception = self._log_tk_exception

        self.events: queue.Queue = queue.Queue()
        self.download_queue: queue.Queue[tuple[int, str]] = queue.Queue()
        self.items: list[DownloadItem] = []
        self.worker: threading.Thread | None = None
        self.is_downloading = False
        self.config = load_config()

        self.output_var = tk.StringVar(value=self.config.get("output_dir", str(DEFAULT_OUTPUT_DIR)))
        self.cookies_var = tk.StringVar(value=self.config.get("cookies_file", ""))
        self.summary_var = tk.StringVar(value="Ready")

        self._build_ui()
        self._start_bridge_server()
        self.after(100, self._process_events)
        if initial_urls:
            self.after(200, lambda: self.queue_urls(initial_urls))
        write_log("GUI started")

    def _build_ui(self) -> None:
        self.style = ttk.Style(self)
        self.style.configure("Link.TLabel", foreground="#0b5cad")

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        top = ttk.Frame(self, padding=(14, 14, 14, 8))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)

        self.url_text = tk.Text(top, height=4, wrap="word", undo=True)
        self.url_text.grid(row=0, column=0, sticky="ew")
        self.url_text.focus_set()
        self.url_text.bind("<Return>", self.add_urls_from_enter)
        self.url_text.bind("<Shift-Return>", self.insert_newline)

        buttons = ttk.Frame(top)
        buttons.grid(row=0, column=1, sticky="ns", padx=(10, 0))
        self.add_button = ttk.Button(buttons, text="Add", command=self.add_urls)
        self.add_button.configure(default="active")
        self.add_button.grid(row=0, column=0, sticky="ew")
        ttk.Button(buttons, text="Paste", command=self.paste_urls).grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(buttons, text="Clear Text", command=self.clear_text).grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.bind("<Alt-a>", lambda _event: self.add_urls())

        options = ttk.Frame(self, padding=(14, 0, 14, 8))
        options.grid(row=1, column=0, sticky="ew")
        options.columnconfigure(1, weight=1)

        ttk.Label(options, text="Download location").grid(row=0, column=0, sticky="w")
        ttk.Entry(options, textvariable=self.output_var).grid(row=0, column=1, sticky="ew", padx=(8, 8))
        ttk.Button(options, text="Browse", command=self.choose_output).grid(row=0, column=2)

        ttk.Label(options, text="Cookies").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(options, textvariable=self.cookies_var).grid(row=1, column=1, sticky="ew", padx=(8, 8), pady=(8, 0))
        ttk.Button(options, text="Browse", command=self.choose_cookies).grid(row=1, column=2, pady=(8, 0))

        queue_shell = ttk.Frame(self, padding=(14, 0, 14, 8))
        queue_shell.grid(row=2, column=0, sticky="nsew")
        queue_shell.columnconfigure(0, weight=1)
        queue_shell.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(queue_shell, highlightthickness=0)
        scrollbar = ttk.Scrollbar(queue_shell, orient="vertical", command=self.canvas.yview)
        self.list_frame = ttk.Frame(self.canvas)
        self.list_window = self.canvas.create_window((0, 0), window=self.list_frame, anchor="nw")

        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.list_frame.bind("<Configure>", self._sync_scroll_region)
        self.canvas.bind("<Configure>", self._sync_canvas_width)
        self.canvas.bind("<Enter>", self._bind_mousewheel)
        self.canvas.bind("<Leave>", self._unbind_mousewheel)

        bottom = ttk.Frame(self, padding=(14, 0, 14, 14))
        bottom.grid(row=3, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1)

        ttk.Label(bottom, textvariable=self.summary_var).grid(row=0, column=0, sticky="w")
        self.remove_button = ttk.Button(bottom, text="Remove Completed", command=self.remove_completed)
        self.remove_button.grid(row=0, column=1, padx=(8, 0))
        self.clear_button = ttk.Button(bottom, text="Clear Queue", command=self.clear_queue)
        self.clear_button.grid(row=0, column=2, padx=(8, 0))

    def paste_urls(self) -> None:
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return
        self.url_text.insert("insert", text)

    def add_urls_from_enter(self, _event: tk.Event) -> str:
        self.add_urls()
        return "break"

    def insert_newline(self, _event: tk.Event) -> str:
        self.url_text.insert("insert", "\n")
        return "break"

    def clear_text(self) -> None:
        self.url_text.delete("1.0", "end")

    def add_urls(self) -> None:
        raw = self.url_text.get("1.0", "end")
        urls = [part.strip() for part in raw.split() if part.strip()]
        if self.queue_urls(urls):
            self.clear_text()

    def queue_urls(self, urls: list[str]) -> bool:
        if not urls:
            return False

        existing = {item.url for item in self.items}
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
        index = len(self.items)
        item = DownloadItem(
            url=url,
            status_var=tk.StringVar(value="Queued"),
            detail_var=tk.StringVar(value=url),
            progress_var=tk.DoubleVar(value=0),
        )
        self.items.append(item)

        row = ttk.Frame(self.list_frame, padding=(0, 8, 8, 8))
        item.row = row
        row.columnconfigure(1, weight=1)

        ttk.Label(row, textvariable=item.status_var, width=14).grid(row=0, column=0, sticky="nw")
        detail_label = ttk.Label(row, textvariable=item.detail_var, wraplength=560)
        detail_label.grid(row=0, column=1, sticky="ew")
        detail_label.bind("<Double-Button-1>", lambda _event, current=item: self.open_download(current))
        item.detail_label = detail_label
        ttk.Progressbar(row, variable=item.progress_var, maximum=100).grid(row=1, column=1, sticky="ew", pady=(6, 0))
        self._refresh_item_order()
        return index

    def choose_output(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.output_var.get() or str(DEFAULT_OUTPUT_DIR))
        if folder:
            self.output_var.set(folder)
            self.save_settings()

    def choose_cookies(self) -> None:
        file_path = filedialog.askopenfilename(
            title="Choose cookies.txt",
            filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
        )
        if file_path:
            self.cookies_var.set(file_path)
            self.save_settings()

    def clear_queue(self) -> None:
        if self.is_downloading:
            return
        self.items.clear()
        self._clear_pending_downloads()
        for child in self.list_frame.winfo_children():
            child.destroy()
        self._set_summary()

    def remove_completed(self) -> None:
        if self.is_downloading:
            return

        remaining = [
            item
            for item in self.items
            if item.status_var.get() not in {"Done", "Failed"}
        ]
        self.items.clear()
        for child in self.list_frame.winfo_children():
            child.destroy()
        for item in remaining:
            index = self._add_item(item.url)
            if item.status_var.get() == "Queued":
                self.download_queue.put((index, item.url))
        self._set_summary()

    def ensure_worker_running(self) -> None:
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
        self.clear_button.configure(state="disabled")
        self.remove_button.configure(state="disabled")
        self._set_summary("Starting downloads...")
        write_log(f"Starting queue; output={output_dir}; cookies={cookies or ''}")

        self.worker = threading.Thread(
            target=self._download_worker,
            args=(output_dir, cookies),
            daemon=True,
        )
        self.worker.start()

    def _download_worker(
        self,
        output_dir: Path,
        cookies: Path | None,
    ) -> None:
        import yt_dlp

        try:
            output_dir.mkdir(parents=True, exist_ok=True)

            while True:
                try:
                    index, url = self.download_queue.get_nowait()
                except queue.Empty:
                    break

                write_log(f"Download {index + 1} started: {url}")
                self.events.put({"type": "status", "index": index, "status": "Downloading", "detail": url})
                progress = GuiProgress(self.events, index)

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
                except Exception as exc:
                    write_log(f"Download {index + 1} failed: {exc}\n{traceback.format_exc()}")
                    self.events.put(
                        {
                            "type": "failed",
                            "index": index,
                            "detail": str(exc),
                        }
                    )
                else:
                    write_log(f"Download {index + 1} finished: {file_path or ''}")
                    self.events.put({"type": "done", "index": index, "file_path": str(file_path) if file_path else ""})
                finally:
                    self.download_queue.task_done()
        except Exception:
            write_log(f"Worker crashed:\n{traceback.format_exc()}")
            self.events.put(
                {
                    "type": "fatal",
                    "detail": f"Worker crashed. See {LOG_FILE.name}.",
                }
            )
        finally:
            self.events.put({"type": "all_done"})

    def _process_events(self) -> None:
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
        event_type = event.get("type")
        index = event.get("index")
        item = self.items[index] if isinstance(index, int) and index < len(self.items) else None

        if event_type == "status" and item:
            item.status_var.set(event["status"])
            item.detail_var.set(event["detail"])
            item.progress_var.set(0)
            self._set_summary(f"Downloading {index + 1} of {len(self.items)}")
        elif event_type == "progress" and item:
            item.progress_var.set(event["percent"])
            if event.get("detail"):
                item.detail_var.set(event["detail"])
        elif event_type == "done" and item:
            item.status_var.set("Done")
            item.progress_var.set(100)
            file_path = Path(event["file_path"]) if event.get("file_path") else None
            self._set_item_file(item, file_path)
            self._refresh_item_order()
            self._set_summary()
        elif event_type == "failed" and item:
            item.status_var.set("Failed")
            item.detail_var.set(event["detail"])
            self._set_summary()
        elif event_type == "fatal":
            self.summary_var.set(event["detail"])
            messagebox.showerror("Download Error", event["detail"])
        elif event_type == "all_done":
            self.is_downloading = False
            self.clear_button.configure(state="normal")
            self.remove_button.configure(state="normal")
            if self.download_queue.empty():
                self._set_summary("Finished queue")
            else:
                self.ensure_worker_running()
        elif event_type == "enqueue_urls":
            self.queue_urls(event.get("urls") or [])
            self.lift()
            self.focus_force()

    def _log_tk_exception(self, exc_type, exc_value, exc_traceback) -> None:
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        write_log(f"Tk callback crashed:\n{details}")
        messagebox.showerror("Error", f"The GUI hit an error. See {LOG_FILE.name}.")

    def _set_summary(self, text: str | None = None) -> None:
        if text is not None:
            self.summary_var.set(text)
            return
        total = len(self.items)
        done = sum(1 for item in self.items if item.status_var.get() == "Done")
        failed = sum(1 for item in self.items if item.status_var.get() == "Failed")
        queued = total - done - failed
        self.summary_var.set(f"{total} total | {queued} queued | {done} done | {failed} failed")

    def _sync_scroll_region(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _sync_canvas_width(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self.list_window, width=event.width)

    def _refresh_item_order(self) -> None:
        for visual_row, item in enumerate(reversed(self.items)):
            if item.row:
                item.row.grid(row=visual_row, column=0, sticky="ew")
        self.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _bind_mousewheel(self, _event: tk.Event) -> None:
        self.bind_all("<MouseWheel>", self._on_mousewheel)
        self.bind_all("<Button-4>", self._on_mousewheel)
        self.bind_all("<Button-5>", self._on_mousewheel)

    def _unbind_mousewheel(self, _event: tk.Event) -> None:
        self.unbind_all("<MouseWheel>")
        self.unbind_all("<Button-4>")
        self.unbind_all("<Button-5>")

    def _on_mousewheel(self, event: tk.Event) -> str:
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
        while True:
            try:
                self.download_queue.get_nowait()
            except queue.Empty:
                break
            else:
                self.download_queue.task_done()

    def _start_bridge_server(self) -> None:
        thread = threading.Thread(target=self._bridge_server, daemon=True)
        thread.start()

    def _bridge_server(self) -> None:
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
        item.file_path = file_path
        if file_path:
            item.detail_var.set(file_path.name)
            if item.detail_label:
                item.detail_label.configure(style="Link.TLabel", cursor="hand2")
        elif item.detail_label:
            item.detail_label.configure(style="TLabel", cursor="")

    def open_download(self, item: DownloadItem) -> None:
        if not item.file_path:
            return

        try:
            os.startfile(item.file_path)
        except OSError as exc:
            write_log(f"Unable to open downloaded file: {exc}")
            messagebox.showerror("Open File", f"Unable to open:\n{item.file_path}\n\n{exc}")

    @staticmethod
    def _resolve_downloaded_path(
        info: dict | None,
        finished_path: Path | None,
        prepared_path: Path | None,
    ) -> Path | None:
        candidates: list[Path] = []

        def add_candidate(value: object) -> None:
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
        self.config["output_dir"] = self.output_var.get().strip() or str(DEFAULT_OUTPUT_DIR)
        self.config["cookies_file"] = self.cookies_var.get().strip()
        save_config(self.config)


def main() -> None:
    initial_urls = parse_startup_urls(sys.argv[1:])
    if send_urls_to_running_instance(initial_urls):
        return

    app = DownloaderGui(initial_urls)
    app.mainloop()


if __name__ == "__main__":
    main()
