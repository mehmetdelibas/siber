importScripts("ml_engine.js");

const SETTINGS_KEY = "bitphishder_server_settings";
const LAST_ALERT_ID_KEY = "bitphishder_last_alert_id";
const NOTIFICATION_MAP_KEY = "bitphishder_notification_targets";
const POLL_ALARM_NAME = "bitphishder_alert_poll";

const DEFAULT_SETTINGS = {
  serverUrl: "http://127.0.0.1:8000",
  apiKey: "bitphishder-local-key",
  recipientEmail: ""
};

// Aynı açık mail için arka arkaya DOM tetiklemelerinde tekrar bildirim basmayı önler
const RECENT_AUTO_NOTIFIED = new Map();

async function getSettings() {
  const stored = await chrome.storage.local.get([SETTINGS_KEY]);
  const raw = stored[SETTINGS_KEY] || {};
  return {
    serverUrl: (raw.serverUrl || DEFAULT_SETTINGS.serverUrl).replace(/\/+$/, ""),
    apiKey: raw.apiKey || DEFAULT_SETTINGS.apiKey,
    recipientEmail: (raw.recipientEmail || "").trim()
  };
}

function resolveFallbackUrl(alert) {
  if (alert.target_url && /^https?:\/\//i.test(alert.target_url)) {
    return alert.target_url;
  }
  if (alert.mail_url && /^https?:\/\//i.test(alert.mail_url)) {
    return alert.mail_url;
  }
  const prov = (alert.provider || "").toLowerCase();
  if (prov.includes("gmail")) return "https://mail.google.com/mail/u/0/#inbox";
  if (prov.includes("hotmail") || prov.includes("live")) return "https://outlook.live.com/mail/0/inbox";
  if (prov.includes("outlook") || prov.includes("office") || prov.includes("graph")) {
    return "https://outlook.office.com/mail/inbox";
  }
  return "https://stu.karaelmas.edu.tr/";
}

