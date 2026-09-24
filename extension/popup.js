const st = document.getElementById("st");

async function readToken() {
  try {
    if (chrome.storage && chrome.storage.local)
      return (await chrome.storage.local.get("bridge_token")).bridge_token || "";
  } catch {}
  return "dev-token-1";
}

async function loadAll() {
  const s = await chrome.storage.local.get(["bridge_token", "ad_zai", "ad_gpt", "ad_qwen", "ad_gemini"]);
  document.getElementById("t").value = s.bridge_token || "";
  document.getElementById("ad-zai").checked = s.ad_zai !== false;
  document.getElementById("ad-gpt").checked = s.ad_gpt !== false;
  document.getElementById("ad-qwen").checked = s.ad_qwen !== false;
  document.getElementById("ad-gemini").checked = s.ad_gemini !== false;
}

document.getElementById("s").onclick = async () => {
  const v = document.getElementById("t").value.trim();
  if (!v) { st.textContent = "empty"; return; }
  await chrome.storage.local.set({ bridge_token: v });
  st.textContent = "OK";
  setTimeout(() => { st.textContent = ""; }, 2000);
};

["ad-zai", "ad-gpt", "ad-qwen", "ad-gemini"].forEach((id) => {
  document.getElementById(id).onchange = async (e) => {
    const key = { "ad-zai": "ad_zai", "ad-gpt": "ad_gpt",
                  "ad-qwen": "ad_qwen", "ad-gemini": "ad_gemini" }[id];
    await chrome.storage.local.set({ [key]: e.target.checked });
  };
});

loadAll();