const STORAGE_KEY = "BitPhishder_feedback_items";
const SETTINGS_KEY = "bitphishder_server_settings";

const DEFAULT_SETTINGS = {
  serverUrl: "http://127.0.0.1:8000",
  apiKey: "bitphishder-local-key",
  recipientEmail: ""
};

let LAST_PREDICTION = null;
let LAST_PROVIDER = "Chrome Eklentisi";
let LAST_MAIL_URL = null;

function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.style.color = isError ? "#fca5a5" : "#38bdf8";
  el.textContent = msg;
}

function setServerStatus(msg, isError = false) {
  const el = document.getElementById("serverStatus");
  if (!el) return;
  el.style.color = isError ? "#fca5a5" : "#86efac";
  el.textContent = msg;
}

async function loadServerSettings() {
  const res = await chrome.storage.local.get([SETTINGS_KEY]);
  const raw = res[SETTINGS_KEY] || {};
  const settings = {
    serverUrl: (raw.serverUrl || DEFAULT_SETTINGS.serverUrl).replace(/\/+$/, ""),
    apiKey: raw.apiKey || DEFAULT_SETTINGS.apiKey,
    recipientEmail: (raw.recipientEmail || "").trim()
  };
  document.getElementById("serverUrl").value = settings.serverUrl;
  document.getElementById("apiKey").value = settings.apiKey;
  document.getElementById("recipientEmail").value = settings.recipientEmail;
  return settings;
}

function readServerSettingsInputs() {
  const rawUrl = document.getElementById("serverUrl").value.trim() || DEFAULT_SETTINGS.serverUrl;
  return {
    serverUrl: rawUrl.replace(/\/+$/, ""),
    apiKey: document.getElementById("apiKey").value.trim() || DEFAULT_SETTINGS.apiKey,
    recipientEmail: document.getElementById("recipientEmail").value.trim()
  };
}

async function saveServerSettings() {
  const settings = readServerSettingsInputs();
  await chrome.storage.local.set({ [SETTINGS_KEY]: settings });
  setServerStatus("Kaydedildi");
  showToast("Kurumsal sunucu ayarları kaydedildi.");
  return settings;
}

async function loadModel() {
  return window.BitPhishderML.loadModel();
}

function predictLocal(sender, subject, body, model) {
  return window.BitPhishderML.predictLocal(sender, subject, body, model);
}

function renderResult(res) {
  LAST_PREDICTION = res;
  const box = document.getElementById("result");
  const title = document.getElementById("resultTitle");
  const score = document.getElementById("resultScore");
  const tokensDiv = document.getElementById("topTokens");

  box.style.display = "block";
  box.className = `result-box ${res.isPhishing ? "phishing" : "safe"}`;
  title.textContent = res.isPhishing
    ? `⚠️ Kimlik Avı (Phishing) Riski! [${res.source || "ML"}]`
    : `✅ Güvenli E-posta (Safe) [${res.source || "ML"}]`;

  if (typeof res.margin === "number") {
    score.textContent = `Risk Olasılığı: %${(res.proba * 100).toFixed(1)} (Marj: ${res.margin.toFixed(2)})`;
  } else {
    score.textContent = `Sunucu Risk Skoru: %${(res.proba * 100).toFixed(1)}`;
  }

  tokensDiv.textContent =
    res.topReasons && res.topReasons.length > 0
      ? `Etkili kelimeler: ${res.topReasons.join(", ")}`
      : res.detail || "Belirgin risk anahtar kelimesi bulunamadı.";
}

function getFeedbackList() {
  return new Promise((resolve) => {
    chrome.storage.local.get([STORAGE_KEY], (res) => {
      resolve(Array.isArray(res[STORAGE_KEY]) ? res[STORAGE_KEY] : []);
    });
  });
}

function setFeedbackList(items) {
  return new Promise((resolve) => {
    chrome.storage.local.set({ [STORAGE_KEY]: items }, resolve);
  });
}

async function refreshFeedbackUI() {
  const items = await getFeedbackList();
  const safeCount = items.filter((i) => i.label === 0).length;
  const phishingCount = items.filter((i) => i.label === 1).length;

  document.getElementById("feedbackCount").textContent = `Kayıtlı geri bildirim: ${items.length}`;
  document.getElementById("feedbackBreakdown").textContent =
    `Güvenli: ${safeCount} | Phishing: ${phishingCount}`;
}