function doesTabMatchTarget(tabUrl, targetUrl, provider) {
  if (!tabUrl || !/^https?:\/\//i.test(tabUrl)) return false;
  const lowTab = tabUrl.toLowerCase();
  const prov = (provider || "").toLowerCase();

  if (prov.includes("gmail") && lowTab.includes("mail.google.com")) return true;
  if ((prov.includes("hotmail") || prov.includes("live")) && lowTab.includes("outlook.live.com")) {
    return true;
  }
  if (
    (prov.includes("outlook") || prov.includes("office") || prov.includes("graph")) &&
    (lowTab.includes("outlook.office.com") ||
      lowTab.includes("outlook.office365.com") ||
      lowTab.includes("outlook.live.com"))
  ) {
    return true;
  }

  try {
    const tabHost = new URL(tabUrl).hostname.toLowerCase();
    const targetHost = new URL(targetUrl).hostname.toLowerCase();
    if (tabHost && targetHost && tabHost === targetHost) {
      return true;
    }
  } catch (_) {
    // URL parse edilemezse eşleşmedi kabul et
  }
  return false;
}

async function saveNotificationTarget(notificationId, targetInfo) {
  const stored = await chrome.storage.local.get([NOTIFICATION_MAP_KEY]);
  const map = stored[NOTIFICATION_MAP_KEY] || {};
  map[notificationId] = targetInfo;

  const keys = Object.keys(map);
  if (keys.length > 50) {
    for (const oldKey of keys.slice(0, keys.length - 50)) {
      delete map[oldKey];
    }
  }
  await chrome.storage.local.set({ [NOTIFICATION_MAP_KEY]: map });
}

async function popNotificationTarget(notificationId) {
  const stored = await chrome.storage.local.get([NOTIFICATION_MAP_KEY]);
  const map = stored[NOTIFICATION_MAP_KEY] || {};
  const target = map[notificationId] || null;
  if (target) {
    delete map[notificationId];
    await chrome.storage.local.set({ [NOTIFICATION_MAP_KEY]: map });
  }
  return target;
}

function isRecentAlert(alert) {
  if (!alert.created_at) return true;
  const ts = Date.parse(alert.created_at);
  if (Number.isNaN(ts)) return true;
  return Date.now() - ts < 5 * 60 * 1000;
}

async function showAlertNotification(alert, uniqueSuffix = "") {
  const baseId = alert.id != null ? `bitphishder_${alert.id}` : `bitphishder_auto_${Date.now()}`;
  const notificationId = uniqueSuffix ? `${baseId}_${uniqueSuffix}` : baseId;
  const targetUrl = resolveFallbackUrl(alert);

  await saveNotificationTarget(notificationId, {
    targetUrl,
    provider: alert.provider || "",
    mailUrl: alert.mail_url || ""
  });

  const providerLabel = alert.provider || "Kurumsal Mail";
  const subjectText = alert.subject || "(Konu Yok)";
  const senderText = alert.sender || "Bilinmiyor";

  await chrome.notifications.create(notificationId, {
    type: "basic",
    iconUrl: chrome.runtime.getURL("icons/icon128.png"),
    title: `⚠️ BitPhishder Phishing Uyarısı (%${alert.risk_score})`,
    message: `Sağlayıcı: ${providerLabel}\nKonu: ${subjectText}\nGönderen: ${senderText}`,
    contextMessage: "Mail kutusuna gitmek için tıklayın",
    priority: 2,
    requireInteraction: true
  });
}

async function pollServerAlerts() {
  try {
    const settings = await getSettings();
    const stored = await chrome.storage.local.get([LAST_ALERT_ID_KEY]);
    const sinceId = stored[LAST_ALERT_ID_KEY] ? String(stored[LAST_ALERT_ID_KEY]) : "";

    const params = new URLSearchParams();
    if (sinceId) {
      params.set("since_id", sinceId);
    }
    if (settings.recipientEmail) {
      params.set("recipient", settings.recipientEmail);
    }

    const qs = params.toString();
    const url = qs
      ? `${settings.serverUrl}/api/v1/alerts?${qs}`
      : `${settings.serverUrl}/api/v1/alerts`;

    const resp = await fetch(url, {
      headers: { "X-API-Key": settings.apiKey }
    });
    if (!resp.ok) {
      return { ok: false, status: resp.status, count: 0 };
    }

    const data = await resp.json();
    const alerts = Array.isArray(data.alerts) ? data.alerts : [];
    if (alerts.length === 0) {
      return { ok: true, count: 0 };
    }

    let shownCount = 0;
    const isInitialBootstrap = !sinceId || sinceId === "0";
    for (const alert of alerts) {
      if (!isInitialBootstrap || isRecentAlert(alert)) {
        await showAlertNotification(alert);
        shownCount += 1;
      }
    }

    const newestId = String(alerts[alerts.length - 1].id);
    await chrome.storage.local.set({ [LAST_ALERT_ID_KEY]: newestId });
    return { ok: true, count: shownCount };
  } catch (_) {
    return { ok: false, count: 0 };
  }
}

async function analyzeOnServerWithTimeout(payload, settings, timeoutMs = 2500) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(`${settings.serverUrl}/api/v1/analyze`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": settings.apiKey
      },
      body: JSON.stringify({
        sender: payload.sender || "",
        subject: payload.subject || "",
        body: payload.body || "",
        provider: payload.provider || "Webmail",
        recipient: settings.recipientEmail || null,
        mail_url: payload.mail_url || null
      }),
      signal: controller.signal
    });
    if (!resp.ok) return null;
    return await resp.json();
  } catch (_) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function handleAutoAnalyzeEmail(payload) {
  const dedupKey = `${payload.provider || ""}|${payload.sender || ""}|${payload.subject || ""}|${(payload.body || "").slice(0, 200)}`;
  const lastAt = RECENT_AUTO_NOTIFIED.get(dedupKey);
  if (lastAt && Date.now() - lastAt < 10000) {
    return { skipped: true };
  }

  const settings = await getSettings();
  let isPhishing = false;
  let riskScore = 0;
  let alertId = null;
  let targetUrl = payload.mail_url || null;

  // 1) Kurumsal FastAPI sunucusu açıksa tam CalibratedLinearSVC modeliyle analiz et
  const serverRes = await analyzeOnServerWithTimeout(payload, settings);
  if (serverRes) {
    isPhishing = Boolean(serverRes.is_phishing);
    riskScore = Number(serverRes.risk_score || 0);
    alertId = serverRes.alert_id || null;
    targetUrl = serverRes.target_url || targetUrl;

    // 15 sn'lik periyodik poll aynı alert_id'yi ikinci kez göstermesin
    if (isPhishing && alertId != null) {
      await chrome.storage.local.set({ [LAST_ALERT_ID_KEY]: String(alertId) });
    }
  } else {
    // 2) Sunucu kapalıysa yerleşik Offline JS ML (model_weights.json) ile anında analiz et
    const model = await BitPhishderML.loadModel();
    const localRes = BitPhishderML.predictLocal(
      payload.sender || "",
      payload.subject || "",
      payload.body || "",
      model
    );
    isPhishing = localRes.isPhishing;
    riskScore = Number((localRes.proba * 100).toFixed(1));
  }

  if (isPhishing) {
    RECENT_AUTO_NOTIFIED.set(dedupKey, Date.now());
    if (RECENT_AUTO_NOTIFIED.size > 100) {
      const oldestKey = RECENT_AUTO_NOTIFIED.keys().next().value;
      RECENT_AUTO_NOTIFIED.delete(oldestKey);
    }

    chrome.action.setBadgeText({ text: "!" });
    chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });

    await showAlertNotification(
      {
        id: alertId,
        provider: payload.provider || "Webmail",
        sender: payload.sender || "Bilinmiyor",
        subject: payload.subject || "(Konu Yok)",
        risk_score: riskScore,
        mail_url: payload.mail_url || "",
        target_url: targetUrl
      },
      alertId == null ? String(Date.now()) : ""
    );
  } else {
    chrome.action.setBadgeText({ text: "" });
  }

  return { isPhishing, riskScore };
}

