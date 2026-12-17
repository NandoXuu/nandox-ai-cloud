const $ = (id) => document.getElementById(id);
const store = (k, v) => v === undefined ? localStorage.getItem(k) : localStorage.setItem(k, v);
const state = {
  limit: 60, name: "Minha chave", expiry: "never", permissions: "chat", key: null,
  model: { web: true, ...JSON.parse(store("ndx_model") || '{"system_prompt":"","params":{}}') },
};
const PARAMS = [
  ["temperature", "Temperatura", "0.7"], ["top_p", "Top-p", "0.9"], ["top_k", "Top-k", "40"],
  ["min_p", "Min-p", "0.05"], ["typical_p", "Typical-p", "1"], ["repeat_penalty", "Penalidade de repetição", "1.1"],
  ["repeat_last_n", "Janela de repetição", "64"], ["presence_penalty", "Penalidade de presença", "0"],
  ["frequency_penalty", "Penalidade de frequência", "0"], ["max_tokens", "Máx. de tokens", "512"],
  ["seed", "Seed (-1 = aleatória)", "-1"], ["mirostat", "Mirostat (0, 1 ou 2)", "0"],
  ["mirostat_tau", "Mirostat tau", "5"], ["mirostat_eta", "Mirostat eta", "0.1"],
];
let modalMode = "";

