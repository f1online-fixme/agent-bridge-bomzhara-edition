/* v18.5: Z.ai и DeepSeek — ждём окончания генерации по кнопке Stop и
   положительному признаку Send в композере, затем требуем стабильности
   блока 2.5 с. Команда больше не уходит обрезанной в середине стрима. */
console.log("[bridge-ext] content v18.5", location.hostname);

const DEFAULT_ADAPTERS = {
  "chat.z.ai": {
    name: "zai",
    last_msg: [".chat-assistant", ".chat-message", "div[class*=\"assistant\"]", ".markdown"],
    blocks: [
      { selector: ".cm-content", type: "lines", inner: ".cm-line" },
      { selector: "code:not(.codespan)", type: "text" }
    ],
    generating: [
      "div[aria-label=\"Stop\"]",
      "button.rounded-full span.size-3.rounded-xs"
    ],
    input: ["#chat-input", "textarea"],
    send: ["enter"]
  },
  "chatgpt.com": {
    name: "gpt",
    last_msg: ["[data-message-author-role=\"assistant\"]", "article[data-testid^=\"conversation-turn-\"]", ".group", ".markdown"],
    blocks: [
      { selector: "[data-code-block=\"true\"] pre", type: "text" },
      { selector: ".cm-content", type: "text" },
      { selector: "pre code", type: "text" },
      { selector: "pre", type: "text" },
      { selector: "div[class*=\"whitespace-pre\"]", type: "text" }
    ],
    input: ["#prompt-textarea", "div[contenteditable=\"true\"]", "textarea"],
    send: ["[data-testid=\"send-button\"]", "button[aria-label=\"Send prompt\"]", "enter"]
  },
  "chat.qwen.ai": {
    name: "qwen",
    last_msg: [".qwen-chat-message-assistant"],
    blocks: [
      { selector: ".monaco-editor", type: "lines", inner: ".view-line" },
      { selector: "code:not(.codespan)", type: "text" }
    ],
    input: ["textarea[class*='message-input']", "div[contenteditable=\"true\"]", "textarea"],
    send: ["enter"]
  },
  "gemini.google.com": {
    name: "gemini",
    last_msg: ["model-response", "response-container"],
    blocks: [
      { selector: "[data-test-id=\"code-content\"]", type: "text" },
      { selector: "code-block", type: "text" },
      { selector: "code:not(.codespan)", type: "text" }
    ],
    input: ["rich-textarea .ql-editor", "[contenteditable=\"true\"]"],
    send: ["enter"]
  },
  "chat.deepseek.com": {
    name: "deepseek",
    last_msg: [".ds-markdown.ds-assistant-message-main-content"],
    blocks: [{ selector: "pre", type: "text" }],
    generating: ["div[aria-label=\"Stop\"]"],
    done: ["div[role=\"button\"] svg path[d^=\"M8.3125 0.980206\"]"],
    input: ["textarea#chat-input", "textarea"],
    send: ["enter"]
  }
};

const HOST = location.hostname.replace(/^www\./, "");
let ADAPTER = buildAdapter(DEFAULT_ADAPTERS[HOST]);

const ADAPTER_KEY = {
  "chat.z.ai": "ad_zai", "chatgpt.com": "ad_gpt",
  "chat.qwen.ai": "ad_qwen", "gemini.google.com": "ad_gemini",
  "chat.deepseek.com": "ad_deepseek"
}[HOST];

function isVisible(el) {
  if (!el) return false;
  const r = el.getBoundingClientRect();
  if (r.width === 0 && r.height === 0) return false;
  const st = getComputedStyle(el);
  return st.display !== "none" && st.visibility !== "hidden" && st.opacity !== "0";
}

