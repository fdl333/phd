# PH Downloader

A small Python queue downloader that uses `yt-dlp` to download videos into `G:\nl` by default.

Only download videos you own, have permission to save, or are otherwise legally allowed to download.

## Setup

```powershell
python -m pip install -r requirements.txt
```

## GUI

Start the desktop app:

```powershell
python .\ph_gui.py
```

Paste one or more URLs into the text box, then press `Enter` or click `Add`.
Downloads start immediately, run sequentially, and each queued video shows its own status and progress bar.

## Browser Context Menu

The `browser-extension` folder adds a Chrome/Opera context-menu item:

```text
Download with PH Downloader
```

Build the app, register the native host, then load the unpacked extension:

```powershell
python -m PyInstaller "PH Downloader.spec"
powershell -ExecutionPolicy Bypass -File .\install_browser_context_menu.ps1
```

See `BROWSER_CONTEXT_MENU.md` for the browser setup steps.

## Download one video

```powershell
python .\ph_downloader.py "https://www.example.com/video-url"
```

## Queue multiple videos

Pass multiple URLs:

```powershell
python .\ph_downloader.py "https://www.example.com/video-1" "https://www.example.com/video-2"
```

Or create `urls.txt` with one URL per line:

```text
https://www.example.com/video-1
https://www.example.com/video-2
```

Then run:

```powershell
python .\ph_downloader.py --file .\urls.txt
```

## Options

Use a different output folder:

```powershell
python .\ph_downloader.py --output "G:\nl" --file .\urls.txt
```

Use browser cookies exported to a Netscape-format `cookies.txt` file:

```powershell
python .\ph_downloader.py --cookies .\cookies.txt "https://www.example.com/video-url"
```
