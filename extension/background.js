// v16: обработчик grabLast — по запросу от popup находит активную вкладку
// чата и пересылает в неё команду grabLast; ответ (ok/body/reason)
// возвращается в popup. Требует host_permissions для домена чата —
// они уже есть в manifest.json.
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

// ---- единый SW-поллер: забирает события и раздаёт ВКЛАДКАМ ----
let swLastEventId = 0;

// ---- SW-поллер: свой курсор на вкладку, события не теряются ----
const tabCursors = {};   // tabId -> lastEventId
async function swPollOnce() {
  try {
    const token = await ensureToken();
    if (!token) return;
    const tabs = await chrome.tabs.query({ url: [
      "https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
      "https://gemini.google.com/*", "https://chat.deepseek.com/*"
    ]});
    if (!tabs.length) return;
    const minCursor = Math.min(...tabs.map(t => tabCursors[t.id] ?? swLastEventId), swLastEventId);
    const r = await fetch(BRIDGE + "/ext/events_since/" + minCursor,
      { headers: { "X-Bridge-Token": token } });
    if (r.status === 403) {
      await chrome.storage.local.remove("bridge_token");
      return;
    }
    const d = await r.json().catch(() => null);
    if (d && d.events && d.events.length) {
      swLastEventId = d.events[d.events.length - 1].id;
      const { ad_zai, ad_gpt, ad_qwen, ad_gemini, ad_deepseek } = await chrome.storage.local.get(
        ["ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"]);
      const adapterEnabled = {
        zai: ad_zai !== false, gpt: ad_gpt !== false,
        qwen: ad_qwen !== false, gemini: ad_gemini !== false,
        deepseek: ad_deepseek !== false,
      };
      const tabs = await chrome.tabs.query({ url: [
        "https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
        "https://gemini.google.com/*", "https://chat.deepseek.com/*"
      ]});
      for (const t of tabs) {
        const host = (t.url || "").match(/^https:\/\/([^/]+)/)?.[1]?.replace(/^www\./, "") || "";
        const aname = { "chat.z.ai": "zai", "chatgpt.com": "gpt",
                        "chat.qwen.ai": "qwen", "gemini.google.com": "gemini",
                        "chat.deepseek.com": "deepseek" }[host];
        if (!aname || !adapterEnabled[aname]) continue;
        const cur = tabCursors[t.id] ?? 0;
        const pending = d.events.filter(e => e.id > cur);
        if (!pending.length) continue;
        for (const ev of pending) {
          if (ev.adapter && ev.adapter !== aname) continue;
          chrome.tabs.sendMessage(t.id, { type: "busEvent", event: ev }).catch(() => {});
        }
        tabCursors[t.id] = pending[pending.length - 1].id;
      }
    }
  } catch {}
}
setInterval(swPollOnce, 1500);
swPollOnce();

// ---- очистка tabCursors от закрытых вкладок ----
chrome.tabs.onRemoved.addListener((tabId) => {
  delete tabCursors[tabId];
});

setInterval(async () => {
  try {
    const tabs = await chrome.tabs.query({});
    const alive = new Set(tabs.map((t) => t.id));
    for (const id of Object.keys(tabCursors)) {
      if (!alive.has(Number(id))) delete tabCursors[id];
    }
  } catch {}
}, 60000);

// ---- реакция на смену включённых адаптеров в popup ----
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return;
  const keys = ["ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"];
  if (!keys.some((k) => k in changes)) return;
  (async () => {
    const tabs = await chrome.tabs.query({ url: [
      "https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
      "https://gemini.google.com/*", "https://chat.deepseek.com/*"
    ]});
    for (const t of tabs) delete tabCursors[t.id];
    console.log("[bg] adapters changed — tab cursors reset");
  })();
});

// ---- маршрутизация сообщений от content/popup ----
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  // токен для content
  if (msg.type === "getToken") {
    chrome.storage.local.get("bridge_token").then(({ bridge_token }) =>
      sendResponse({ token: bridge_token || "" }));
    return true;
  }

  // состояние bypass для content (прокси — content не имеет CORS-доступа)
  if (msg.type === "getBypassState") {
    (async () => {
      try {
        const { bridge_token } = await chrome.storage.local.get("bridge_token");
        const r = await fetch(BRIDGE + "/api/state", {
          headers: { "X-Bridge-Token": bridge_token },
        });
        const d = await r.json().catch(() => ({}));
        sendResponse(d.bypass || { active: false, level: "off" });
      } catch (e) {
        sendResponse({ active: false, level: "off", error: e.message });
      }
    })();
    return true;
  }

  // команды и файлы → мост
  if (msg.type === "extCommand" || msg.type === "extFile") {
    (async () => {
      try {
        let bridge_token = await chrome.storage.local.get("bridge_token").then(x => x.bridge_token);
        if (!bridge_token) bridge_token = await ensureToken();
        if (!bridge_token) {
          sendResponse({ ok: false, reply_text: "[bridge] токен не задан — popup → Apply" });
          return;
        }
        const endpoint = msg.type === "extFile" ? "/ext/file" : (msg.exec ? "/ext/exec" : "/ext/command");
        const { target_device } = await chrome.storage.local.get("target_device");
        let raw = msg.payload.raw || "";
        if (!/^@[a-z0-9_]+\s/i.test(raw) && target_device) {
          raw = "@" + target_device + " " + raw;
        }
        const payload = { ...msg.payload, raw };
        const r = await fetch(BRIDGE + endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Bridge-Token": bridge_token },
          body: JSON.stringify(payload),
        });
        const data = await r.json().catch(() => ({}));
        sendResponse({ ok: r.ok, status: r.status, ...data });
      } catch (e) {
        sendResponse({ ok: false, reply_text: "[bridge] сервер недоступен: " + e.message });
      }
    })();
    return true;
  }

  // heartbeat → мост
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

  // раздача событий по вкладкам (резерв; основной путь — SW-поллер)
  if (msg.type === "busEvent") {
    chrome.tabs.query({ url: ["https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
                              "https://gemini.google.com/*", "https://chat.deepseek.com/*"] },
      (tabs) => {
        for (const t of tabs) chrome.tabs.sendMessage(t.id, msg).catch(() => {});
      });
    return;
  }

  // v16: принудительный подхват последней команды из активной вкладки.
  // Popup посылает {type:"grabLast"}, SW находит активную вкладку, проверяет
  // домен, пересылает {type:"grabLast"} в content.js, ждёт ответ и передаёт
  // его в popup.
  if (msg.type === "grabLast") {
    (async () => {
      try {
        const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
        if (!tabs.length) { sendResponse({ ok: false, reason: "нет активной вкладки" }); return; }
        const t = tabs[0];
        const host = (t.url || "").match(/^https:\/\/([^/]+)/)?.[1]?.replace(/^www\./, "") || "";
        const aname = { "chat.z.ai": "zai", "chatgpt.com": "gpt",
                        "chat.qwen.ai": "qwen", "gemini.google.com": "gemini",
                        "chat.deepseek.com": "deepseek" }[host];
        if (!aname) {
          sendResponse({ ok: false, reason: "активная вкладка не чат (" + (host || "unknown") + ")" });
          return;
        }
        const resp = await chrome.tabs.sendMessage(t.id, { type: "grabLast" })
          .catch((e) => ({ ok: false, reason: "content.js не ответил: " + (e.message || "") }));
        sendResponse(resp || { ok: false, reason: "пустой ответ от вкладки" });
      } catch (e) {
        sendResponse({ ok: false, reason: e.message });
      }
    })();
    return true;   // асинхронный sendResponse
  }
});