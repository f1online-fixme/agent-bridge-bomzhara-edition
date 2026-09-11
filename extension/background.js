const BRIDGE = "http://127.0.0.1:8765";

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "getToken") {
    chrome.storage.local.get("bridge_token").then(({ bridge_token }) => {
      sendResponse({ token: bridge_token || "" });
    });
    return true;
  }
  if (msg.type === "extCommand" || msg.type === "extFile") {
    (async () => {
      try {
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        if (!bridge_token) {
          sendResponse({ ok: false, reply_text: "[bridge] токен не задан — открой popup и Apply" });
          return;
        }
        const endpoint = msg.type === "extFile" ? "/ext/file"
                       : (msg.exec ? "/ext/exec" : "/ext/command");
        const r = await fetch(BRIDGE + endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Bridge-Token": bridge_token },
          body: JSON.stringify(msg.payload),
        });
        const data = await r.json().catch(() => ({}));
        sendResponse({ ok: r.ok, status: r.status, ...data });
      } catch (e) {
        sendResponse({ ok: false, reply_text: "[bridge] сервер недоступен: " + e.message });
      }
    })();
    return true;
  }

  if (msg.type === "heartbeat") {
    (async () => {
      try {
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        await fetch(BRIDGE + "/ext/heartbeat", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Bridge-Token": bridge_token },
          body: JSON.stringify(msg.payload),
        });
      } catch {}
    })();
    return;
  }

  if (msg.type === "bridgeEvent") {
    chrome.tabs.query({ url: "https://chat.z.ai/*" }, (tabs) => {
      for (const t of tabs) chrome.tabs.sendMessage(t.id, msg).catch(() => {});
    });
    return;
  }
});