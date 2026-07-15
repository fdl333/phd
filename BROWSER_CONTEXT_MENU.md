# Browser Context Menu

This adds `Download with PH Downloader` when you right-click a link in Chrome or Opera.

The extension uses native messaging, so the browser can hand URLs to PH Downloader without opening a `phdownloader://` confirmation page. The old protocol handler is still registered as a fallback.

## Install

1. Build PH Downloader so this file exists:

   ```powershell
   .\dist\PH Downloader\PH Downloader.exe
   ```

2. Register the Windows protocol handler:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_browser_context_menu.ps1
   ```

   This also registers `PHDownloaderHost.exe` as the native messaging host used by Chrome and Opera.

3. Load the extension folder in Chrome:

   ```text
   chrome://extensions
   ```

   Turn on `Developer mode`, click `Load unpacked`, and choose:

   ```text
   browser-extension
   ```

4. Do the same in Opera:

   ```text
   opera://extensions
   ```

   Turn on `Developer mode`, click `Load unpacked`, and choose the same `browser-extension` folder.

## Use

Right-click a video link and choose `Download with PH Downloader`.

If PH Downloader is already open, the URL is added to that queue. If it is closed, it starts and queues the URL.
