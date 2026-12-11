// v21: авто-токен из /api/boot и восстановление после 403.
console.log("[popup] v21");

const st = document.getElementById("st");
const srvStatus = document.getElementById("srv-status");

const i18n = {
  en: {
    "server-status": "Server status:",
    "token-label": "Bridge token:",
    "device-label": "Target device:",
    "device-hint": "LLM commands will be directed to the selected device.",
    "adapters-label": "Adapters:",
    "adapters-hint": "Disabled adapter is not active on its website.",
    "btn-apply": "Apply",
    "btn-grab": "Grab command",
    "grab-hint": "Works on the <b>active tab</b> of the chat. Ignores deduplication — allows re-grabbing without F5.",
    "msg-checking": "checking…",
    "msg-starting": "starting…",
    "msg-ok": "✓ working",
    "msg-err": "✗ not responding",
    "msg-err-http": "error ({s})",
    "msg-token-req": "token required",
    "msg-clip-empty": "clipboard empty",
    "msg-grab-ok": "✓ sent: ",
    "msg-grab-err": "✗ "
  },
  ru: {
    "server-status": "Статус сервера:",
    "token-label": "Bridge токен:",
    "device-label": "Устройство:",
    "device-hint": "Команды LLM будут направляться на выбранное устройство.",
    "adapters-label": "Адаптеры:",
    "adapters-hint": "Выключенный адаптер не активен на своём сайте.",
    "btn-apply": "Применить",
    "btn-grab": "Подхватить команду",
    "grab-hint": "Работает на <b>активной вкладке</b> чата. Игнорирует дедуп — можно переиграть подхват без F5.",
    "msg-checking": "проверяю…",
    "msg-starting": "запускается…",
    "msg-ok": "✓ работает",
    "msg-err": "✗ не отвечает",
    "msg-err-http": "ошибка ({s})",
    "msg-token-req": "введи токен",
    "msg-clip-empty": "буфер пуст",
    "msg-grab-ok": "✓ отправлено: ",
    "msg-grab-err": "✗ "
  },
  zh: {
    "server-status": "服务器状态:",
    "token-label": "Bridge 令牌:",
    "device-label": "目标设备:",
    "device-hint": "LLM 命令将发送到选定的设备。",
    "adapters-label": "适配器:",
    "adapters-hint": "禁用的适配器在其网站上不活跃。",
    "btn-apply": "应用",
    "btn-grab": "抓取命令",
    "grab-hint": "作用于聊天的 <b>活动标签页</b>。忽略去重 —— 无需刷新页面即可重新抓取。",
    "msg-checking": "检查中…",
    "msg-starting": "启动中…",
    "msg-ok": "✓ 正常工作",
    "msg-err": "✗ 无响应",
    "msg-err-http": "错误 ({s})",
    "msg-token-req": "需要令牌",
    "msg-clip-empty": "剪贴板为空",
    "msg-grab-ok": "✓ 已发送: ",
    "msg-grab-err": "✗ "
  }
};

let currentLang = "en";
function t(key) {
  return (i18n[currentLang] && i18n[currentLang][key]) || i18n["en"][key] || key;
}

function applyLanguage() {
  document.documentElement.lang = currentLang;
  document.getElementById("lang-select").value = currentLang;

  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.innerHTML = t(el.getAttribute("data-i18n"));
  });

  checkServer();
}

const BRIDGE = "http://127.0.0.1:8765";

async function bootToken() {
  try {
    const r = await fetch(BRIDGE + "/api/boot", {
      headers: { "X-Bridge-Extension-Id": chrome.runtime.id },
      signal: AbortSignal.timeout(3000),
    });
    if (!r.ok) return "";
    const d = await r.json().catch(() => ({}));
    if (!d.token) return "";
    await chrome.storage.local.set({ bridge_token: d.token });
    const input = document.getElementById("t");
    if (input) input.value = d.token;
    return d.token;
  } catch {}
  return "";
}

async function readToken() {
  try {
    if (chrome.storage && chrome.storage.local) {
      const token = (await chrome.storage.local.get("bridge_token")).bridge_token || "";
      if (token) return token;
    }
  } catch {}
  return bootToken();
}

async function health(token) {
  return fetch(BRIDGE + "/api/health", {
    headers: { "X-Bridge-Token": token },
    signal: AbortSignal.timeout(3000),
  });
}

