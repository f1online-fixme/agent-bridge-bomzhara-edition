/* agent-bridge adapter — chat.z.ai, v2: полный цикл через /ext/exec.
   Извлечение: блочные <code> без .codespan (inline-упоминания игнорируются),
   fallback — строки ^@. Ответ моста → #chat-input, Enter — человек. */
console.log("[bridge-ext] content v2");

function hash(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return "h" + (h >>> 0).toString(16);
}

function lastAssistant() {
  const list = document.querySelectorAll(".chat-assistant");
  return list.length ? list[list.length - 1] : null;
}

function extractCommands(msgEl) {
  const out = [];
  const codes = [...msgEl.querySelectorAll("code")]
    .filter((c) => !c.classList.contains("codespan"));   // inline-коды — НЕ команды
  let texts = codes.map((c) => (c.textContent || "").trim());
  if (!texts.length) {
    texts = (msgEl.innerText || "").split("\n")
      .map((s) => s.trim()).filter((s) => /^@[a-z]/i.test(s));
  }
  for (const t of texts) {
    if (/^@[a-z0-9_]+/i.test(t) && !t.startsWith("@file")) out.push(t);
    if (t.startsWith("@file")) out.push("@file (доставка файлов — через панель моста)");
  }
  return out;
}

function fillChatInput(text) {
  const ta = document.querySelector("#chat-input");
  if (!ta) { console.warn("[bridge-ext] #chat-input не найден"); return false; }
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
  setter.call(ta, text);
  ta.dispatchEvent(new Event("input", { bubbles: true }));
  return true;
}

let lastHash = "";
let prevText = "";
let stableTicks = 0;
let busy = false;

async function handle(raw, msgHash) {
  busy = true;
  try {
    const res = await chrome.runtime.sendMessage({
      type: "extCommand",
      exec: true,                                   // ← ключ v2: полный цикл
      payload: { raw, msg_hash: msgHash, url: location.href, adapter: "zai", wait_seconds: 25 },
    });
    if (!res) { console.warn("[bridge-ext] background не ответил"); return; }
    if (res.duplicate) { console.log("[bridge-ext] дубль — пропущен"); return; }
    console.log("[bridge-ext] ответ моста:", res);
    if (res.reply_text) fillChatInput(res.reply_text);
  } finally { busy = false; }
}

setInterval(() => {
  if (busy) return;
  const msg = lastAssistant();
  if (!msg) return;
  const t = msg.innerText || "";
  stableTicks = (t === prevText) ? stableTicks + 1 : 0;
  prevText = t;
  if (stableTicks < 2) return;
  const h = hash(t);
  if (h === lastHash) return;
  lastHash = h;
  const cmds = extractCommands(msg);
  if (!cmds.length) return;
  console.log("[bridge-ext] найдены команды:", cmds);
  handle(cmds[cmds.length - 1], h);
}, 700);