function toast(message) {
  const el = $("toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), 2800);
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", "X-Admin-Token": store("ndx_admin") || "" };
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Erro ${res.status}`);
  return data;
}

function openModal(mode) {
  modalMode = mode;
  const content = $("modalContent");
  $("modalSave").textContent = "Salvar alterações";
  if (mode === "config") {
    $("modalTitle").textContent = "Configurações da API";
    $("modalDescription").textContent = "Personalize o acesso da sua chave.";
    content.innerHTML = `
      <div class="field"><label for="keyName">Nome da chave</label><input id="keyName" maxlength="40"></div>
      <div class="field"><label for="keyExpiry">Expiração</label><select id="keyExpiry"><option value="never">Nunca</option><option value="1d">1 dia</option><option value="7d">7 dias</option><option value="30d">30 dias</option></select></div>
      <div class="field"><label for="keyPermission">Permissões</label><select id="keyPermission"><option value="chat">Chat / geração de texto</option><option value="read">Somente leitura</option></select></div>`;
    $("keyName").value = state.name;
    $("keyExpiry").value = state.expiry;
    $("keyPermission").value = state.permissions;
  } else if (mode === "limit") {
    $("modalTitle").textContent = "Limite de requisições";
    $("modalDescription").textContent = "Defina quantas chamadas a chave pode fazer por minuto.";
    content.innerHTML = `<div class="field"><label for="requestLimit">Chamadas por minuto</label><input id="requestLimit" type="number" min="1" max="10000"></div>`;
    $("requestLimit").value = state.limit;
  } else if (mode === "model") {
    $("modalTitle").textContent = "Modelo e parâmetros";
    $("modalDescription").textContent = "Valores padrão aplicados quando a requisição não os envia. Deixe vazio para usar o padrão do modelo.";
    const fields = PARAMS.map(([k, label, ph]) =>
      `<div class="field"><label for="p_${k}">${label}</label><input id="p_${k}" type="number" step="any" placeholder="${ph}"></div>`).join("");
    content.innerHTML = `
      <div class="field"><label for="coderPrompt">Prompt incluso do Coder (model="coder")</label><textarea id="coderPrompt" readonly>Carregando…</textarea></div>
      <div class="field"><label for="systemPrompt">Seu prompt personalizado</label><textarea id="systemPrompt" placeholder="Ex.: use TypeScript, siga o estilo do meu projeto."></textarea><small>No modo coder é somado ao prompt incluso. Com model="qwen" é o único prompt.</small></div>
      <div class="field"><label for="webSearch">Pesquisa na web (modo coder)</label><select id="webSearch"><option value="on">Ligada</option><option value="off">Desligada</option></select></div>
      <div class="field-row">${fields}</div>
      <div class="field"><label for="p_stop">Sequências de parada</label><input id="p_stop" placeholder="separe por vírgula"><small>Até 4 sequências.</small></div>`;
    $("systemPrompt").value = state.model.system_prompt || "";
    $("webSearch").value = state.model.web ? "on" : "off";
    api("/admin/defaults").then((d) => { $("coderPrompt").value = d.coder_prompt; })
      .catch(() => { $("coderPrompt").value = "Disponível após entrar como administrador."; });
    for (const [k] of PARAMS) $("p_" + k).value = state.model.params[k] ?? "";
    $("p_stop").value = (state.model.params.stop || []).join(",");
  } else {
    $("modalTitle").textContent = "Acesso de administrador";
    $("modalDescription").textContent = "Informe o ADMIN_TOKEN definido nos secrets do repositório.";
    content.innerHTML = `<div class="field"><label for="adminToken">Token de administrador</label><input id="adminToken" type="password" autocomplete="off"></div>`;
    $("modalSave").textContent = "Entrar";
  }
  $("modalBackdrop").classList.remove("hidden");
}
function closeModal() { $("modalBackdrop").classList.add("hidden"); }

function modelSummary() {
  const n = Object.keys(state.model.params).length + (state.model.system_prompt ? 1 : 0);
  $("modelSummary").textContent = n ? `${n} valores personalizados` : "Prompt do sistema, temperatura, top-p e mais";
}

async function pushModel() {
  await api("/admin/defaults", { method: "PUT", body: JSON.stringify(state.model) });
}

async function generateKey() {
  const data = await api("/admin/keys", {
    method: "POST",
    body: JSON.stringify({ name: state.name, expiry: state.expiry, permissions: state.permissions, limit: state.limit }),
  });
  state.key = data.key;
  $("apiKeyText").textContent = state.key;
  $("baseUrl").textContent = `base_url: ${location.origin}/v1`;
  $("keyResult").classList.remove("hidden");
  $("generateBtn").querySelector("span").textContent = "Gerar Nova Chave";
  toast("Chave gerada.");
}

async function withAdmin(action) {
  try { await action(); }
  catch (e) {
    if (/administrador/.test(e.message)) { store("ndx_admin", ""); openModal("login"); pending = action; }
    else toast(e.message);
  }
}
let pending = null;

$("configBtn").addEventListener("click", () => openModal("config"));
$("limitBtn").addEventListener("click", () => openModal("limit"));
$("modelBtn").addEventListener("click", () => openModal("model"));
$("settingsBtn").addEventListener("click", () => openModal("config"));
$("modalClose").addEventListener("click", closeModal);
$("modalBackdrop").addEventListener("click", (e) => { if (e.target === $("modalBackdrop")) closeModal(); });

$("modalSave").addEventListener("click", async () => {
  if (modalMode === "config") {
    state.name = $("keyName").value.trim() || "Minha chave";
    state.expiry = $("keyExpiry").value;
    state.permissions = $("keyPermission").value;
    toast("Configurações salvas.");
  } else if (modalMode === "limit") {
    const value = Number($("requestLimit").value);
    if (!Number.isFinite(value) || value < 1 || value > 10000) { toast("Informe um limite entre 1 e 10.000."); return; }
    state.limit = Math.floor(value);
    $("limitSummary").textContent = `${state.limit} chamadas por minuto`;
    toast("Limite atualizado.");
  } else if (modalMode === "model") {
    const params = {};
    for (const [k] of PARAMS) { const v = $("p_" + k).value.trim(); if (v !== "") params[k] = Number(v); }
    const stop = $("p_stop").value.split(",").map((s) => s.trim()).filter(Boolean);
    if (stop.length) params.stop = stop.slice(0, 4);
    state.model = { system_prompt: $("systemPrompt").value.trim(), params, web: $("webSearch").value === "on" };
    store("ndx_model", JSON.stringify(state.model));
    modelSummary();
    closeModal();
    withAdmin(async () => { await pushModel(); toast("Parâmetros aplicados ao servidor."); });
    return;
  } else {
    store("ndx_admin", $("adminToken").value.trim());
    closeModal();
    if (pending) { const action = pending; pending = null; withAdmin(action); }
    return;
  }
  closeModal();
});

$("generateBtn").addEventListener("click", () => withAdmin(async () => { await pushModel(); await generateKey(); }));

async function copy(text, done) {
  try { await navigator.clipboard.writeText(text); toast(done); }
  catch { toast("Não foi possível copiar automaticamente."); }
}
$("copyBtn").addEventListener("click", () => state.key && copy(state.key, "Chave copiada."));
$("snippetBtn").addEventListener("click", () => state.key && copy(
`from openai import OpenAI

client = OpenAI(base_url="${location.origin}/v1", api_key="${state.key}")
resp = client.chat.completions.create(
    model="coder",
    messages=[{"role": "user", "content": "Como configuro timeout no httpx?"}],
    stream=True,
)
for part in resp:
    print(part.choices[0].delta.content or "", end="")`, "Exemplo copiado."));

document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

async function refreshStatus() {
  const el = $("statusText");
  try {
    const s = await (await fetch("/api/status")).json();
    if (!s.online) { el.textContent = "Carregando modelo"; return; }
    const left = s.seconds_left;
    el.textContent = left ? `Online · ${Math.floor(left / 3600)}h${String(Math.floor(left % 3600 / 60)).padStart(2, "0")} restantes` : "Online";
  } catch { el.textContent = "Offline"; }
}
modelSummary();
refreshStatus();
setInterval(refreshStatus, 30000);
if (store("ndx_admin")) withAdmin(pushModel);
