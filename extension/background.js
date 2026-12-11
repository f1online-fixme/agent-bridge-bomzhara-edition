const BRIDGE = "http://127.0.0.1:8765";

async function bootToken() {
  try {
    const r = await fetch(BRIDGE + "/api/boot", {
      headers: { "X-Bridge-Extension-Id": chrome.runtime.id },
    });
    const d = await r.json().catch(() => ({}));
    if (d.token) {
      await chrome.storage.local.set({ bridge_token: d.token });
      return d.token;
    }
  } catch {}
  return "";
}

async function refreshToken() {
  // Сначала пробуем получить новый токен и не удаляем старый до успеха:
  // 403 мог вернуть /ext/* из-за проверки ID расширения, а не из-за токена.
  const fresh = await bootToken();
  if (fresh) return fresh;
  try {
    const { bridge_token } = await chrome.storage.local.get("bridge_token");
    return bridge_token || "";
  } catch {
    return "";
  }
}

async function ensureToken() {
  const { bridge_token } = await chrome.storage.local.get("bridge_token");
  if (bridge_token) return bridge_token;
  return bootToken();
}
ensureToken();

// Запрос с токеном: при 403 (токен устарел) забираем новый из /api/boot
// и повторяем один раз. Так расширение восстанавливается само.
async function authFetch(path, init = {}) {
  let token = await ensureToken();
  const request = (tk) => fetch(BRIDGE + path, {
    ...init,
    headers: {
      ...(init.headers || {}),
      "X-Bridge-Token": tk,
      // Service worker может не прислать Origin, а /ext/* требует
      // подтверждение ID расширения.
      "X-Bridge-Extension-Id": chrome.runtime.id,
    },
  });
  let r = await request(token);
  if (r.status === 403) {
    token = await refreshToken();
    if (token) r = await request(token);
  }
  return r;
}

let swLastEventId = 0;
const tabCursors = {};

async function swPollOnce() {
  try {
    const tabs = await chrome.tabs.query({ url: [
      "https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
      "https://gemini.google.com/*", "https://chat.deepseek.com/*"
    ]});
    if (!tabs.length) return;
    const minCursor = Math.min(...tabs.map(t => tabCursors[t.id] ?? swLastEventId), swLastEventId);
    const r = await authFetch("/ext/events_since/" + minCursor);
    if (!r.ok) return;
    const d = await r.json().catch(() => null);
    if (d && d.events && d.events.length) {
      swLastEventId = d.events[d.events.length - 1].id;
      const { ad_zai, ad_gpt, ad_qwen, ad_gemini, ad_deepseek } = await chrome.storage.local.get(
        ["ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"]);
      const adapterEnabled = {
        zai: ad_zai !== false, gpt: ad_gpt !== false, qwen: ad_qwen !== false,
        gemini: ad_gemini !== false, deepseek: ad_deepseek !== false,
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

chrome.tabs.onRemoved.addListener((tabId) => { delete tabCursors[tabId]; });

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
  })();
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "getToken") {
    ensureToken().then((token) => sendResponse({ token: token || "" }));
    return true;
  }
  
  // v18.0: отдаем адаптеры из конфига
  if (msg.type === "getAdapters") {
    (async () => {
      try {
        const r = await authFetch("/ext/adapters");
        if (r.ok) {
            const data = await r.json();
            sendResponse({ ok: true, adapters: data });
        } else {
            sendResponse({ ok: false, error: "http " + r.status });
        }
      } catch (e) {
        sendResponse({ ok: false, error: e.message });
      }
    })();
    return true;
  }

  if (msg.type === "getBypassState") {
    (async () => {
      try {
        const r = await authFetch("/api/state");
        const d = await r.json().catch(() => ({}));
        sendResponse(d.bypass || { active: false, level: "off" });
      } catch (e) { sendResponse({ active: false, level: "off", error: e.message }); }
    })();
    return true;
  }

  if (msg.type === "extCommand" || msg.type === "extFile") {
    (async () => {
      try {
        const endpoint = msg.type === "extFile" ? "/ext/file" : (msg.exec ? "/ext/exec" : "/ext/command");
        const { target_device } = await chrome.storage.local.get("target_device");
        let raw = msg.payload.raw || "";
        if (!/^@[a-z0-9_]+\s/i.test(raw) && target_device) raw = "@" + target_device + " " + raw;
        const payload = { ...msg.payload, raw };
        const r = await authFetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await r.json().catch(() => ({}));
        sendResponse({ ok: r.ok, status: r.status, ...data });
      } catch (e) { sendResponse({ ok: false, reply_text: "[bridge] сервер недоступен: " + e.message }); }
    })();
    return true;
  }

  if (msg.type === "heartbeat") {
    (async () => {
      try {
        await authFetch("/ext/heartbeat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(msg.payload),
        });
      } catch {}
    })();
    return;
  }

  if (msg.type === "busEvent") {
    chrome.tabs.query({ url: ["https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
                              "https://gemini.google.com/*", "https://chat.deepseek.com/*"] },
      (tabs) => { for (const t of tabs) chrome.tabs.sendMessage(t.id, msg).catch(() => {}); });
    return;
  }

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
        if (!aname) { sendResponse({ ok: false, reason: "активная вкладка не чат" }); return; }
        const resp = await chrome.tabs.sendMessage(t.id, { type: "grabLast" })
          .catch((e) => ({ ok: false, reason: "content.js не ответил: " + (e.message || "") }));
        sendResponse(resp || { ok: false, reason: "пустой ответ от вкладки" });
      } catch (e) { sendResponse({ ok: false, reason: e.message }); }
    })();
    return true;
  }
});