function buildAdapter(cfg) {
  if (!cfg) return null;
  return {
    name: cfg.name || "unknown",
    lastMsg: () => {
      for (const sel of cfg.last_msg) {
        const els = [...document.querySelectorAll(sel)];
        if (els.length) return els.pop();
      }
      return null;
    },
    allMsgs: () => {
      for (const sel of cfg.last_msg) {
        const els = [...document.querySelectorAll(sel)];
        if (els.length) return els;
      }
      return [];
    },
    blocks: (el) => {
      const out = [];
      for (const rule of cfg.blocks) {
        const nodes = [...el.querySelectorAll(rule.selector)];
        if (!nodes.length) continue;
        if (rule.type === "lines" && rule.inner) {
          nodes.forEach(n => {
            const lines = [...n.querySelectorAll(rule.inner)].map(l => l.textContent || "").join("\n").trim();
            if (lines) out.push(lines);
          });
        } else {
          nodes.forEach(n => {
            const txt = (n.textContent || "").trim();
            if (txt) out.push(txt);
          });
        }
        if (out.length) return out;
      }
      return out;
    },
    generating: () => {
      const sels = Array.isArray(cfg.generating)
        ? cfg.generating
        : (cfg.generating ? [cfg.generating] : []);
      for (const sel of sels) {
        try { if (document.querySelector(sel)) return true; } catch {}
      }
      return false;
    },
    // Положительный признак «ответ дописан» (DeepSeek: видна стрелка Send).
    // Адаптеры без done-селекторов совместимы: gate всегда открыт.
    done: () => {
      const sels = Array.isArray(cfg.done)
        ? cfg.done
        : (cfg.done ? [cfg.done] : []);
      if (!sels.length) return true;
      for (const sel of sels) {
        try {
          const els = [...document.querySelectorAll(sel)];
          if (els.some((el) => isVisible(el))) return true;
        } catch {}
      }
      return false;
    },
    input: () => {
      for (const sel of cfg.input) {
        const el = document.querySelector(sel);
        if (el) return el;
      }
      return null;
    },
    send: () => {
      for (const sel of cfg.send) {
        if (sel === "enter") continue;
        const btn = document.querySelector(sel);
        if (btn && !btn.disabled) { btn.click(); return true; }
      }
      const el = ADAPTER.input();
      if (!el) return false;
      el.focus();
      el.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    }
  };
}

