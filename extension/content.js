/* v17.8:
   1. ChatGPT: lastMsg() получил fallbacks на div.group и .markdown.
   2. ChatGPT: blocks() теперь ищет не только pre/code, но и div с классом 
      whitespace-pre (Plain text-блоки ChatGPT).
   3. Динамическая обработка TEXTAREA в fillInput (v17.7). */
console.log("[bridge-ext] content v17.8", location.hostname);

const ADAPTERS = {
  "chat.z.ai": {
    name: "zai",
    lastMsg: () => [...document.querySelectorAll(".chat-assistant")].pop() || null,
    generating: () => !!document.querySelector("button.rounded-full span.size-3.rounded-xs"),	
    blocks: (el) => {
      const legacy = [...el.querySelectorAll("code")]
        .filter((c) => !c.classList.contains("codespan"))
        .map((c) => (c.textContent || "").trim());
      const codemirror = [...el.querySelectorAll(".cm-content")]
        .map((content) => [...content.querySelectorAll(".cm-line")]
          .map((ln) => ln.textContent || "")
          .join("\n")
          .trim());
      return [...legacy, ...codemirror].filter(Boolean);
    },
    input: () => document.querySelector("#chat-input") || document.querySelector("textarea"),
    kind: "textarea",
    send: () => {
      const ta = document.querySelector("#chat-input") || document.querySelector("textarea");
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "chatgpt.com": {
    name: "gpt",
    lastMsg: () => {
      // 1. Стандартные контейнеры
      let els = [...document.querySelectorAll('[data-message-author-role="assistant"]')];
      if (els.length) return els.pop();
      
      els = [...document.querySelectorAll('article[data-testid^="conversation-turn-"]')];
      if (els.length) return els.pop();

      els = [...document.querySelectorAll('div[data-testid^="conversation-turn-"]')];
      if (els.length) return els.pop();
      
      // 2. Группы сообщений (новая вёрстка ChatGPT)
      els = [...document.querySelectorAll('.group, .markdown')];
      if (els.length) return els.pop();
      
      // 3. Якорный метод: ищем код-блок и поднимаемся вверх
      const codeBlocks = [...document.querySelectorAll('[data-code-block="true"], pre, .whitespace-pre')];
      if (codeBlocks.length) {
          const lastBlock = codeBlocks.pop();
          return lastBlock.closest('article, [data-testid^="conversation-turn-"], [data-message-author-role], .markdown, .group') || lastBlock.parentElement;
      }

      return null;
    },
    blocks: (el) => {
      // 1. data-code-block
      const dataBlocks = [...el.querySelectorAll('[data-code-block="true"] pre')]
        .map((p) => (p.textContent || "").trim())
        .filter(Boolean);
      if (dataBlocks.length) return dataBlocks;

      // 2. CodeMirror
      const cm = [...el.querySelectorAll(".cm-content")]
        .map((c) => (c.textContent || "").trim())
        .filter(Boolean);
      if (cm.length) return cm;

      // 3. Обычный pre code
      const preCode = [...el.querySelectorAll("pre code")]
        .map((c) => (c.textContent || "").trim())
        .filter(Boolean);
      if (preCode.length) return preCode;

      // 4. Просто pre
      const pre = [...el.querySelectorAll("pre")]
        .map((p) => (p.textContent || "").trim())
        .filter(Boolean);
      if (pre.length) return pre;

      // 5. Plain text (ChatGPT теперь рендерит простой текст как div с whitespace-pre)
      const plainText = [...el.querySelectorAll('div[class*="whitespace-pre"]')]
        .map((d) => (d.textContent || "").trim())
        .filter(Boolean);
      if (plainText.length) return plainText;

      // 6. Просто code
      return [...el.querySelectorAll("code")].map((c) => (c.textContent || "").trim()).filter(Boolean);
    },
    input: () => 
      document.querySelector("#prompt-textarea") || 
      document.querySelector('div[contenteditable="true"]') || 
      document.querySelector('textarea[data-id="root"]') ||
      document.querySelector('textarea'),
    kind: "contenteditable",
    send: () => {
      const btn = document.querySelector('[data-testid="send-button"]') ||
                  document.querySelector('button[aria-label="Send prompt"]') ||
                  document.querySelector('button[aria-label="Send message"]') ||
                  document.querySelector('button[aria-label="Отправить"]') ||
                  document.querySelector('button[aria-label="Отправить сообщение"]');
      if (btn && !btn.disabled) { btn.click(); return true; }
      
      const ta = document.querySelector("#prompt-textarea") || document.querySelector('div[contenteditable="true"]');
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "chat.qwen.ai": {
    name: "qwen",
    lastMsg: () => [...document.querySelectorAll(".qwen-chat-message-assistant")].pop() || null,
    blocks: (el) => {
      const out = [];
      el.querySelectorAll(".monaco-editor").forEach((m) => {
        const body = [...m.querySelectorAll(".view-line")]
          .map((l) => l.innerText)
          .join("\n")
          .replace(/\u00A0/g, " ")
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
    input: () => 
      document.querySelector("textarea[class*='message-input']") || 
      document.querySelector('div[contenteditable="true"]') ||
      document.querySelector('.ProseMirror') ||
      document.querySelector("textarea"),
    kind: "textarea",
    send: () => {
      const ta = document.querySelector("textarea[class*='message-input']") || document.querySelector('div[contenteditable="true"]') || document.querySelector("textarea");
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "gemini.google.com": {
    name: "gemini",
    lastMsg: () => [...document.querySelectorAll("model-response, response-container")].pop() || null,
    blocks: (el) => {
      const pick = (nodes) => [...nodes].map((n) => (n.textContent || "").trim()).filter(Boolean);
      let out = pick(el.querySelectorAll('[data-test-id="code-content"]'));
      if (!out.length) out = pick(el.querySelectorAll("code-block"));
      if (!out.length) {
        out = pick([...el.querySelectorAll("code")].filter((c) => !/codespan/i.test(c.className)));
      }
      return out;
    },
    input: () => document.querySelector("rich-textarea .ql-editor") ||
                 document.querySelector("rich-textarea [contenteditable='true']") ||
                 document.querySelector('[contenteditable="true"]'),
    kind: "contenteditable",
    send: () => {
      const ed = document.querySelector("rich-textarea .ql-editor") ||
                 document.querySelector('[contenteditable="true"]');
      if (!ed) return false;
      ed.focus();
      ed.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "chat.deepseek.com": {
    name: "deepseek",
    lastMsg: () => [...document.querySelectorAll(".ds-markdown.ds-assistant-message-main-content")].pop() || null,
    blocks: (el) => [...el.querySelectorAll("pre")]
      .map((p) => (p.textContent || "").trim())
      .filter(Boolean),
    input: () => document.querySelector("textarea#chat-input") || document.querySelector("textarea"),
    kind: "textarea",
    send: () => {
      const ta = document.querySelector("textarea#chat-input") || document.querySelector("textarea");
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },  
};

const HOST = location.hostname.replace(/^www\./, "");
const ADAPTER = ADAPTERS[HOST];

const ADAPTER_KEY = {
  "chat.z.ai": "ad_zai", "chatgpt.com": "ad_gpt",
  "chat.qwen.ai": "ad_qwen", "gemini.google.com": "ad_gemini",
  "chat.deepseek.com": "ad_deepseek"
}[HOST];

if (!ADAPTER) { console.warn("[bridge-ext] домен без адаптера:", HOST); }
else {
  chrome.storage.local.get(["ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"]).then((st) => {
    if (ADAPTER_KEY && st[ADAPTER_KEY] === false) {
      console.log("[bridge-ext] адаптер выключен в popup — content не активен");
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
      if (now === false) {
        window.__BRIDGE_DISABLED__ = true;
        console.log("[bridge-ext] адаптер выключен в popup — content останавливается");
      } else if (now === true || now === undefined) {
        window.__BRIDGE_DISABLED__ = false;
        if (was) {
          console.log("[bridge-ext] адаптер включён в popup — content возобновляется");
          try { initBridge(); } catch (e) { console.log("[bridge-ext] initBridge re-entry:", e); }
        }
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
      });
    }

    async function syncBypassLevel() {
      if (!ctxAlive() || !BRIDGE_TOKEN) return;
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
      } catch (e) {
        console.warn("[bridge-ext] sync err:", e.message);
      }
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
          const ok = document.execCommand("selectAll", false, null)
                  && document.execCommand("insertText", false, text);
          el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text, inputType: "insertText" }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
          el.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true }));
          if (!ok) {
            console.warn("[bridge-ext] вставка не взята редактором — отчёт в консоли:\n" + text);
            return false;
          }
        }
        return true;
      } catch (e) {
        console.warn("[bridge-ext] fillInput error:", e.message);
        return false;
      }
    }

    let lastReportText = "", lastReportTs = 0;

    function fillReport(text) {
      if (text === lastReportText && Date.now() - lastReportTs < 10000) return true;
      const ok = fillInput(ADAPTER.input(), text);
      if (ok) { lastReportText = text; lastReportTs = Date.now(); }
      return ok;
    }

    function autoSend() {
      return ADAPTER.send();
    }

    function maybeAutoSend(inserted, text) {
      if (!window.__BYPASS_FULL__) return;
      if (!inserted) {
        console.log("[bridge-ext] FULL: текст не вставлен — автоотправка пропущена");
        return;
      }
      console.log("[bridge-ext] FULL: авто-отправка через 20с");
      setTimeout(() => {
        if (!window.__BYPASS_FULL__) { console.log("[bridge-ext] FULL выключен — отмена"); return; }
        if (window.__BRIDGE_DISABLED__) { console.log("[bridge-ext] адаптер выключен — отмена автоотправки"); return; }
        if (autoSend()) console.log("[bridge-ext] FULL: авто-отправка выполнена");
        else console.warn("[bridge-ext] авто-отправка не удалась — отправь Enter вручную");
      }, 20000);
    }

    function selectorsOk() {
      return !!ADAPTER.input();
    }

    setInterval(() => {
      if (!ctxAlive()) return;
      if (window.__BRIDGE_DISABLED__) return;
      chrome.runtime.sendMessage({ type: "heartbeat", payload: {
        adapter: ADAPTER.name, selectors_ok: selectorsOk(), url: location.href } });
    }, 20000);

    function hasDecorativeOutsideQuotes(s) {
      let q = null;
      for (let i = 0; i < s.length; i++) {
        const ch = s[i];
        if (q) {
          if (ch === q) q = null;
          continue;
        }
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
        if (body.startsWith("@file ")) continue;
        if (/^@[a-z0-9_]+\(/i.test(body)) continue;
        if (hasDecorativeOutsideQuotes(body)) continue;
        if (/;\s*$/.test(body)) continue;
        if (body.length > 8000) continue;
        out.push({ kind: "cmd", body });
      }

      if (!out.length && !blocks.length) {
        const text = msgEl.innerText || "";
        if (/^\s*@[a-z0-9_]+\s/m.test(text)) {
          console.log("[bridge-ext] @команда найдена в ТЕКСТЕ, но не в код-блоке — пропускаю (только код-блоки)");
        }
      }
      return out;
    }

    function isJobsCommand(body) {
      return /^@?[a-z0-9_]*\s*jobs\s+(status|wait|type|kill)\s+cmd_[a-f0-9]{10}/i.test(body || "");
    }

    let lastHash = "", prevText = "", stableTicks = 0, busy = false;

    const STABLE_TICKS = 2;
    const COOLDOWN_MS = 30000;
    const recentCmds = new Map();
    let lastCmdEl = null, lastCmdBody = "";

    async function dispatchCmd(body, msgHash, retry = 0) {
      if (window.__BRIDGE_DISABLED__) {
        console.log("[bridge-ext] dispatchCmd: адаптер выключен — пропуск");
        return;
      }
      busy = true;
      recentCmds.set(body, Date.now());
      try {
        let wait = 0;
        while (!BRIDGE_TOKEN && wait < 15000 && ctxAlive()) {
          await new Promise((x) => setTimeout(x, 500)); wait += 500;
        }
        if (!ctxAlive()) return;
        if (window.__BRIDGE_DISABLED__) return;
        let res = null;
        try {
          res = await chrome.runtime.sendMessage({
            type: "extCommand", exec: true,
            payload: { raw: body, msg_hash: msgHash, url: location.href, adapter: ADAPTER.name, wait_seconds: 60 },
          });
        } catch (e) {
          console.error("[bridge-ext] SW недоступен:", e.message);
          if (/Receiving end does not exist/i.test(e.message || "")) {
            lastHash = "";
            recentCmds.delete(body); lastCmdEl = null;
            fillInput(ADAPTER.input(), "[bridge] ✗ SW не ответил: " + e.message);
          } else {
            console.warn("[bridge-ext] ответ потерян, повтор не делаю");
          }
          return;
        }
        if (!res) {
          console.warn("[bridge-ext] SW вернул пусто — повтор не делаю, жду событие");
          return;
        }
        if (res.duplicate) {
          retry = (retry || 0) + 1;
          if (retry <= 3) {
            console.log("[bridge-ext] дубль — осознанный повтор #" + retry);
            return await dispatchCmd(body, msgHash + "|r" + retry, retry);
          }
          console.warn("[bridge-ext] повторы исчерпаны");
          return;
        }
        console.log("[bridge-ext] ответ:", res);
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
      if (busy || !ADAPTER) return;
      if (window.__BRIDGE_DISABLED__) return;
      if (ADAPTER.generating && ADAPTER.generating()) { stableTicks = 0; return; }
      
      const msg = ADAPTER.lastMsg();
      if (!msg) {
          if (!window.__warned_lastMsg) {
              console.warn("[bridge-ext] lastMsg = null! DOM не найден. Проверьте селекторы.");
              window.__warned_lastMsg = true;
          }
          return;
      }
      window.__warned_lastMsg = false;

      const blocks = extractCommands(msg);
      if (!blocks.length) {
          stableTicks = 0;
          prevText = "";
          return;
      }
      
      const body = blocks[blocks.length - 1].body;
      
      stableTicks = (body === prevText) ? stableTicks + 1 : 0;
      prevText = body;
      
      if (stableTicks < STABLE_TICKS) return;
      
      const h = hash(body);
      if (h === lastHash) return;
      lastHash = h;

      const jobs = isJobsCommand(body);
      const prevTs = recentCmds.get(body);
      const sameMsg = (msg === lastCmdEl && body === lastCmdBody);
      if (!jobs && (sameMsg || (prevTs && Date.now() - prevTs < COOLDOWN_MS))) {
        console.log("[bridge-ext] блок уже отработан — пропуск (" +
                    (sameMsg ? "то же сообщение" : "окно " + (COOLDOWN_MS / 1000) + "с") + ")");
        return;
      }
      if (jobs) console.log("[bridge-ext] jobs-команда — дедуп пропущен");
      lastCmdEl = msg; lastCmdBody = body;
      dispatchCmd(body, h);
    }, 700);

    /* ---- PUSH ---- */
    const seenEvents = new Set();

    function handleEvent(ev) {
      if (window.__BRIDGE_DISABLED__) {
        console.log("[bridge-ext] handleEvent: адаптер выключен — skip", ev.kind, ev.id);
        return;
      }
      console.log("[bridge-ext] handleEvent вызван:", ev.kind, "id:", ev.id, "adapter:", ev.adapter, "| мой адаптер:", ADAPTER.name);
      if (ev.adapter && ev.adapter !== ADAPTER.name) {
        console.log("[bridge-ext] → чужой адаптер, молчим");
        return;
      }
      const RESULT_KINDS = ["exec_done", "all_done", "file_done", "rejected"];
      if (RESULT_KINDS.includes(ev.kind) && !ev.adapter) {
        console.log("[bridge-ext] → результат без adapter (не из чата), молчим:", ev.kind);
        return;
      }
      if (seenEvents.has(ev.id)) { console.log("[bridge-ext] → дубль по seenEvents, skip"); return; }
      seenEvents.add(ev.id);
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
        const cmdShort = (ev.raw || "").replace(/^@[a-z0-9_]+\s+/i, "").replace(/\s+/g, " ").slice(0, 80);
        const report = ev.reply_text ||
          `❯ ${cmdShort}\n` +
          `exit ${ev.exit_code}\n─\n${(ev.output_tail || "(нет вывода)").trim()}`;
        const inserted = fillReport(report);
        console.log("[bridge-ext] exec_done обработан: inserted =", inserted, "| BYPASS_FULL =", window.__BYPASS_FULL__);
        maybeAutoSend(inserted, report);
      } else if (ev.kind === "all_done") {
        const rows = (ev.results || []).map(r => {
          const head = `@${r.target}: ${r.error ? "ERR " + r.error : "exit " + r.exit_code}`;
          return r.tail ? `${head}\n─\n${r.tail}` : head;
        }).join("\n\n");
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

    chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
      if (msg.type === "busEvent") {
        const ev = msg.event || {};
        console.log("[bridge-ext] onMessage получил: busEvent", ev.kind, ev.id);
        handleEvent(ev);
        return;
      }
      if (msg.type === "settingsApplied") {
        if (!ADAPTER_KEY) return;
        chrome.storage.local.get(ADAPTER_KEY).then((st) => {
          const enabled = st[ADAPTER_KEY] !== false;
          const was = window.__BRIDGE_DISABLED__;
          window.__BRIDGE_DISABLED__ = !enabled;
          if (was !== window.__BRIDGE_DISABLED__) {
            console.log("[bridge-ext] settingsApplied: адаптер", enabled ? "включён" : "выключен");
          }
          if (enabled && was) {
            try { initBridge(); } catch (e) { console.log("[bridge-ext] initBridge re-entry:", e); }
          }
        }).catch(() => {});
        return;
      }
      if (msg.type === "grabLast") {
        if (window.__BRIDGE_DISABLED__) {
          sendResponse({ ok: false, reason: "адаптер выключен в popup" });
          return true;
        }
        try {
          if (busy) {
            sendResponse({ ok: false, reason: "терминал занят другой командой" });
            return true;
          }
          const m = ADAPTER.lastMsg();
          if (!m) {
            sendResponse({ ok: false, reason: "нет сообщений ассистента" });
            return true;
          }
          const blocks = extractCommands(m);
          if (!blocks.length) {
            sendResponse({ ok: false, reason: "в последнем сообщении нет команды в код-блоке" });
            return true;
          }
          const body = blocks[blocks.length - 1].body;
          const h = hash(body);
          lastHash = h;
          lastCmdEl = m; lastCmdBody = body;
          recentCmds.set(body, Date.now());
          console.log("[bridge-ext] grabLast: отправляю", body.slice(0, 80));
          dispatchCmd(body, h);
          sendResponse({ ok: true, body });
        } catch (e) {
          sendResponse({ ok: false, reason: e.message });
        }
        return true;
      }
    });
  } // end if ADAPTER
}