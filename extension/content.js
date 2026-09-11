/* v6: push-поллинг /ext/events, чистый префикс в approve-push, fallback-извлечение. */
console.log("[bridge-ext] content v6");

let BRIDGE_TOKEN = "";
chrome.runtime.sendMessage({ type: "getToken" }, (r) => { BRIDGE_TOKEN = (r && r.token) || ""; });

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
  if (!ta) return false;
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
  if (!out.length) {
    for (const ln of (msgEl.innerText || "").split("\n").map((s) => s.trim())) {
      if (ln.startsWith("@file ")) { out.push({ lang: "file", body: ln }); continue; }
      if (!/^@[a-z0-9_]+\s/i.test(ln)) continue;
      if (/^@[a-z0-9_]+\s*\(/i.test(ln)) continue;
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
    const fm = blk.body.match(/^@file\s+(\S+)\s*\n([\s\S]*)$/);
    if (blk.lang === "file" || fm) {
      const path = fm ? fm[1] : "";
      const content = fm ? fm[2] : blk.body;
      if (!path) { fillChatInput("[bridge] ✗ @file без пути"); return; }
      const res = await chrome.runtime.sendMessage({ type: "extFile", payload: { path, content, url: location.href } });
      if (res && res.reply_text) fillChatInput(res.reply_text);
      else if (res && res.ok) fillChatInput(`[bridge] @file ${path} — карточка, пин ${res.code} (${res.existed ? "ПЕРЕЗАПИСЬ" : "новый"})`);
      return;
    }
    if (/^@[a-z0-9_]+/i.test(blk.body)) {
      const res = await chrome.runtime.sendMessage({
        type: "extCommand", exec: true,
        payload: { raw: blk.body, msg_hash: msgHash, url: location.href, adapter: "zai", wait_seconds: 25 },
      });
      if (!res) return;
      if (res.duplicate) return;
      if (res.reply_text) fillChatInput(res.reply_text);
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
  const blocks = extractBlocks(msg).filter((b) => b.lang === "file" || /^@[a-z0-9_]+/i.test(b.body));
  if (!blocks.length) return;
  if (blocks.length > 1) console.warn("[bridge-ext] несколько блоков, отправляю последний");
  dispatch(blocks[blocks.length - 1], h);
}, 700);

/* ---- PUSH: свой поллинг событий ---- */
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
  if (seenEvents.has(ev.id)) return;
  seenEvents.add(ev.id);
  if (seenEvents.size > 200) seenEvents.delete(seenEvents.values().next().value);
  console.log("[bridge-ext] event:", ev.kind, ev.id);
  if (ev.kind === "exec_done" && ev.source === "approve") {
    const cleanCmd = (ev.raw || "").replace(/^@[a-z0-9_]+\s+/i, "");
    const tail = (ev.output_tail || "(нет вывода)").trim();
    const short = tail.length > 900 ? tail.slice(-700) + "\n…\n" : tail;
    fillChatInput(`[bridge] ✓ исполнено (approve): @${ev.target} ❯ ${cleanCmd}\nexit ${ev.exit_code}\n─\n${short}`);
  } else if (ev.kind === "all_done") {
    const rows = (ev.results || []).map(r =>
      `@${r.target}: ${r.error ? "ERR " + r.error : "exit " + r.exit_code}`).join("\n");
    fillChatInput(`[bridge] ✓ @all завершено:\n${rows}`);
  } else if (ev.kind === "file_done") {
    fillChatInput(`[bridge] ✓ файл записан: ${ev.path} (${ev.bytes} B${ev.backup ? ", бэкап " + ev.backup : ""})`);
  } else if (ev.kind === "rejected") {
    fillChatInput(`[bridge] ✗ карточка отклонена: ${ev.raw}`);
  } else if (ev.kind === "killed") {
    fillChatInput("[bridge] ⛔ kill: мост на паузе");
  }
}

pollEvents();