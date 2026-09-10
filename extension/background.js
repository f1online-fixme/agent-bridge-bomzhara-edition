chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type !== "extCommand") return;
  (async () => {
    try {
      const { bridge_token } = await chrome.storage.local.get("bridge_token");
      if (!bridge_token) {
        sendResponse({ ok: false, reply_text: "[bridge] токен не задан — открой popup расширения и введи его" });
        return;
      }
      const endpoint = msg.exec ? "/ext/exec" : "/ext/command";
      const r = await fetch("http://127.0.0.1:8765" + endpoint, {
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
  
  if (msg.type === "extFile") {
    (async () => {
      try {
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        const r = await fetch("http://127.0.0.1:8765/ext/file", {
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
});