function extractGmailData() {
  const subjectEl = document.querySelector("h2.hP");
  const senderEl = document.querySelector("span.gD");
  const bodyEls = document.querySelectorAll("div.a3s.aiL");

  const subject = subjectEl ? subjectEl.innerText.trim() : "";
  const sender = senderEl
    ? `${senderEl.innerText.trim()} <${senderEl.getAttribute("email") || ""}>`
    : "";

  let body = "";
  if (bodyEls.length > 0) {
    // Acik zincirdeki son mesaji al
    body = bodyEls[bodyEls.length - 1].innerText.trim();
  }

  return {
    found: Boolean(subject || body),
    sender,
    subject,
    body
  };
}

chrome.runtime.onMessage.addListener((request, _sender, sendResponse) => {
  if (request.type === "GET_GMAIL_EMAIL") {
    sendResponse(extractGmailData());
  }
  return true;
});