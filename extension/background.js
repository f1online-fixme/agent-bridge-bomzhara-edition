const BRIDGE = "http://127.0.0.1:8765";

// авто-подхват токена при старте SW и при отсутствии в storage
async function ensureToken() {
  const { bridge_token } = await chrome.storage.local.get("bridge_token");
  if (bridge_token) return bridge_token;
  try {
    const r = await fetch(BRIDGE + "/api/boot");
    const d = await r.json().catch(() => ({}));
    if (d.token) {
      await chrome.storage.local.set({ bridge_token: d.token });
      console.log("[bg] токен авто-подхвачен с сервера");
      return d.token;
    }
  } catch {}
  return "";
}
ensureToken();

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "getToken") {
    chrome.storage.local.get("bridge_token").then(({ bridge_token }) => sendResponse({ token: bridge_token || "" }));
    return true;
  }
  if (msg.type === "extCommand" || msg.type === "extFile") {
    (async () => {
      try {
        let bridge_token = await chrome.storage.local.get("bridge_token").then(x => x.bridge_token);
        if (!bridge_token) bridge_token = await ensureToken();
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
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        const r = await fetch("http://127.0.0.1:8765/ext/events_since/" + (msg.since ?? 0),
          { headers: { "X-Bridge-Token": bridge_token } });
        const data = await r.json().catch(() => null);
        // длина шины — для детекта «курсор уехал в будущее» (после рестарта сервера)
        const len = await fetch("http://127.0.0.1:8765/api/health",
          { headers: { "X-Bridge-Token": bridge_token } }).then(x => x.json()).then(x => x.events_len).catch(() => null);
        sendResponse({ ...(data || {}), events_len: len });
      } catch (e) {
        sendResponse({ error: e.message });
      }
    })();
    return true;
  }
});