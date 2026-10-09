const st = document.getElementById("st");
const srvStatus = document.getElementById("srv-status");

async function readToken() {
  try {
    if (chrome.storage && chrome.storage.local)
      return (await chrome.storage.local.get("bridge_token")).bridge_token || "";
  } catch {}
  return "dev-token-1";
}

async function checkServer() {
  const token = await readToken();
  try {
    const r = await fetch("http://127.0.0.1:8765/api/health", {
      headers: { "X-Bridge-Token": token },
      signal: AbortSignal.timeout(3000),   // таймаут 3 сек
    });
    if (!r.ok) { srvStatus.textContent = "ошибка (" + r.status + ")"; srvStatus.style.color = "#c33"; return; }
    const d = await r.json();
    if (d.ready && d.shell_alive) {
      srvStatus.textContent = "✓ работает";
      srvStatus.style.color = "#2a7";
    } else {
      srvStatus.textContent = "запускается…";
      srvStatus.style.color = "#a80";
    }
  } catch (e) {
    srvStatus.textContent = "✗ не отвечает";
    srvStatus.style.color = "#c33";
  }
}

async function loadAll() {
  const s = await chrome.storage.local.get(
    ["bridge_token", "target_device", "ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"]);
  document.getElementById("t").value = s.bridge_token || "";
  document.getElementById("device").value = s.target_device || "";
  document.getElementById("ad-zai").checked = s.ad_zai !== false;
  document.getElementById("ad-gpt").checked = s.ad_gpt !== false;
  document.getElementById("ad-qwen").checked = s.ad_qwen !== false;
  document.getElementById("ad-gemini").checked = s.ad_gemini !== false;
  document.getElementById("ad-deepseek").checked = s.ad_deepseek !== false;
  checkServer();   // проверка статуса при каждом открытии popup
}

// v15: после Apply — послать всем content-скриптам сигнал «перечитай себя».
// Это страховка от гонки, когда storage.onChanged в content.js по какой-то
// причине не доставлен (например, вкладка была в фоне, SW спал). Функция
// best-effort: если вкладки нет — она просто получит 0 получателей.
async function broadcastSettingsApplied() {
  try {
    const tabs = await chrome.tabs.query({
      url: ["https://chat.z.ai/*", "https://chatgpt.com/*", "https://chat.qwen.ai/*",
            "https://gemini.google.com/*", "https://chat.deepseek.com/*"],
    });
    for (const t of tabs) {
      chrome.tabs.sendMessage(t.id, { type: "settingsApplied" }).catch(() => {});
    }
  } catch (e) {
    console.log("[popup] broadcastSettingsApplied:", e.message);
  }
}

// единая точка сохранения: токен + устройство + адаптеры — одним кликом
document.getElementById("s").onclick = async () => {
  const v = document.getElementById("t").value.trim();
  if (!v) { st.textContent = "empty"; return; }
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
  await broadcastSettingsApplied();   // v15: разбудить content-скрипты
  checkServer();   // обновить статус после сохранения
};

document.getElementById("t-toggle").onclick = () => {
  const t = document.getElementById("t");
  t.type = t.type === "password" ? "text" : "password";
};

loadAll();