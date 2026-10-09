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
    // опрашиваем шину с МИНИМАЛЬНЫМ курсором всех вкладок (не пропускаем события)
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
      // настройки адаптеров (какие включены)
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
        // адаптер вкладки — по URL
        const host = (t.url || "").match(/^https:\/\/([^/]+)/)?.[1]?.replace(/^www\./, "") || "";
        const aname = { "chat.z.ai": "zai", "chatgpt.com": "gpt",
                        "chat.qwen.ai": "qwen", "gemini.google.com": "gemini",
                        "chat.deepseek.com": "deepseek" }[host];
        if (!aname || !adapterEnabled[aname]) continue;   // выключенный адаптер — skip
        const cur = tabCursors[t.id] ?? 0;
        const pending = d.events.filter(e => e.id > cur);
        if (!pending.length) continue;
        // v15: событие с явным adapter адресуется ТОЛЬКО этому адаптеру.
        // Событие без adapter (bypass_on/off, killed, ...) — broadcast всем
        // включённым вкладкам. Это гарантирует, что exec_done с adapter=qwen
        // не попадёт в композер deepseek, даже если тот content активен.
        for (const ev of pending) {
          if (ev.adapter && ev.adapter !== aname) continue;
          chrome.tabs.sendMessage(t.id, { type: "busEvent", event: ev }).catch(() => {});
        }
        // Курсор двигаем по ВСЕЙ пачке, включая чужие события: иначе при
        // следующем поллинге они снова прилетят и снова будут отфильтрованы.
        tabCursors[t.id] = pending[pending.length - 1].id;
      }
    }
  } catch {}
}
setInterval(swPollOnce, 1500);
swPollOnce();

// ---- очистка tabCursors от закрытых вкладок ----
// Записи создаются в swPollOnce и иначе живут до перезапуска SW.
// chrome.tabs.onRemoved срабатывает надёжнее и мгновенно, но интервал —
// страховка на случай пропущенного события (SW уснул ровно в момент
// закрытия вкладки, событие потеряно).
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
// Снятие галочки ad_deepseek (и т.п.) немедленно сбрасывает таб-курсор
// этой вкладки, чтобы при возврате галочки вкладка не получила весь
// накопленный хвост событий. Реакция самих content.js на storage.onChanged
// реализована в content.js (см. там) — здесь только гигиена курсоров.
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

// ---- сообщение от popup: «я применил настройки, разбуди content.js» ----
// Popup после chrome.storage.local.set посылает всем content-скриптам
// {type:"settingsApplied"} — content.js перечитывает состояние адаптера
// из storage и включает/выключает себя. Это страховка от случаев, когда
// storage.onChanged по какой-то причине не доставляется (SW спал, гонка).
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
        // подстановка цели из настроек (оператор выбрал в popup)
        const { target_device } = await chrome.storage.local.get("target_device");
        let raw = msg.payload.raw || "";
        // если LLM уже прислала @цель — не трогаем (совместимость);
        // иначе добавляем цель из настроек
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
});