async function sendFeedbackToServer(record) {
  try {
    const settings = readServerSettingsInputs();
    const resp = await fetch(`${settings.serverUrl}/api/v1/feedback`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": settings.apiKey
      },
      body: JSON.stringify({
        sender: record.sender,
        subject: record.subject,
        body: record.body,
        label: record.label,
        provider: LAST_PROVIDER || "Chrome Eklentisi",
        recipient: settings.recipientEmail || null,
        model_pred: record.model_pred,
        model_proba: record.model_proba
      })
    });
    return resp.ok;
  } catch (_) {
    return false;
  }
}

async function saveFeedback(label) {
  const sender = document.getElementById("sender").value.trim();
  const subject = document.getElementById("subject").value.trim();
  const body = document.getElementById("body").value.trim();

  if (!sender && !subject && !body) {
    showToast("Önce bir e-posta içeriği girin veya açık mail sekmesinden çekin.", true);
    return;
  }

  const items = await getFeedbackList();
  const fingerprint = `${sender}|${subject}|${body.slice(0, 300)}`;
  const existingIdx = items.findIndex((x) => x.fingerprint === fingerprint);

  const record = {
    id: crypto.randomUUID ? crypto.randomUUID() : String(Date.now()),
    fingerprint,
    sender,
    subject,
    body,
    label,
    label_name: label === 0 ? "safe" : "phishing",
    model_pred: LAST_PREDICTION ? (LAST_PREDICTION.isPhishing ? 1 : 0) : null,
    model_proba: LAST_PREDICTION ? Number(LAST_PREDICTION.proba.toFixed(4)) : null,
    created_at: new Date().toISOString()
  };

  if (existingIdx >= 0) {
    items[existingIdx] = record;
  } else {
    items.push(record);
  }
  await setFeedbackList(items);
  await refreshFeedbackUI();

  const synced = await sendFeedbackToServer(record);
  const labelText = label === 0 ? "Güvenli (Safe)" : "Phishing";
  showToast(
    synced
      ? `${labelText} kaydı yerelde saklandı ve sunucuya gönderildi.`
      : `${labelText} kaydı yerelde saklandı (sunucuya ulaşılamadı).`
  );
}

async function downloadFeedbackJson() {
  const items = await getFeedbackList();
  if (items.length === 0) {
    showToast("İndirilecek kayıtlı geri bildirim bulunmuyor.", true);
    return;
  }

  const exportData = items.map(({ fingerprint, ...rest }) => rest);
  const blob = new Blob([JSON.stringify(exportData, null, 2)], {
    type: "application/json;charset=utf-8"
  });
  const url = URL.createObjectURL(blob);

  const a = document.createElement("a");
  const dateStamp = new Date().toISOString().slice(0, 10);
  const timeStamp = new Date().toISOString().slice(11, 19).replace(/:/g, "-");
  a.href = url;
  a.download = `BitPhishder_feedback_${dateStamp}_${timeStamp}.json`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);

  await setFeedbackList([]);
  await refreshFeedbackUI();
  showToast(`${exportData.length} kayıt indirildi ve liste sıfırlandı.`);
}

async function clearFeedback() {
  await setFeedbackList([]);
  await refreshFeedbackUI();
  showToast("Tüm geri bildirim kayıtları temizlendi.");
}

async function fetchFromActiveMailTab(showNotFoundMsg = false) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id || !tab.url || !/^https?:\/\//i.test(tab.url)) {
    if (showNotFoundMsg) showToast("Aktif bir webmail sekmesi bulunamadı.", true);
    return;
  }

  LAST_MAIL_URL = tab.url;

  chrome.tabs.sendMessage(tab.id, { type: "GET_ACTIVE_EMAIL" }, async (response) => {
    if (chrome.runtime.lastError || !response || !response.found) {
      if (showNotFoundMsg) {
        showToast("Açık e-posta metni okunamadı; metni yapıştırıp analiz edebilirsin.", true);
      }
      return;
    }

    LAST_PROVIDER = response.provider || "Webmail";
    document.getElementById("sender").value = response.sender || "";
    document.getElementById("subject").value = response.subject || "";
    document.getElementById("body").value = response.body || "";

    const model = await loadModel();
    renderResult(predictLocal(response.sender, response.subject, response.body, model));
    showToast(`İçerik çekildi (${LAST_PROVIDER}).`);
  });
}