async function ensurePollAlarm() {
  const existing = await chrome.alarms.get(POLL_ALARM_NAME);
  if (!existing) {
    chrome.alarms.create(POLL_ALARM_NAME, { periodInMinutes: 0.25 });
  }
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(POLL_ALARM_NAME, { periodInMinutes: 0.25 });
  pollServerAlerts();
});

chrome.runtime.onStartup.addListener(() => {
  ensurePollAlarm();
  pollServerAlerts();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === POLL_ALARM_NAME) {
    pollServerAlerts();
  }
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes[SETTINGS_KEY]) {
    pollServerAlerts();
  }
});

chrome.notifications.onClicked.addListener(async (notificationId) => {
  try {
    const targetInfo = await popNotificationTarget(notificationId);
    await chrome.notifications.clear(notificationId);

    const targetUrl = (targetInfo && targetInfo.targetUrl) || "https://mail.google.com/mail/u/0/#inbox";
    const provider = (targetInfo && targetInfo.provider) || "";
    const mailUrl = (targetInfo && targetInfo.mailUrl) || "";

    const allTabs = await chrome.tabs.query({});
    let matchedTab = null;

    if (mailUrl) {
      matchedTab = allTabs.find((t) => t.url && t.url.startsWith(mailUrl));
    }
    if (!matchedTab) {
      matchedTab = allTabs.find((t) => doesTabMatchTarget(t.url, targetUrl, provider));
    }

    if (matchedTab && matchedTab.id) {
      await chrome.tabs.update(matchedTab.id, { active: true });
      if (typeof matchedTab.windowId === "number") {
        await chrome.windows.update(matchedTab.windowId, { focused: true });
      }
    } else {
      await chrome.tabs.create({ url: targetUrl, active: true });
    }
  } catch (_) {
    // Sekme açma/odaklama hatasında sessizce geç
  }
});

chrome.runtime.onMessage.addListener((request, _sender, sendResponse) => {
  if (request && request.type === "POLL_ALERTS_NOW") {
    pollServerAlerts().then((res) => sendResponse(res));
    return true;
  }
  if (request && request.type === "AUTO_ANALYZE_EMAIL" && request.payload) {
    handleAutoAnalyzeEmail(request.payload).then((res) => sendResponse(res));
    return true;
  }
  return false;
});
