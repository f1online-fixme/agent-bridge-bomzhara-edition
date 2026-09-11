const st = document.getElementById("st");
async function readToken() {
  try {
    if (chrome.storage && chrome.storage.local)
      return (await chrome.storage.local.get("bridge_token")).bridge_token || "";
  } catch {}
  return "dev-token-1";   // fallback
}
readToken().then((t) => { document.getElementById("t").value = t; });
document.getElementById("s").onclick = async () => {
  const v = document.getElementById("t").value.trim();
  if (!v) { st.textContent = "empty"; return; }
  let saved = false;
  try {
    if (chrome.storage && chrome.storage.local) {
      await chrome.storage.local.set({ bridge_token: v });
      saved = true;
    }
  } catch {}
  st.textContent = saved ? "OK" : "OK (in-memory)";
};