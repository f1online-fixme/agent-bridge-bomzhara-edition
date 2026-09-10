/* v4: команды через /ext/exec, файлы через /ext/file, push, heartbeat. */
console.log("[bridge-ext] content v4");

function hash(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return "h" + (h >>> 0).toString(16);
}
function lastAssistant() {
  const list = document.querySelectorAll(".chat-assistant");
  return list.length ? list[list.length - 1] : null;
}
function fillChatInput(text) {
  const ta = document.querySelector("#chat-input");
  if (!ta) { console.warn("[bridge-ext] #chat-input не найден"); return false; }
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
  setter.call(ta, text);
  ta.dispatchEvent(new Event("input", { bubbles: true }));
  return true;
}
function selectorsOk() {
  return !!document.querySelector("#chat-input") && !!document.querySelector(".chat-assistant");
}
setInterval(() => {
  chrome.runtime.sendMessage({ type: "heartbeat", payload: {
    adapter: "zai", selectors_ok: selectorsOk(), url: location.href } });
}, 20000);

// парсинг fenced-блоков из текста сообщения (надёжнее DOM-обхода при склейках)
function extractBlocks(msgEl) {
  const out = [];
  const codes = [...msgEl.querySelectorAll("code")]
    .filter((c) => !c.classList.contains("codespan"));
  for (const c of codes) {
    const body = (c.textContent || "").trim();
    if (body.startsWith("@file ")) { out.push({ lang: "file", body }); continue; }
    if (/^@[a-z0-9_]+(\s|$)/.test(body) && !body.includes("\n"))
      out.push({ lang: "cmd", body });
  }
  // FALLBACK: блоки отрендерены не <code> — берём однострочные @-команды из текста
  // FALLBACK: блоки отрендерены не <code> — берём однострочные @-команды из текста
  if (!out.length) {
    for (const ln of (msgEl.innerText || "").split("\n").map((s) => s.trim())) {
      if (ln.startsWith("@file ")) { out.push({ lang: "file", body: ln }); continue; }
      // цель + пробел; отсекаем декораторы (@xxx(...) — точка/скобка сразу после цели)
      if (!/^@[a-z0-9_]+\s/i.test(ln)) continue;
      if (/^@[a-z0-9_]+\s*\(/i.test(ln)) continue;      // декоратор-стиль: @app (...)
      if (ln.length > 2000) continue;
      out.push({ lang: "cmd", body: ln });
    }
  }
  return out;
}

let lastHash = "", prevText = "", stableTicks = 0, busy = false;

async function dispatch(blk, msgHash) {
  busy = true;
  try {
    // файл?
    const fm = blk.body.match(/^@file\s+(\S+)\s*\n([\s\S]*)$/);
    if (blk.lang === "file" || fm) {
      const path = fm ? fm[1] : "";
      const content = fm ? fm[2] : blk.body;
      if (!path) { fillChatInput("[bridge] ✗ @file без пути"); return; }
      const res = await chrome.runtime.sendMessage({
        type: "extFile",
        payload: { path, content, url: location.href },
      });
      console.log("[bridge-ext] file:", res);
      if (res && res.reply_text) fillChatInput(res.reply_text);
      else if (res && res.ok) fillChatInput(`[bridge] @file ${path} — карточка, пин ${res.code} (${res.existed ? "ПЕРЕЗАПИСЬ" : "новый"})`);
      return;
    }
    // команда?
    if (/^@[a-z0-9_]+/i.test(blk.body)) {
      const res = await chrome.runtime.sendMessage({
        type: "extCommand", exec: true,
        payload: { raw: blk.body, msg_hash: msgHash, url: location.href, adapter: "zai", wait_seconds: 25 },
      });
      if (!res) { console.warn("[bridge-ext] background не ответил"); return; }
      if (res.duplicate) { console.log("[bridge-ext] дубль"); return; }
      console.log("[bridge-ext] ответ:", res);
      if (res.reply_text) fillChatInput(res.reply_text);
      return;
    }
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
  const blocks = extractBlocks(msg).filter((b) =>
    b.lang === "file" || /^@[a-z0-9_]+/i.test(b.body));
  if (!blocks.length) return;
  if (blocks.length > 1) console.warn("[bridge-ext] несколько блоков, отправляю последний");
  dispatch(blocks[blocks.length - 1], h);
}, 700);

// push-события
chrome.runtime.onMessage.addListener((msg) => {
  if (msg.type !== "bridgeEvent") return;
  const ev = msg.event || {};
  if (ev.kind === "exec_done" && ev.source === "approve") {
    const tail = (ev.output_tail || "(нет вывода)").trim();
    const short = tail.length > 900 ? tail.slice(-700) + "\n…\n" : tail;
    fillChatInput(`[bridge] ✓ исполнено (approve): @${ev.target} ❯ ${ev.raw}\nexit ${ev.exit_code}\n─\n${short}`);
  } else if (ev.kind === "file_done") {
    fillChatInput(`[bridge] ✓ файл записан: ${ev.path} (${ev.bytes} B${ev.backup ? ", бэкап " + ev.backup : ""})`);
  } else if (ev.kind === "rejected") {
    fillChatInput(`[bridge] ✗ карточка отклонена: ${ev.raw}`);
  } else if (ev.kind === "killed") {
    fillChatInput("[bridge] ⛔ kill: очередь очищена, мост на паузе");
  }
});