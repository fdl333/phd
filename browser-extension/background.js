const MENU_ID = "download-with-ph-downloader";
const HOST_NAME = "com.phdownloader.host";

function createMenu() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: "Download with PH Downloader",
      contexts: ["link", "page", "video", "audio"]
    });
  });
}

chrome.runtime.onInstalled.addListener(createMenu);
chrome.runtime.onStartup.addListener(createMenu);
createMenu();

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== MENU_ID) {
    return;
  }

  const targetUrl = info.linkUrl || info.srcUrl || info.pageUrl || tab?.url;
  if (!targetUrl) {
    return;
  }

  chrome.runtime.sendNativeMessage(HOST_NAME, { url: targetUrl }, (response) => {
    if (chrome.runtime.lastError) {
      const launcherUrl = `phdownloader://download?url=${encodeURIComponent(targetUrl)}`;
      chrome.tabs.create({ url: launcherUrl, active: false });
      return;
    }

    if (!response?.ok) {
      console.warn("PH Downloader native host failed", response?.error);
    }
  });
});
