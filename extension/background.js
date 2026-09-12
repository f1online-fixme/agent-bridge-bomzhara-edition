const BRIDGE = "http://127.0.0.1:8765";

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "getToken") {
    chrome.storage.local.get("bridge_token").then(({ bridge_token }) => sendResponse({ token: bridge_token || "" }));
    return true;
  }
  if (msg.type === "extCommand" || msg.type === "extFile") {
    (async () => {
      try {
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        if (!bridge_token) { sendResponse({ ok: false, reply_text: "[bridge] токен не задан — popup → Apply" }); return; }
        const endpoint = msg.type === "extFile" ? "/ext/file" : (msg.exec ? "/ext/exec" : "/ext/command");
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
  if (msg.type === "pollEvents") {
    (async () => {
      try {
        console.log("[bg] pollEvents запрос, since =", msg.since);
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        console.log("[bg] token:", bridge_token ? "есть" : "НЕТ");
        const r = await fetch("http://127.0.0.1:8765/ext/events_since/" + (msg.since ?? 0),
          { headers: { "X-Bridge-Token": bridge_token } });
        const data = await r.json().catch(() => null);
        console.log("[bg] ответ сервера:", JSON.stringify(data).slice(0, 200));
        sendResponse(data);
      } catch (e) {
        console.error("[bg] pollEvents error:", e.message);
        sendResponse({ error: e.message });
      }
    })();
    return true;
  }
});