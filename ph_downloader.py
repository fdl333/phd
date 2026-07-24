"""Command-line downloader used as a simple non-GUI entry point.

The Tkinter app is the normal user interface, but this module keeps the shared
yt-dlp defaults and provides a small CLI for testing or batch use.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Iterable


DEFAULT_OUTPUT_DIR = Path("G:/nl")
DEFAULT_TEMPLATE = "%(title).200B [%(id)s].%(ext)s"
DEFAULT_FORMAT = "best[ext=mp4][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]/best"


def read_urls(urls: Iterable[str], file_path: Path | None) -> list[str]:
    """Build one clean download queue from command-line URLs and an optional file."""
    queue: list[str] = []

    for url in urls:
        cleaned = url.strip()
        if cleaned:
            queue.append(cleaned)

    if file_path:
        if not file_path.exists():
            raise FileNotFoundError(f"URL file not found: {file_path}")

        for line in file_path.read_text(encoding="utf-8").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("#"):
                queue.append(cleaned)

    return queue


class QueueProgress:
    """Translate yt-dlp progress-hook dictionaries into a tqdm progress bar."""

    def __init__(self, tqdm_module):
        """Keep tqdm injectable so the dependency is only imported when the CLI runs."""
        self._tqdm_module = tqdm_module
        self._bar = None
        self._last_downloaded = 0

    def close(self) -> None:
        """Close the current progress bar and reset byte accounting."""
        if self._bar is not None:
            self._bar.close()
            self._bar = None
        self._last_downloaded = 0

    def hook(self, data: dict) -> None:
        """Receive progress events from yt-dlp and update the terminal display."""
        status = data.get("status")

        if status == "downloading":
            downloaded = int(data.get("downloaded_bytes") or 0)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            total = int(total) if total else None

            if self._bar is None:
                filename = Path(data.get("filename") or "video").name
                self._bar = self._tqdm_module.tqdm(
                    total=total,
                    unit="B",
                    unit_scale=True,
                    unit_divisor=1024,
                    desc=filename[:40],
                    leave=True,
                )
            elif total and self._bar.total != total:
                self._bar.total = total
                self._bar.refresh()

            delta = max(0, downloaded - self._last_downloaded)
            self._bar.update(delta)
            self._last_downloaded = downloaded

            speed = data.get("speed")
            eta = data.get("eta")
            postfix = {}
            if speed:
                postfix["speed"] = f"{speed / 1024 / 1024:.2f} MiB/s"
            if eta is not None:
                postfix["eta"] = f"{eta}s"
            if postfix:
                self._bar.set_postfix(postfix)

        elif status == "finished":
            if self._bar is not None:
                if self._bar.total and self._last_downloaded < self._bar.total:
                    self._bar.update(self._bar.total - self._last_downloaded)
                self._bar.close()
                self._bar = None
            self._last_downloaded = 0

        elif status == "error":
            self.close()


def download_queue(urls: list[str], output_dir: Path, cookies: Path | None) -> int:
    """Download every URL in order and return a process-style exit code."""
    try:
        import yt_dlp
        import tqdm
    except ImportError as exc:
        missing = exc.name or "required dependency"
        print(
            f"Missing dependency: {missing}. Install dependencies with:\n"
            f"  python -m pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 2

    output_dir.mkdir(parents=True, exist_ok=True)
    progress = QueueProgress(tqdm)
    failures = 0

    ydl_opts = {
        "format": DEFAULT_FORMAT,
        "outtmpl": str(output_dir / DEFAULT_TEMPLATE),
        "noplaylist": True,
        "continuedl": True,
        "retries": 10,
        "fragment_retries": 10,
        "progress_hooks": [progress.hook],
        "quiet": True,
        "no_warnings": False,
    }

    if cookies:
        ydl_opts["cookiefile"] = str(cookies)

    for index, url in enumerate(urls, start=1):
        print(f"\n[{index}/{len(urls)}] Downloading: {url}", flush=True)
        progress.close()

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
        except Exception as exc:
            progress.close()
            failures += 1
            print(f"Failed: {url}\n  {exc}", file=sys.stderr)

    return 1 if failures else 0


def parse_args() -> argparse.Namespace:
    """Parse CLI flags without starting any downloads."""
    parser = argparse.ArgumentParser(
        description=(
            "Queue video downloads from supported URLs into a local folder. "
            "Only download videos you have permission to save."
        )
    )
    parser.add_argument("urls", nargs="*", help="Video URL(s) to download.")
    parser.add_argument(
        "-f",
        "--file",
        type=Path,
        help="Text file containing one URL per line. Blank lines and # comments are ignored.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Destination folder. Default: {DEFAULT_OUTPUT_DIR}",
    )
    parser.add_argument(
        "--cookies",
        type=Path,
        help="Optional Netscape cookies.txt file for videos that require browser cookies.",
    )
    return parser.parse_args()


def main() -> int:
    """CLI entry point: parse input, validate URLs, then run the queue."""
    args = parse_args()

    try:
        urls = read_urls(args.urls, args.file)
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 2

    if not urls:
        print("No URLs provided. Pass URLs directly or use --file urls.txt.", file=sys.stderr)
        return 2

    return download_queue(urls, args.output, args.cookies)


if __name__ == "__main__":
    raise SystemExit(main())
