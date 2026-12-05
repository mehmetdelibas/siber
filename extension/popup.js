const STORAGE_KEY = "BitPhishder_feedback_items";

let MODEL_DATA = null;
let STOP_WORDS = new Set();
let LAST_PREDICTION = null;

function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.style.color = isError ? "#fca5a5" : "#38bdf8";
  el.textContent = msg;
}

async function loadModel() {
  if (MODEL_DATA) return MODEL_DATA;
  const url = chrome.runtime.getURL("model_weights.json");
  const res = await fetch(url);
  MODEL_DATA = await res.json();
  STOP_WORDS = new Set(MODEL_DATA.stop_words || []);
  return MODEL_DATA;
}

function cleanText(text) {
  if (!text) return "";
  return text
    .replace(/<[^>]+>/g, " ")
    .replace(/https?:\/\/\S+|www\.\S+/gi, " URL ")
    .toLowerCase();
}

function tokenize(text) {
  const matches = text.match(/[\p{L}\p{N}_]{2,}/gu) || [];
  return matches.filter((tok) => !STOP_WORDS.has(tok));
}

function extractNgrams(tokens, maxN) {
  const ngrams = [];
  for (let i = 0; i < tokens.length; i++) {
    ngrams.push(tokens[i]);
    if (maxN >= 2 && i + 1 < tokens.length) {
      ngrams.push(`${tokens[i]} ${tokens[i + 1]}`);
    }
  }
  return ngrams;
}

function predictLocal(sender, subject, body, model) {
  const rawCombined = `${sender} ${subject} ${body}`;
  const cleaned = cleanText(rawCombined);
  const tokens = tokenize(cleaned);
  const maxN = (model.meta && model.meta.ngram_range && model.meta.ngram_range[1]) || 2;
  const sublinearTf = Boolean(model.meta && model.meta.sublinear_tf);
  const terms = extractNgrams(tokens, maxN);

  const tfMap = new Map();
  for (const term of terms) {
    if (Object.prototype.hasOwnProperty.call(model.weights, term)) {
      tfMap.set(term, (tfMap.get(term) || 0) + 1);
    }
  }

  let normSq = 0;
  const tfidfEntries = [];

  for (const [term, count] of tfMap.entries()) {
    const [idf, coef] = model.weights[term];
    const tf = sublinearTf ? 1 + Math.log(count) : count;
    const tfidf = tf * idf;
    normSq += tfidf * tfidf;
    tfidfEntries.push({ term, tfidf, coef });
  }

  const l2Norm = Math.sqrt(normSq) || 1.0;

  let margin = model.intercept;
  const contributions = [];

  for (const item of tfidfEntries) {
    const normalizedVal = item.tfidf / l2Norm;
    const contrib = normalizedVal * item.coef;
    margin += contrib;
    contributions.push({ term: item.term, contrib });
  }

  const clamped = Math.max(Math.min(margin, 20), -20);
  const proba = 1.0 / (1.0 + Math.exp(-clamped));
  const isPhishing = margin > 0;

  contributions.sort((a, b) => Math.abs(b.contrib) - Math.abs(a.contrib));
  const topReasons = contributions.slice(0, 4).map((c) => c.term);

  return { isPhishing, proba, margin, topReasons };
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
    ? "⚠️ Kimlik Avı (Phishing) Riski!"
    : "✅ Güvenli E-posta (Safe)";
  score.textContent = `Risk Olasılığı: %${(res.proba * 100).toFixed(1)} (Marj: ${res.margin.toFixed(2)})`;
  tokensDiv.textContent =
    res.topReasons.length > 0
      ? `Etkili kelimeler: ${res.topReasons.join(", ")}`
      : "Belirgin risk anahtar kelimesi bulunamadı.";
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
    await setFeedbackList(items);
    showToast(`Mevcut kayıt "${record.label_name}" olarak güncellendi.`);
  } else {
    items.push(record);
    await setFeedbackList(items);
    showToast(label === 0 ? "E-posta Güvenli (Safe) olarak kaydedildi." : "E-posta Phishing olarak kaydedildi.");
  }

  await refreshFeedbackUI();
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

  chrome.tabs.sendMessage(tab.id, { type: "GET_ACTIVE_EMAIL" }, async (response) => {
    if (chrome.runtime.lastError || !response || !response.found) {
      if (showNotFoundMsg) {
        showToast("Açık e-posta metni okunamadı; metni yapıştırıp analiz edebilirsin.", true);
      }
      return;
    }

    document.getElementById("sender").value = response.sender || "";
    document.getElementById("subject").value = response.subject || "";
    document.getElementById("body").value = response.body || "";

    const model = await loadModel();
    renderResult(predictLocal(response.sender, response.subject, response.body, model));
    showToast(`İçerik çekildi (${response.provider || "Webmail"}).`);
  });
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

document.getElementById("btnMarkSafe").addEventListener("click", () => saveFeedback(0));
document.getElementById("btnMarkPhishing").addEventListener("click", () => saveFeedback(1));
document.getElementById("btnDownloadJson").addEventListener("click", downloadFeedbackJson);
document.getElementById("btnClearFeedback").addEventListener("click", clearFeedback);

document.addEventListener("DOMContentLoaded", async () => {
  await refreshFeedbackUI();
  await loadModel();
  await fetchFromActiveMailTab(false);
});