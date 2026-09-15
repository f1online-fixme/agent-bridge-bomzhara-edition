/* v8: мульти-адаптер (zai + gpt), push-поллинг, file-канал ТОЛЬКО через панель. */
console.log("[bridge-ext] content v8", location.hostname);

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
};
const HOST = location.hostname.replace(/^www\./, "");
const ADAPTER = ADAPTERS[HOST];
if (!ADAPTER) { console.warn("[bridge-ext] домен без адаптера:", HOST); }
else {

let BRIDGE_TOKEN = "";

function ctxAlive() {
  try { return !!chrome.runtime && !!chrome.runtime.id; } catch { return false; }
}

// getToken (стартовый):
if (ctxAlive()) {
  chrome.runtime.sendMessage({ type: "getToken" }, (r) => { BRIDGE_TOKEN = (r && r.token) || ""; });
}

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
      return true;
    }
    el.focus();
    const ok = document.execCommand("selectAll", false, null)
            && document.execCommand("insertText", false, text);
    el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
    if (ok) return true;
    console.warn("[bridge-ext] вставка не взята редактором — отчёт в консоли:\n" + text);
    return false;
  } catch (e) {
    console.warn("[bridge-ext] fillInput error:", e.message);
    return false;
  }
}

function selectorsOk() {
  return !!ADAPTER.input() && !!ADAPTER.lastMsg();
}

// heartbeat:
setInterval(() => {
  if (!ctxAlive()) return;   // осиротевший скрипт — молча не мешаем
  chrome.runtime.sendMessage({ type: "heartbeat", payload: {
    adapter: ADAPTER.name, selectors_ok: selectorsOk(), url: location.href } });
}, 20000);	

function extractCommands(msgEl) {
  const out = [];
  // DOM-ветка: блочные code (zai: без codespan; gpt: только внутри pre)
  for (const b of ADAPTER.blocks(msgEl)) {
    if (b.startsWith("@file ")) continue;            // file-канал: только панель
    if (/^@[a-z0-9_]+\s/i.test(b) && !b.includes("\n")) {
      // декоратор-стиль: @app( — скобка СРАЗУ после цели (без пробела)
      if (/^@[a-z0-9_]+\(/i.test(b)) continue;
      // декоративные символы/хвосты-пояснения = строка из текста, не команда
      if (/[→←✓✗⚠]/.test(b)) continue;
      if (/;\s*$/.test(b)) continue;
      out.push({ kind: "cmd", body: b });
    }
  }
  // строковый fallback: однострочные @-команды из текста
  if (!out.length) {
    for (const ln of (msgEl.innerText || "").split("\n").map((s) => s.trim())) {
      if (ln.startsWith("@file ")) continue;
      if (!/^@[a-z0-9_]+\s/i.test(ln)) continue;
      if (/^@[a-z0-9_]+\(/i.test(ln)) continue;      // слитная скобка = декоратор
      if (ln.length > 2000) continue;
      if (/[→←✓✗⚠]/.test(ln)) continue;             // стрелки/эмодзи = пояснение
      if (/;\s*$/.test(ln)) continue;                // пояснительный хвост после ;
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
let lastEventId = 0;
const seenEvents = new Set();

async function pollEvents() {
  while (!BRIDGE_TOKEN) {
    if (!ctxAlive()) return;
    await new Promise((x) => setTimeout(x, 1000));
  }
  try {
    if (!ctxAlive()) return;
    const res = await new Promise((resolve) => {
      chrome.runtime.sendMessage({ type: "pollEvents", since: lastEventId }, (x) => resolve(x));
    });
    if (res && res.events) {
      for (const ev of res.events) {
        lastEventId = Math.max(lastEventId, ev.id);
        handleEvent(ev);
      }
    } else if (res && res.error) {
      console.warn("[bridge-ext] poll err:", res.error);
    }
  } catch (e) { console.warn("[bridge-ext] poll err:", e.message); }
  setTimeout(pollEvents, 1500);
}

function handleEvent(ev) {
  if (ev.adapter && ev.adapter !== ADAPTER.name) return;   // чужой чат — молчим
  if (seenEvents.has(ev.id)) return;
  seenEvents.add(ev.id);
  console.log("[bridge-ext] event:", ev.kind, ev.id);
  if (ev.kind === "exec_done" && ev.source === "approve") {
    const cleanCmd = (ev.raw || "").replace(/^@[a-z0-9_]+\s+/i, "");
    const tail = (ev.output_tail || "(нет вывода)").trim();
    const short = tail.length > 900 ? tail.slice(-700) + "\n…\n" : tail;
    fillInput(ADAPTER.input(), `[bridge] ✓ исполнено (approve): @${ev.target} ❯ ${cleanCmd}\nexit ${ev.exit_code}\n─\n${short}`);
  } else if (ev.kind === "all_done") {
    const rows = (ev.results || []).map(r => `@${r.target}: ${r.error ? "ERR " + r.error : "exit " + r.exit_code}`).join("\n");
    fillInput(ADAPTER.input(), `[bridge] ✓ @all завершено:\n${rows}`);
  } else if (ev.kind === "file_done") {
    fillInput(ADAPTER.input(), `[bridge] ✓ файл записан: ${ev.path} (${ev.bytes} B${ev.backup ? ", бэкап " + ev.backup : ""})`);
  } else if (ev.kind === "rejected") {
    fillInput(ADAPTER.input(), `[bridge] ✗ карточка отклонена: ${ev.raw}`);
  } else if (ev.kind === "killed") {
    fillInput(ADAPTER.input(), "[bridge] ⛔ kill: мост на паузе");
  }
}

pollEvents();

} // end if ADAPTER