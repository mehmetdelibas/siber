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
  const subject = firstText(["h2.hP"]);
  const senderEl = document.querySelector("span.gD");
  const sender = senderEl
    ? `${senderEl.innerText.trim()} <${senderEl.getAttribute("email") || ""}>`.trim()
    : "";
  const bodyEls = document.querySelectorAll("div.a3s.aiL");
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
    '[data-app-section="ReadingPane"] h1',
    '[data-app-section="ReadingPane"] h2',
    '[aria-label*="Konu" i]',
    '[aria-label*="Subject" i]'
  ]);

  const sender = firstText([
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="Gönderen" i]',
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="From" i]',
    '[data-app-section="ReadingPane"] .OZZZK',
    '[data-app-section="ReadingPane"] span[title*="@"]'
  ]);

  const body = firstText([
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="İleti gövdesi" i]',
    '[role="main"] [data-app-section="ReadingPane"] [aria-label*="Message body" i]',
    '[role="main"] [data-app-section="ReadingPane"] .allowTextSelection'
  ]);

  return {
    found: Boolean(subject || body),
    provider: "Outlook / Hotmail",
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

  // Açık veya önizlenen mail detay alanları (Roundcube Elastic / Larry temaları)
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

  // Eğer mesaj iframe içindeyse içindeki metni okumayı dene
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

  // Gelen kutusu listesinde seçili satır varsa en azından konu/gönderen çek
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

chrome.runtime.onMessage.addListener((request, _sender, sendResponse) => {
  if (request && (request.type === "GET_ACTIVE_EMAIL" || request.type === "GET_GMAIL_EMAIL")) {
    sendResponse(extractActiveEmail());
  }
  return true;
});