if (!ADAPTER) { console.warn("[bridge-ext] домен без адаптера:", HOST); }
else {
  chrome.storage.local.get(["ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"]).then((st) => {
    if (ADAPTER_KEY && st[ADAPTER_KEY] === false) {
      window.__BRIDGE_DISABLED__ = true;
      return;
    }
    window.__BRIDGE_DISABLED__ = false;
    initBridge();
  }).catch(() => { window.__BRIDGE_DISABLED__ = false; initBridge(); });

  if (ADAPTER_KEY) {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== "local") return;
      if (!(ADAPTER_KEY in changes)) return;
      const now = changes[ADAPTER_KEY].newValue;
      const was = window.__BRIDGE_DISABLED__;
      if (now === false) { window.__BRIDGE_DISABLED__ = true; }
      else if (now === true || now === undefined) {
        window.__BRIDGE_DISABLED__ = false;
        if (was) { try { initBridge(); } catch (e) {} }
      }
    });
  }

  function initBridge() {
    let BRIDGE_TOKEN = "";
    function ctxAlive() {
      try { return !!chrome.runtime && !!chrome.runtime.id; } catch { return false; }
    }

    if (ctxAlive()) {
      chrome.runtime.sendMessage({ type: "getToken" }, (r) => {
        BRIDGE_TOKEN = (r && r.token) || "";
        syncBypassLevel();
        
        chrome.runtime.sendMessage({ type: "getAdapters" }, (res) => {
            if (res && res.ok && res.adapters && res.adapters[HOST]) {
                const dynAdapter = buildAdapter(res.adapters[HOST]);
                if (dynAdapter) {
                    ADAPTER = dynAdapter;
                    console.log("[bridge-ext] адаптеры загружены с сервера для", HOST);
                }
            }
        });
      });
    }

    async function syncBypassLevel() {
      if (!ctxAlive() || !BRIDGE_TOKEN) return;
      try {
        const r = await new Promise((resolve) => chrome.runtime.sendMessage({ type: "getBypassState" }, (x) => resolve(x)));
        if (r && r.active !== undefined) {
          const was = window.__BYPASS_FULL__;
          window.__BYPASS_FULL__ = r.active && r.level === "full";
          if (was !== window.__BYPASS_FULL__) console.log("[bridge-ext] bypass-синхронизирован:", r.level);
        }
      } catch (e) {}
    }

    setInterval(syncBypassLevel, 15000);

    function hash(s) {
      let h = 0;
      for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
      return "h" + (h >>> 0).toString(16);
    }

    function fillInput(el, text) {
      if (!el) return false;
      try {
        const isTextarea = el.tagName === "TEXTAREA";
        if (isTextarea) {
          const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
          setter.call(el, text);
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
        } else {
          el.focus();
          const ok = document.execCommand("selectAll", false, null) && document.execCommand("insertText", false, text);
          el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text, inputType: "insertText" }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
          el.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true }));
          if (!ok) return false;
        }
        return true;
      } catch (e) { return false; }
    }

    let lastReportText = "", lastReportTs = 0;
    function fillReport(text) {
      if (text === lastReportText && Date.now() - lastReportTs < 10000) return true;
      const ok = fillInput(ADAPTER.input(), text);
      if (ok) { lastReportText = text; lastReportTs = Date.now(); }
      return ok;
    }

    function maybeAutoSend(inserted, text) {
      if (!window.__BYPASS_FULL__ || !inserted) return;
      console.log("[bridge-ext] FULL: авто-отправка через 20с");
      setTimeout(() => {
        if (window.__BYPASS_FULL__ && !window.__BRIDGE_DISABLED__) {
            if (ADAPTER.send()) console.log("[bridge-ext] FULL: авто-отправка выполнена");
        }
      }, 20000);
    }

    function selectorsOk() { return !!ADAPTER.input(); }

    setInterval(() => {
      if (!ctxAlive() || window.__BRIDGE_DISABLED__) return;
      chrome.runtime.sendMessage({ type: "heartbeat", payload: {
        adapter: ADAPTER.name, selectors_ok: selectorsOk(), url: location.href } });
    }, 20000);

    function hasDecorativeOutsideQuotes(s) {
      let q = null;
      for (let i = 0; i < s.length; i++) {
        const ch = s[i];
        if (q) { if (ch === q) q = null; continue; }
        if (ch === '"' || ch === "'") { q = ch; continue; }
        if (/[→←✓✗⚠]/.test(ch)) return true;
      }
      return false;
    }

    function extractCommands(msgEl) {
      const out = [];
      const normalize = (s) => (s || "").replace(/\u00A0/g, " ").trim();
      const blocks = ADAPTER.blocks(msgEl);

      for (const b of blocks) {
        const body = normalize(b);
        if (!body) continue;
        
        // v18.2: диагностика отбрасывания
        if (!/^@[a-z0-9_]+\s/i.test(body) && !/^jobs\s/i.test(body)) {
            console.log("[bridge-ext] блок отброшен (нет @цели или jobs):", body.slice(0, 40).replace(/\n/g, " "));
            continue;
        }
        if (body.startsWith("@file ") || /^@[a-z0-9_]+\(/i.test(body)) {
            console.log("[bridge-ext] блок отброшен (@file или декоратор):", body.slice(0, 40));
            continue;
        }
        if (hasDecorativeOutsideQuotes(body) || /;\s*$/.test(body) || body.length > 8000) {
            console.log("[bridge-ext] блок отброшен (декор, ;, или >8000):", body.slice(0, 40));
            continue;
        }
        out.push({ kind: "cmd", body });
      }
      return out;
    }

    function isJobsCommand(body) { return /^@?[a-z0-9_]*\s*jobs\s+(status|wait|type|kill)\s+cmd_[a-f0-9]{10}/i.test(body || ""); }

    let lastHash = "", prevText = "", stableTicks = 0, stableSince = 0, busy = false;
    const STABLE_TICKS = 2;
    const STABLE_MS = 2500;
    const COOLDOWN_MS = 30000;
    const recentCmds = new Map();
    let lastCmdEl = null, lastCmdBody = "";

    async function dispatchCmd(body, msgHash, retry = 0) {
      if (window.__BRIDGE_DISABLED__) return;
      busy = true;
      recentCmds.set(body, Date.now());
      try {
        let wait = 0;
        while (!BRIDGE_TOKEN && wait < 15000 && ctxAlive()) { await new Promise((x) => setTimeout(x, 500)); wait += 500; }
        if (!ctxAlive() || window.__BRIDGE_DISABLED__) return;
        let res = null;
        try {
          res = await chrome.runtime.sendMessage({
            type: "extCommand", exec: true,
            payload: { raw: body, msg_hash: msgHash, url: location.href, adapter: ADAPTER.name, wait_seconds: 60 },
          });
        } catch (e) { return; }
        
        if (!res || res.duplicate) {
            if (res && res.duplicate && retry < 3) return await dispatchCmd(body, msgHash + "|r" + retry, retry + 1);
            return;
        }
        if (res.ok === false) { recentCmds.delete(body); lastCmdEl = null; }
        if (res.reply_text) {
          const inserted = fillReport(res.reply_text);
          maybeAutoSend(inserted, res.reply_text);
        }
      } finally {
        if (recentCmds.has(body)) recentCmds.set(body, Date.now());
        busy = false;
      }
    }

    setInterval(() => {
      if (busy || !ADAPTER || window.__BRIDGE_DISABLED__) return;

      // Сайт сам сообщает, что ещё печатает (Z.ai: кнопка Stop вместо Send).
      // Пока идёт генерация, текст нельзя считать стабильным: в стриме
      // бывают паузы длиннее STABLE_TICKS, из-за которых уходила обрезанная
      // команда. Ждём смены Stop → Send и только потом считаем тишину.
      if (ADAPTER.generating && ADAPTER.generating()) {
        stableTicks = 0; prevText = ""; stableSince = 0;
        return;
      }

      // Положительный признак завершения: пока его нет (стрелка Send не видна),
      // не считаем текст стабильным и ничего не отправляем.
      if (ADAPTER.done && !ADAPTER.done()) {
        stableTicks = 0; prevText = ""; stableSince = 0;
        return;
      }

      const msg = ADAPTER.lastMsg();
      if (!msg) return;
      
      const blocks = extractCommands(msg);
      if (!blocks.length) { stableTicks = 0; prevText = ""; stableSince = 0; return; }
      
      const body = blocks[blocks.length - 1].body;
      if (body === prevText) {
        stableTicks++;
      } else {
        stableTicks = 0;
        stableSince = Date.now();
      }
      prevText = body;
      if (stableTicks < STABLE_TICKS || Date.now() - stableSince < STABLE_MS) return;
      
      const h = hash(body);
      const jobs = isJobsCommand(body);
      const sameMsg = (msg === lastCmdEl && body === lastCmdBody);

      // v18.3: jobs-команды повторяются с тем же текстом (например,
      // "jobs wait cmd_xxx" несколько раз подряд). Гард lastHash здесь
      // нельзя применять: новое DOM-сообщение с тем же телом — это новый
      // запрос к серверу. От повторной отправки того же сообщения каждые
      // 700 мс защищает sameMsg.
      if (jobs) {
        if (sameMsg) return;
        console.log("[bridge-ext] jobs: новое сообщение — отправляю повторно");
      } else {
        if (h === lastHash) return;
        const prevTs = recentCmds.get(body);
        if (sameMsg || (prevTs && Date.now() - prevTs < COOLDOWN_MS)) return;
      }

      lastHash = h;
      lastCmdEl = msg; lastCmdBody = body;
      dispatchCmd(body, h);
    }, 700);

    const seenEvents = new Set();

    function handleEvent(ev) {
      if (window.__BRIDGE_DISABLED__ || (ev.adapter && ev.adapter !== ADAPTER.name)) return;
      const RESULT_KINDS = ["exec_done", "all_done", "file_done", "rejected"];
      if (RESULT_KINDS.includes(ev.kind) && !ev.adapter) return;
      if (seenEvents.has(ev.id)) return;
      seenEvents.add(ev.id);

      if (ev.kind === "bypass_on") { window.__BYPASS_FULL__ = (ev.level === "full"); return; }
      if (ev.kind === "bypass_off") { window.__BYPASS_FULL__ = false; return; }
      
      if (ev.kind === "exec_done") {
        const report = ev.reply_text || `❯ ${ev.raw}\nexit ${ev.exit_code}\n─\n${(ev.output_tail || "").trim()}`;
        const inserted = fillReport(report);
        maybeAutoSend(inserted, report);
      } else if (ev.kind === "all_done") {
        const rows = (ev.results || []).map(r => `@${r.target}: ${r.error || "exit " + r.exit_code}`).join("\n\n");
        fillInput(ADAPTER.input(), `[bridge] ✓ @all завершено:\n${rows}`);
      } else if (ev.kind === "file_done") {
        fillInput(ADAPTER.input(), `[bridge] ✓ файл записан: ${ev.path}`);
      } else if (ev.kind === "rejected") {
        fillInput(ADAPTER.input(), `[bridge] ✗ карточка отклонена`);
      } else if (ev.kind === "killed") {
        fillInput(ADAPTER.input(), "[bridge] ⛔ kill: мост на паузе");
        window.__BYPASS_FULL__ = false;
      }
    }

    chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
      if (msg.type === "busEvent") { handleEvent(msg.event || {}); return; }
      if (msg.type === "settingsApplied") {
        if (!ADAPTER_KEY) return;
        chrome.storage.local.get(ADAPTER_KEY).then((st) => {
          const enabled = st[ADAPTER_KEY] !== false;
          const was = window.__BRIDGE_DISABLED__;
          window.__BRIDGE_DISABLED__ = !enabled;
          if (enabled && was) { try { initBridge(); } catch (e) {} }
        });
        return;
      }
      if (msg.type === "grabLast") {
        if (window.__BRIDGE_DISABLED__) { sendResponse({ ok: false, reason: "адаптер выключен" }); return true; }
        if (busy) { sendResponse({ ok: false, reason: "терминал занят" }); return true; }
        if (ADAPTER.generating && ADAPTER.generating()) {
          sendResponse({ ok: false, reason: "модель ещё генерирует ответ — дождитесь кнопки Send" });
          return true;
        }
        if (ADAPTER.done && !ADAPTER.done()) {
          sendResponse({ ok: false, reason: "ответ ещё не завершён — дождитесь кнопки Send" });
          return true;
        }
        
        const msgs = ADAPTER.allMsgs ? ADAPTER.allMsgs() : [];
        for (let i = msgs.length - 1; i >= 0; i--) {
            const m = msgs[i];
            if (!m) continue;
            const blocks = extractCommands(m);
            if (blocks.length) {
                const body = blocks[blocks.length - 1].body;
                const h = hash(body);
                lastHash = h; lastCmdEl = m; lastCmdBody = body; recentCmds.set(body, Date.now());
                console.log("[bridge-ext] grabLast: отправляю", body.slice(0, 80));
                dispatchCmd(body, h);
                sendResponse({ ok: true, body });
                return true;
            }
        }
        
        sendResponse({ ok: false, reason: "команда не найдена (убедитесь, что блок начинается с @цели)" });
        return true;
      }
    });
  }
}