async function testServerHealthAndAlerts() {
  const settings = await saveServerSettings();
  try {
    const resp = await fetch(`${settings.serverUrl}/health`, {
      headers: { "X-API-Key": settings.apiKey }
    });
    if (!resp.ok) {
      setServerStatus(`Hata HTTP ${resp.status}`, true);
      showToast(`Sunucu doğrulama hatası (HTTP ${resp.status}). API Key'i kontrol edin.`, true);
      return;
    }
    const data = await resp.json();
    setServerStatus(data.model_loaded ? "Bağlı • Model OK" : "Model Yüklenmedi", !data.model_loaded);
    chrome.runtime.sendMessage({ type: "POLL_ALERTS_NOW" }, (pollRes) => {
      const alertInfo =
        pollRes && pollRes.ok ? `Uyarı kontrolü tamamlandı (${pollRes.count || 0} yeni).` : "";
      showToast(`Sunucu bağlantısı başarılı. ${alertInfo}`.trim());
    });
  } catch (_) {
    setServerStatus("Bağlantı Yok", true);
    showToast("Kurumsal sunucuya ulaşılamadı. Uvicorn çalışıyor mu?", true);
  }
}

async function sendCurrentMailToServer() {
  const settings = await saveServerSettings();
  let sender = document.getElementById("sender").value.trim();
  let subject = document.getElementById("subject").value.trim();
  let body = document.getElementById("body").value.trim();
  let isSyntheticTest = false;

  if (!sender && !subject && !body) {
    sender = "security@account-verify-support.com";
    subject = "Urgent: Verify your corporate account password now";
    body = "Your mailbox will be suspended in 24 hours. Click http://verify-login-alert.xyz to confirm credentials.";
    document.getElementById("sender").value = sender;
    document.getElementById("subject").value = subject;
    document.getElementById("body").value = body;
    isSyntheticTest = true;
  }

  try {
    const resp = await fetch(`${settings.serverUrl}/api/v1/analyze`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": settings.apiKey
      },
      body: JSON.stringify({
        sender,
        subject,
        body,
        provider: LAST_PROVIDER || "Kurumsal Test",
        recipient: settings.recipientEmail || null,
        message_id: isSyntheticTest ? `ext-test-${Date.now()}` : null,
        mail_url: LAST_MAIL_URL
      })
    });

    if (!resp.ok) {
      setServerStatus(`Hata HTTP ${resp.status}`, true);
      showToast(`Sunucu analizi başarısız (HTTP ${resp.status}).`, true);
      return;
    }

    const data = await resp.json();
    setServerStatus("Bağlı • Analiz OK");
    renderResult({
      isPhishing: Boolean(data.is_phishing),
      proba: Number(data.probability ?? (data.risk_score || 0) / 100),
      topReasons: [],
      source: "Kurumsal API",
      detail: data.is_phishing
        ? `Uyarı kuyruğuna eklendi (#${data.alert_id || "-"}) → ${data.target_url || ""}`
        : "Sunucu modeli e-postayı güvenli buldu."
    });

    if (data.is_phishing) {
      chrome.runtime.sendMessage({ type: "POLL_ALERTS_NOW" });
      showToast("Phishing tespit edildi! Masaüstü bildirimi tetikleniyor.");
    } else {
      showToast("Sunucu analizi tamamlandı (Safe).");
    }
  } catch (_) {
    setServerStatus("Bağlantı Yok", true);
    showToast("Sunucuya gönderilemedi; sunucu çalışmıyor olabilir.", true);
  }
}

document.getElementById("btnAnalyze").addEventListener("click", async () => {
  const model = await loadModel();
  const sender = document.getElementById("sender").value;
  const subject = document.getElementById("subject").value;
  const body = document.getElementById("body").value;
  renderResult(predictLocal(sender, subject, body, model));
});

const btnFetch = document.getElementById("btnFetchMail") || document.getElementById("btnGmail");
if (btnFetch) {
  btnFetch.addEventListener("click", () => fetchFromActiveMailTab(true));
}

document.getElementById("btnSendServer").addEventListener("click", sendCurrentMailToServer);
document.getElementById("btnSaveServer").addEventListener("click", saveServerSettings);
document.getElementById("btnTestHealth").addEventListener("click", testServerHealthAndAlerts);
document.getElementById("btnMarkSafe").addEventListener("click", () => saveFeedback(0));
document.getElementById("btnMarkPhishing").addEventListener("click", () => saveFeedback(1));
document.getElementById("btnDownloadJson").addEventListener("click", downloadFeedbackJson);
document.getElementById("btnClearFeedback").addEventListener("click", clearFeedback);

document.addEventListener("DOMContentLoaded", async () => {
  await loadServerSettings();
  await refreshFeedbackUI();
  await loadModel();
  await fetchFromActiveMailTab(false);
});
