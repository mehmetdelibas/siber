function firstText(selectors, root = document) {
  for (const sel of selectors) {
    const el = root.querySelector(sel);
    if (el && el.innerText && el.innerText.trim()) {
      return el.innerText.trim();
    }
  }
  return "";
}

function extractGmailData() {
  const subject = firstText(["h2.hP", "[data-thread-perm-id] h2"]);
  const senderEl = document.querySelector("span.gD, span[email]");
  const sender = senderEl
    ? `${senderEl.innerText.trim()} <${senderEl.getAttribute("email") || ""}>`.trim()
    : "";
  const bodyEls = document.querySelectorAll("div.a3s.aiL, div.a3s");
  const body = bodyEls.length > 0 ? bodyEls[bodyEls.length - 1].innerText.trim() : "";

  return {
    found: Boolean(subject || body),
    provider: "Gmail",
    sender,
    subject,
    body
  };
}

function extractOutlookData() {
  const subject = firstText([
    '[role="main"] [data-app-section="ReadingPane"] [role="heading"]',
    '[data-testid="ReadingPaneContainerId"] [role="heading"]',
    '[data-app-section="ReadingPane"] h1',
    '[data-app-section="ReadingPane"] h2',
    '[role="main"] [aria-label*="Konu" i]',
    '[role="main"] [aria-label*="Subject" i]'
  ]);

  const sender = firstText([
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="Gönderen" i]',
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="From" i]',
    '[data-testid="ReadingPaneContainerId"] span[title*="@"]',
    '[data-app-section="ReadingPane"] .OZZZK',
    '[data-app-section="ReadingPane"] span[title*="@"]'
  ]);

  const body = firstText([
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="İleti gövdesi" i]',
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="Message body" i]',
    '[role="main"] [aria-label*="İleti gövdesi" i]',
    '[role="main"] [aria-label*="Message body" i]',
    '[data-testid="ReadingPaneContainerId"] [role="document"]',
    '[role="main"] [data-app-section="ReadingPane"] .allowTextSelection',
    '[role="main"] [role="document"]'
  ]);

  const isHotmail =
    location.hostname.includes("outlook.live.com") || location.hostname.includes("hotmail.");

  return {
    found: Boolean(subject || body),
    provider: isHotmail ? "Hotmail" : "Outlook / Hotmail",
    sender,
    subject,
    body
  };
}

function extractRoundcubeOrWebmailData() {
  const isRoundcube =
    location.hostname.includes("karaelmas.edu.tr") ||
    location.search.includes("_task=mail") ||
    Boolean(document.querySelector("#rcmbtn107, #messagebody, .message-part, #messagelist"));

  if (!isRoundcube) {
    return { found: false, provider: "Webmail", sender: "", subject: "", body: "" };
  }

  const subject = firstText([
    ".message-header .subject",
    "h2.subject",
    ".subject",
    "#messageheader .subject"
  ]);

  const sender = firstText([
    ".message-header .rcmaddsender",
    ".message-header .from",
    ".header-sender .rcmaddsender",
    ".rcmaddsender",
    "span.from"
  ]);

  let body = firstText([
    "#messagebody .message-part",
    "#messagebody .rcmmailcont",
    ".message-part",
    "#messagecontframe"
  ]);

  if (!body) {
    const iframe = document.querySelector("iframe#messagecontframe, iframe.iframe");
    try {
      const doc = iframe && (iframe.contentDocument || iframe.contentWindow?.document);
      if (doc && doc.body && doc.body.innerText.trim()) {
        body = doc.body.innerText.trim();
      }
    } catch (_) {
      // Cross-origin iframe varsa sessizce geç
    }
  }

  let fallbackSubject = subject;
  let fallbackSender = sender;
  if (!fallbackSubject && !fallbackSender) {
    const selectedRow = document.querySelector(
      "#messagelist tr.selected, table.messagelist tr.selected, tr.focused"
    );
    if (selectedRow) {
      fallbackSubject = firstText(["td.subject a", "td.subject span", "td.subject"], selectedRow);
      fallbackSender = firstText(["td.from span[title]", "td.from a", "td.from"], selectedRow);
    }
  }

  return {
    found: Boolean(fallbackSubject || fallbackSender || body),
    provider: location.hostname.includes("karaelmas.edu.tr") ? "BEUN Öğrenci Maili" : "Webmail",
    sender: fallbackSender,
    subject: fallbackSubject,
    body
  };
}

function extractActiveEmail() {
  if (location.hostname.includes("mail.google.com")) {
    return extractGmailData();
  }
  if (
    location.hostname.includes("outlook.") ||
    location.hostname.includes("hotmail.") ||
    location.hostname.includes("live.com")
  ) {
    const out = extractOutlookData();
    if (out.found) return out;
  }

  const rc = extractRoundcubeOrWebmailData();
  if (rc.found) return rc;

  const gm = extractGmailData();
  if (gm.found) return gm;

  return { found: false, provider: "Webmail", sender: "", subject: "", body: "" };
}

