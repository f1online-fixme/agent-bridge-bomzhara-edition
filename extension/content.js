/* v10: три адаптера (zai+gpt+qwen), push-поллинг, FULL-автоотправка (20с). */
console.log("[bridge-ext] content v10", location.hostname);

let ADAPTER_ENABLED = true;
(async () => {
  try {
    const st = await chrome.storage.local.get(["ad_zai", "ad_gpt", "ad_qwen"]);
    const map = { "chat.z.ai": "ad_zai", "chatgpt.com": "ad_gpt", "chat.qwen.ai": "ad_qwen" };
    const key = map[HOST];
    if (key) ADAPTER_ENABLED = st[key] !== false;
    if (!ADAPTER_ENABLED) console.log("[bridge-ext] адаптер выключен в popup — content не активен");
  } catch {}
})();

const ADAPTERS = {
  "chat.z.ai": {
    name: "zai",
    lastMsg: () => [...document.querySelectorAll(".chat-assistant")].pop() || null,
    blocks: (el) => [...el.querySelectorAll("code")]
      .filter((c) => !c.classList.contains("codespan"))
      .map((c) => (c.textContent || "").trim()),
    input: () => document.querySelector("#chat-input"),
    kind: "textarea",
  },
  "chatgpt.com": {
    name: "gpt",
    lastMsg: () => [...document.querySelectorAll('[data-message-author-role="assistant"]')].pop() || null,
    blocks: (el) => [...el.querySelectorAll("pre code")].map((c) => (c.textContent || "").trim()),
    input: () => document.querySelector("#prompt-textarea"),
    kind: "contenteditable",
  },
  "chat.qwen.ai": {
    name: "qwen",
    lastMsg: () => [...document.querySelectorAll(".qwen-chat-message-assistant")].pop() || null,
    // блочный код Qwen = Monaco Editor (view-line по строкам); inline = .qwen-markdown-codespan
    blocks: (el) => {
      const out = [];
      el.querySelectorAll(".monaco-editor").forEach((m) => {
        const body = [...m.querySelectorAll(".view-line")]
          .map((l) => l.innerText)
          .join("\n")
          .replace(/\u00A0/g, " ")     // NBSP → обычный пробел (Monaco-артефакт)
          .trim();
        if (body) out.push(body);
      });
      if (!out.length) {
        [...el.querySelectorAll("code")]
          .filter((c) => !/codespan/i.test(c.className))
          .forEach((c) => { const b = (c.textContent || "").trim(); if (b) out.push(b); });
      }
      return out;
    },
    input: () => document.querySelector("textarea[class*='message-input']") || document.querySelector("textarea"),
    kind: "textarea",
  },
};
const HOST = location.hostname.replace(/^www\./, "");
const ADAPTER = ADAPTERS[HOST];
if (!ADAPTER) { console.warn("[bridge-ext] домен без адаптера:", HOST); }
else {

let BRIDGE_TOKEN = "";
window.__BYPASS_FULL__ = false;   // FULL-автоотправка активна?

function ctxAlive() {
  try { return !!chrome.runtime && !!chrome.runtime.id; } catch { return false; }
}

// getToken (стартовый):
if (ctxAlive()) {
  chrome.runtime.sendMessage({ type: "getToken" }, (r) => { BRIDGE_TOKEN = (r && r.token) || ""; });
  chrome.runtime.sendMessage({ type: "getToken" }, (r) => {
    BRIDGE_TOKEN = (r && r.token) || "";
    syncBypassLevel();   // первая сверка после получения токена
  });  
}

// синхронизация bypass-уровня с сервером (переживает F5/SPA-переходы/перезапуски)
async function syncBypassLevel() {
  if (!ctxAlive()) return;
  try {
    const r = await new Promise((resolve) => {
      chrome.runtime.sendMessage({ type: "getBypassState" }, (x) => resolve(x));
    });
    if (r && r.active !== undefined) {
      const was = window.__BYPASS_FULL__;
      window.__BYPASS_FULL__ = r.active && r.level === "full";
      if (was !== window.__BYPASS_FULL__) {
        console.log("[bridge-ext] bypass-уровень синхронизирован:", r.level, "| FULL:", window.__BYPASS_FULL__);
      }
    }
  } catch {}
}

// периодическая сверка (раз в 30 сек — лёгкий запрос) + при получении токена
setInterval(syncBypassLevel, 30000);
syncBypassLevel();

function hash(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return "h" + (h >>> 0).toString(16);
}

function fillInput(el, text) {
  if (!el) return false;
  try {
    if (ADAPTER.kind === "textarea") {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      setter.call(el, text);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      // повторная вставка через 200мс — Svelte может затирать при рендере
      setTimeout(() => {
        if (el.value !== text) {
          setter.call(el, text);
          el.dispatchEvent(new Event("input", { bubbles: true }));
        }
      }, 200);
      return true;
    }
    el.focus();
    const ok = document.execCommand("selectAll", false, null)
            && document.execCommand("insertText", false, text);
    el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
    if (ok) return true;
    console.warn("[bridge-ext] вставка не взята редактором");
    return false;
  } catch (e) {
    console.warn("[bridge-ext] fillInput error:", e.message);
    return false;
  }
}

function autoSend() {
  // gpt: клик send-кнопки; фолбэк — insertParagraph-путь
  if (ADAPTER.kind === "contenteditable") {
    const btn = document.querySelector('[data-testid="send-button"]') ||
                document.querySelector('button[aria-label="Send prompt"]') ||
                document.querySelector('form button[type="submit"]');
    if (btn && !btn.disabled) { btn.click(); return true; }
    const ta = ADAPTER.input();
    if (!ta) return false;
    ta.focus();
    ta.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertParagraph", data: null }));
    document.execCommand("insertParagraph", false, null);
    return true;
  }
  
  // zai/qwen (textarea): синтетический Enter (проверено — работает на обоих)
  const ta = ADAPTER.input();
  if (!ta) return false;
  ta.dispatchEvent(new KeyboardEvent("keydown", {
    key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
  }));
  return true;
}

function selectorsOk() {
  return !!ADAPTER.input() && !!ADAPTER.lastMsg();
}

// heartbeat:
setInterval(() => {
  if (!ctxAlive()) return;
  chrome.runtime.sendMessage({ type: "heartbeat", payload: {
    adapter: ADAPTER.name, selectors_ok: selectorsOk(), url: location.href } });
}, 20000);

function extractCommands(msgEl) {
  const out = [];
  // NBSP-нормализация: Monaco и некоторые рендеры выдают U+00A0 вместо пробела
  const normalize = (s) => (s || "").replace(/\u00A0/g, " ").trim();
  for (const b of ADAPTER.blocks(msgEl)) {
    const body = normalize(b);
    if (body.startsWith("@file ")) continue;            // file-канал: только панель
    if (/^@[a-z0-9_]+\s/i.test(body) && !body.includes("\n")) {
      if (/^@[a-z0-9_]+\(/i.test(body)) continue;       // слитная скобка = декоратор
      if (/[→←✓✗⚠]/.test(body)) continue;              // стрелки/эмодзи = пояснение
      if (/;\s*$/.test(body)) continue;                 // пояснительный хвост
      out.push({ kind: "cmd", body });
    }
  }
  if (!out.length) {
    for (const ln0 of (msgEl.innerText || "").split("\n")) {
      const ln = normalize(ln0);
      if (ln.startsWith("@file ")) continue;
      if (!/^@[a-z0-9_]+\s/i.test(ln)) continue;
      if (/^@[a-z0-9_]+\(/i.test(ln)) continue;
      if (ln.length > 2000) continue;
      if (/[→←✓✗⚠]/.test(ln)) continue;
      if (/;\s*$/.test(ln)) continue;
      out.push({ kind: "cmd", body: ln });
    }
  }
  return out;
}

let lastHash = "", prevText = "", stableTicks = 0, busy = false;

async function dispatchCmd(body, msgHash, retry = 0) {
  busy = true;
  try {
    let wait = 0;
    while (!BRIDGE_TOKEN && wait < 15000 && ctxAlive()) {
      await new Promise((x) => setTimeout(x, 500)); wait += 500;
    }
    if (!ctxAlive()) return;
    let res = null;
    try {
      res = await chrome.runtime.sendMessage({
        type: "extCommand", exec: true,
        payload: { raw: body, msg_hash: msgHash, url: location.href, adapter: ADAPTER.name, wait_seconds: 45 },
      });
    } catch (e) {
      console.error("[bridge-ext] SW недоступен:", e.message);
      lastHash = "";
      fillInput(ADAPTER.input(), "[bridge] ✗ SW не ответил: " + e.message);
      return;
    }
    if (!res) { console.warn("[bridge-ext] SW вернул пусто — hash освобождён"); lastHash = ""; return; }
    if (res.duplicate) {
      retry = (retry || 0) + 1;
      if (retry <= 3) {
        console.log("[bridge-ext] дубль — осознанный повтор #" + retry);
        return dispatchCmd(body, msgHash + "|r" + retry, retry);
      }
      console.warn("[bridge-ext] повторы исчерпаны");
      return;
    }
    console.log("[bridge-ext] ответ:", res);
    if (res.reply_text) fillInput(ADAPTER.input(), res.reply_text);
  } finally { busy = false; }
}

setInterval(() => {
  if (busy || !ADAPTER) return;
  const msg = ADAPTER.lastMsg();
  if (!msg) return;
  const t = msg.innerText || "";
  stableTicks = (t === prevText) ? stableTicks + 1 : 0;
  prevText = t;
  if (stableTicks < 2) return;
  const h = hash(t);
  if (h === lastHash) return;
  lastHash = h;
  const blocks = extractCommands(msg);
  if (!blocks.length) return;
  if (blocks.length > 1) console.warn("[bridge-ext] несколько блоков, отправляю последний");
  dispatchCmd(blocks[blocks.length - 1].body, h);
}, 700);

/* ---- PUSH ---- */
const seenEvents = new Set();

function handleEvent(ev) {
  if (ev.adapter && ev.adapter !== ADAPTER.name) return;   // чужой чат — молчим
  seenEvents.add(ev.id);
  if (seenEvents.size > 500) {
    // обрезать старейшие (Set сохраняет порядок вставки)
    const excess = seenEvents.size - 400;
    let i = 0;
    for (const v of seenEvents) { if (i++ >= excess) break; seenEvents.delete(v); }
  }  
  console.log("[bridge-ext] event:", ev.kind, ev.id);

  if (ev.kind === "bypass_on") {
    window.__BYPASS_FULL__ = (ev.level === "full");
    console.log("[bridge-ext] bypass_on:", ev.level, "| FULL-автоотправка:", window.__BYPASS_FULL__);
    return;
  } else if (ev.kind === "bypass_off") {
    window.__BYPASS_FULL__ = false;
    return;
  } else if (ev.kind === "bypass_stopped") {
    window.__BYPASS_FULL__ = false;
    fillInput(ADAPTER.input(), `[bridge] ⏸ bypass остановлен: ${ev.reason || "лимит/ошибки"}`);
    return;
  }

  if (ev.kind === "exec_done") {
    const cleanCmd = (ev.raw || "").replace(/^@[a-z0-9_]+\s+/i, "");
    const tail = (ev.output_tail || "(нет вывода)").trim();
    const short = tail.length > 900 ? tail.slice(-700) + "\n…\n" : tail;
    const report = `[bridge] ✓ @${ev.target} ❯ ${cleanCmd}\nexit ${ev.exit_code}\n─\n${short}`;
    console.log("[bridge-ext] try fillInput, композер:", !!ADAPTER.input());
    const inserted = fillInput(ADAPTER.input(), report);
    console.log("[bridge-ext] fillInput результат:", inserted);

    // FULL: авто-отправка через 20 сек — только если вставка удалась
    if (window.__BYPASS_FULL__ && inserted) {
      console.log("[bridge-ext] FULL: авто-отправка через 20с");
      setTimeout(() => {
        if (!window.__BYPASS_FULL__) { console.log("[bridge-ext] FULL выключен — отмена"); return; }
        if (autoSend()) console.log("[bridge-ext] FULL: авто-отправка выполнена");
        else console.warn("[bridge-ext] авто-отправка не удалась — отправь Enter вручную");
      }, 20000);
    }
  } else if (ev.kind === "all_done") {
    const rows = (ev.results || []).map(r => `@${r.target}: ${r.error ? "ERR " + r.error : "exit " + r.exit_code}`).join("\n");
    fillInput(ADAPTER.input(), `[bridge] ✓ @all завершено:\n${rows}`);
  } else if (ev.kind === "file_done") {
    fillInput(ADAPTER.input(), `[bridge] ✓ файл записан: ${ev.path} (${ev.bytes} B${ev.backup ? ", бэкап " + ev.backup : ""})`);
  } else if (ev.kind === "rejected") {
    fillInput(ADAPTER.input(), `[bridge] ✗ карточка отклонена: ${ev.raw}`);
  } else if (ev.kind === "killed") {
    fillInput(ADAPTER.input(), "[bridge] ⛔ kill: мост на паузе");
    window.__BYPASS_FULL__ = false;
  }
}

chrome.runtime.onMessage.addListener((msg) => {
  console.log("[bridge-ext] onMessage получил:", msg.type);
  if (msg.type !== "busEvent") return;
  const ev = msg.event || {};
  console.log("[bridge-ext] busEvent:", ev.kind, "id:", ev.id, "adapter:", ev.adapter);
  if (ev.adapter && ev.adapter !== ADAPTER.name) return;
  handleEvent(msg.event || {});
});

} // end if ADAPTER