async function checkServer() {
  const srvStatus = document.getElementById("srv-status");
  srvStatus.textContent = t("msg-checking");
  srvStatus.style.color = "#999";

  try {
    let token = await readToken();
    let r = await health(token);

    // Токен устарел (например, сервер пересоздал token.secret):
    // забираем актуальный из /api/boot. Старый токен не удаляем до успеха:
    // 403 может быть вызван проверкой ID расширения, а не самим токеном.
    if (r.status === 403) {
      token = await bootToken();
      if (token) r = await health(token);
    }

    if (!r.ok) { 
      srvStatus.textContent = t("msg-err-http").replace("{s}", r.status); 
      srvStatus.style.color = "#c33"; 
      return; 
    }
    const d = await r.json();
    if (d.ready && d.shell_alive) {
      srvStatus.textContent = t("msg-ok");
      srvStatus.style.color = "#2a7";
    } else {
      srvStatus.textContent = t("msg-starting");
      srvStatus.style.color = "#a80";
    }
  } catch (e) {
    srvStatus.textContent = t("msg-err");
    srvStatus.style.color = "#c33";
  }
}

async function loadAll() {
  const s = await chrome.storage.local.get([
    "bridge_token", "target_device", "bridge_lang",
    "ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"
  ]);
  
  document.getElementById("t").value = s.bridge_token || await bootToken();
  document.getElementById("device").value = s.target_device || "";
  document.getElementById("ad-zai").checked = s.ad_zai !== false;
  document.getElementById("ad-gpt").checked = s.ad_gpt !== false;
  document.getElementById("ad-qwen").checked = s.ad_qwen !== false;
  document.getElementById("ad-gemini").checked = s.ad_gemini !== false;
  document.getElementById("ad-deepseek").checked = s.ad_deepseek !== false;

  currentLang = s.bridge_lang || "en";
  applyLanguage();
}

async function broadcastSettingsApplied() {
  try {
    const tabs = await chrome.tabs.query({
      url: ["https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
            "https://gemini.google.com/*", "https://chat.deepseek.com/*"],
    });
    for (const t of tabs) {
      chrome.tabs.sendMessage(t.id, { type: "settingsApplied" }).catch(() => {});
    }
  } catch (e) {}
}

document.getElementById("s").onclick = async () => {
  let v = document.getElementById("t").value.trim();
  if (!v) v = await bootToken();
  if (!v) { st.textContent = t("msg-token-req"); return; }
  document.getElementById("t").value = v;
  const device = document.getElementById("device").value.trim();
  
  await chrome.storage.local.set({
    bridge_token: v,
    target_device: device,
    ad_zai: document.getElementById("ad-zai").checked,
    ad_gpt: document.getElementById("ad-gpt").checked,
    ad_qwen: document.getElementById("ad-qwen").checked,
    ad_gemini: document.getElementById("ad-gemini").checked,
    ad_deepseek: document.getElementById("ad-deepseek").checked,
  });
  
  st.textContent = "OK";
  setTimeout(() => { st.textContent = ""; }, 2000);
  await broadcastSettingsApplied();
  checkServer();
};

document.getElementById("t-toggle").onclick = () => {
  const t = document.getElementById("t");
  t.type = t.type === "password" ? "text" : "password";
};

document.getElementById("lang-select").onchange = (e) => {
  currentLang = e.target.value;
  chrome.storage.local.set({ bridge_lang: currentLang });
  applyLanguage();
};

const grabBtn = document.getElementById("grab-last");
const grabLabel = document.getElementById("grab-label");
const grabStatus = document.getElementById("grab-status");

async function doGrab() {
  if (!grabStatus || !grabBtn) return;
  grabStatus.textContent = "…";
  grabStatus.className = "";
  grabBtn.disabled = true;
  try {
    const r = await chrome.runtime.sendMessage({ type: "grabLast" })
      .catch((e) => ({ ok: false, reason: e.message }));
    if (r && r.ok) {
      grabStatus.textContent = t("msg-grab-ok") + (r.body || "");
      grabStatus.className = "ok";
    } else {
      grabStatus.textContent = t("msg-grab-err") + ((r && r.reason) || "not found");
      grabStatus.className = "err";
    }
  } finally {
    grabBtn.disabled = false;
    setTimeout(() => { grabStatus.textContent = ""; grabStatus.className = ""; }, 8000);
  }
}

if (grabBtn) grabBtn.onclick = doGrab;
if (grabLabel) grabLabel.onclick = doGrab;

loadAll();