function isSupportedWebmailPage() {
  const host = location.hostname.toLowerCase();
  if (
    host.includes("mail.google.com") ||
    host.includes("outlook.") ||
    host.includes("hotmail.") ||
    host.includes("live.com") ||
    host.includes("karaelmas.edu.tr") ||
    location.search.includes("_task=mail")
  ) {
    return true;
  }
  return Boolean(document.querySelector("#rcmbtn107, #messagebody, #messagelist"));
}

function removeInPageBanner() {
  const old = document.getElementById("bitphishder-inline-warning");
  if (old) old.remove();
}

function showInPageBanner(riskScore, subject) {
  removeInPageBanner();
  const banner = document.createElement("div");
  banner.id = "bitphishder-inline-warning";
  banner.style.cssText = [
    "position:fixed",
    "top:14px",
    "right:14px",
    "z-index:2147483647",
    "max-width:360px",
    "background:#7f1d1d",
    "color:#fef2f2",
    "border:1px solid #ef4444",
    "border-radius:10px",
    "padding:10px 14px",
    "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif",
    "font-size:12.5px",
    "line-height:1.4",
    "box-shadow:0 10px 25px rgba(0,0,0,0.35)"
  ].join(";");

  const header = document.createElement("div");
  header.style.cssText = "display:flex;justify-content:space-between;align-items:center;font-weight:700;margin-bottom:4px;";
  header.textContent = `⚠️ BitPhishder Phishing Uyarısı (%${riskScore})`;

  const closeBtn = document.createElement("button");
  closeBtn.textContent = "×";
  closeBtn.style.cssText = "background:none;border:none;color:#fecaca;font-size:16px;cursor:pointer;margin-left:10px;padding:0;";
  closeBtn.onclick = () => banner.remove();
  header.appendChild(closeBtn);

  const desc = document.createElement("div");
  desc.style.fontSize = "11.5px";
  desc.textContent = `Açık e-posta oltalama riski taşıyor: "${(subject || "(Konu Yok)").slice(0, 70)}"`;

  banner.appendChild(header);
  banner.appendChild(desc);
  document.documentElement.appendChild(banner);
}

let scanTimer = null;
let lastSentFingerprint = "";

function bindRoundcubeIframeListener() {
  const iframe = document.querySelector("iframe#messagecontframe, iframe.iframe");
  if (iframe && !iframe.dataset.bitphishderBound) {
    iframe.dataset.bitphishderBound = "1";
    iframe.addEventListener("load", () => scheduleAutoScan(350));
  }
}

function runAutoScan() {
  if (!isSupportedWebmailPage()) return;
  bindRoundcubeIframeListener();

  const data = extractActiveEmail();
  if (!data.found) {
    lastSentFingerprint = "";
    removeInPageBanner();
    return;
  }

  const hasEnoughContent =
    (data.body && data.body.trim().length >= 10) ||
    (data.subject && data.subject.trim().length >= 5);
  if (!hasEnoughContent) return;

  const fingerprint = `${data.provider}|${data.sender}|${data.subject}|${data.body.slice(0, 250)}`;
  if (fingerprint === lastSentFingerprint) return;

  lastSentFingerprint = fingerprint;
  try {
    chrome.runtime.sendMessage(
      {
        type: "AUTO_ANALYZE_EMAIL",
        payload: {
          sender: data.sender || "",
          subject: data.subject || "",
          body: data.body || "",
          provider: data.provider || "Webmail",
          mail_url: location.href
        }
      },
      (res) => {
        if (chrome.runtime.lastError || !res) return;
        if (res.isPhishing) {
          showInPageBanner(res.riskScore, data.subject);
        } else {
          removeInPageBanner();
        }
      }
    );
  } catch (_) {
    // Eklenti yeniden yüklenirken context geçersizleşirse sessizce geç
  }
}

function scheduleAutoScan(delayMs = 700) {
  if (scanTimer) clearTimeout(scanTimer);
  scanTimer = setTimeout(runAutoScan, delayMs);
}

if (isSupportedWebmailPage()) {
  const observer = new MutationObserver(() => scheduleAutoScan(700));
  if (document.body) {
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true
    });
  }

  window.addEventListener("hashchange", () => scheduleAutoScan(500));
  window.addEventListener("popstate", () => scheduleAutoScan(500));
  document.addEventListener("click", () => scheduleAutoScan(800), true);
  scheduleAutoScan(1000);
}

chrome.runtime.onMessage.addListener((request, _sender, sendResponse) => {
  if (request && (request.type === "GET_ACTIVE_EMAIL" || request.type === "GET_GMAIL_EMAIL")) {
    sendResponse(extractActiveEmail());
  }
  return true;
});
