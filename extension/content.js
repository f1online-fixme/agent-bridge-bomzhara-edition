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
chrome.runtime.sendMessage({ type: "getToken" }, (r) => { BRIDGE_TOKEN = (r && r.token) || ""; });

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
setInterval(() => {
  chrome.runtime.sendMessage({ type: "heartbeat", payload: {
    adapter: ADAPTER.name, selectors_ok: selectorsOk(), url: location.href } });
}, 20000);

function extractCommands(msgEl) {
  const out = [];
  for (const b of ADAPTER.blocks(msgEl)) {
    if (b.startsWith("@file ")) continue;            // file-канал: только панель
    if (/^@[a-z0-9_]+\s/i.test(b)) out.push({ kind: "cmd", body: b });
  }
  if (!out.length) {                                  // строковый fallback
    for (const ln of (msgEl.innerText || "").split("\n").map((s) => s.trim())) {
      if (ln.startsWith("@file ")) continue;          // и тут не глотаем
      if (!/^@[a-z0-9_]+\s/i.test(ln)) continue;
      if (/^@[a-z0-9_]+\s*\(/i.test(ln)) continue;
      if (ln.length > 2000) continue;
      out.push({ kind: "cmd", body: ln });
    }
  }
  return out;
}

let lastHash = "", prevText = "", stableTicks = 0, busy = false;

async function dispatchCmd(body, msgHash) {
  busy = true;
  try {
    let res = null;
    try {
      res = await chrome.runtime.sendMessage({
        type: "extCommand", exec: true,
        payload: { raw: body, msg_hash: msgHash, url: location.href, adapter: ADAPTER.name, wait_seconds: 45 },
      });
    } catch (e) {
      console.error("[bridge-ext] SW недоступен:", e.message);
      fillInput(ADAPTER.input(), "[bridge] ✗ SW не ответил: " + e.message);
      return;
    }
    if (!res) { console.warn("[bridge-ext] SW вернул пусто"); return; }
    if (res.duplicate) { console.log("[bridge-ext] дубль"); return; }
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
  if (!BRIDGE_TOKEN) return;
  try {
    const r = await fetch("http://127.0.0.1:8765/ext/events?since=" + lastEventId,
      { headers: { "X-Bridge-Token": BRIDGE_TOKEN } });
    if (r.ok && r.body) {
      const reader = r.body.getReader(), dec = new TextDecoder();
      let acc = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        acc += dec.decode(value, { stream: true });
        let i;
        while ((i = acc.indexOf("\n\n")) >= 0) {
          const frame = acc.slice(0, i); acc = acc.slice(i + 2);
          let id = null, data = null;
          for (const line of frame.split("\n")) {
            if (line.startsWith("id: ")) id = line.slice(4);
            else if (line.startsWith("data: ")) data = line.slice(6);
          }
          if (id !== null) lastEventId = parseInt(id, 10);
          if (!data) continue;
          try { handleEvent(JSON.parse(data)); } catch {}
        }
      }
    }
  } catch {}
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