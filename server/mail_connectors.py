import base64
import email
from email.header import decode_header
import html
import imaplib
import logging
import os
import re
import threading
import time
from typing import Callable, Optional

import requests

from server.schemas import MailPayload

logger = logging.getLogger("bitphishder.connectors")


def _decode_str(val: str) -> str:
    if not val:
        return ""
    chunks = []
    for part, enc in decode_header(val):
        if isinstance(part, bytes):
            chunks.append(part.decode(enc or "utf-8", errors="ignore"))
        else:
            chunks.append(part)
    return "".join(chunks).strip()


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = html.unescape(raw_html)
    text = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_body(msg: email.message.Message) -> str:
    html_fallback = ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition", ""))
            if "attachment" in disposition.lower():
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="ignore").strip()
            if content_type == "text/plain" and decoded:
                return decoded
            if content_type == "text/html" and not html_fallback and decoded:
                html_fallback = _strip_html(decoded)
        return html_fallback

    payload = msg.get_payload(decode=True)
    if payload:
        charset = msg.get_content_charset() or "utf-8"
        decoded = payload.decode(charset, errors="ignore").strip()
        if msg.get_content_type() == "text/html":
            return _strip_html(decoded)
        return decoded
    return ""


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="ignore")


def _extract_gmail_body(payload: dict) -> str:
    """Gmail API message.payload yapısından düz metin (yoksa temizlenmiş HTML) gövdeyi çıkarır."""
    mime_type = (payload.get("mimeType") or "").lower()
    body_data = (payload.get("body") or {}).get("data")
    if body_data:
        decoded = _decode_b64url(body_data)
        if mime_type == "text/plain":
            return decoded.strip()
        if mime_type == "text/html":
            return _strip_html(decoded)

    html_fallback = ""
    for part in payload.get("parts") or []:
        part_mime = (part.get("mimeType") or "").lower()
        text = _extract_gmail_body(part)
        if not text:
            continue
        if part_mime == "text/plain":
            return text
        if not html_fallback:
            html_fallback = text
    return html_fallback


def fetch_unread_imap_mails(
    host: str,
    port: int,
    username: str,
    password: str,
    provider_name: str = "Şirket / Okul Maili (IMAP)",
    mailbox: str = "INBOX",
    use_ssl: bool = True,
    mail_url: Optional[str] = None,
    mark_seen: bool = False,
    seen_uids: Optional[set[str]] = None,
) -> list[MailPayload]:
    """IMAP sunucusundan okunmamış (UNSEEN) e-postaları MailPayload listesi olarak çeker."""
    results: list[MailPayload] = []
    mail = imaplib.IMAP4_SSL(host, port) if use_ssl else imaplib.IMAP4(host, port)
    fetch_mode = "(RFC822)" if mark_seen else "(BODY.PEEK[])"
    try:
        mail.login(username, password)
        mail.select(mailbox)
        status, data = mail.uid("search", None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return results

        for uid_bytes in data[0].split():
            uid_str = uid_bytes.decode("ascii", errors="ignore")
            if seen_uids is not None and uid_str in seen_uids:
                continue

            res, msg_data = mail.uid("fetch", uid_bytes, fetch_mode)
            if res != "OK" or not msg_data:
                continue

            raw_email = None
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                    raw_email = item[1]
                    break
            if raw_email is None:
                continue

            msg = email.message_from_bytes(raw_email)
            msg_id = _decode_str(msg.get("Message-ID", "")) or f"imap:{username}:{uid_str}"
            results.append(
                MailPayload(
                    sender=_decode_str(msg.get("From", "")),
                    subject=_decode_str(msg.get("Subject", "")),
                    body=_extract_body(msg),
                    provider=provider_name,
                    recipient=username,
                    message_id=msg_id,
                    mail_url=mail_url or os.getenv("CORPORATE_WEBMAIL_URL") or None,
                )
            )
            if seen_uids is not None:
                seen_uids.add(uid_str)
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return results


class BaseMailConnector:
    """Tüm posta sağlayıcı bağlayıcıları için ortak arayüz."""

    provider_name: str = "Kurumsal Mail"

    def fetch_new_mails(self) -> list[MailPayload]:
        raise NotImplementedError

    def poll_once(self, analyze_fn: Callable[[MailPayload], dict]) -> list[dict]:
        outcomes: list[dict] = []
        for mail_payload in self.fetch_new_mails():
            outcomes.append(analyze_fn(mail_payload))
        return outcomes

    def run_polling_loop(
        self,
        analyze_fn: Callable[[MailPayload], dict],
        poll_seconds: int = 30,
        stop_event: Optional[threading.Event] = None,
    ) -> None:
        interval = max(5, int(poll_seconds))
        while stop_event is None or not stop_event.is_set():
            try:
                self.poll_once(analyze_fn)
            except Exception as exc:
                logger.warning("[%s Worker Hatası]: %s", self.provider_name, exc)
            if stop_event is not None:
                if stop_event.wait(interval):
                    break
            else:
                time.sleep(interval)


class IMAPMailConnector(BaseMailConnector):
    """Kurum ve okul IMAP sunucuları için modüler bağlayıcı."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        provider_name: str = "Şirket / Okul Maili (IMAP)",
        mailbox: str = "INBOX",
        use_ssl: bool = True,
        mail_url: Optional[str] = None,
        mark_seen: bool = False,
    ):
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.provider_name = provider_name
        self.mailbox = mailbox
        self.use_ssl = use_ssl
        self.mail_url = mail_url
        self.mark_seen = mark_seen
        self._seen_uids: set[str] = set()

    def fetch_new_mails(self) -> list[MailPayload]:
        return fetch_unread_imap_mails(
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            provider_name=self.provider_name,
            mailbox=self.mailbox,
            use_ssl=self.use_ssl,
            mail_url=self.mail_url,
            mark_seen=self.mark_seen,
            seen_uids=self._seen_uids,
        )


class GmailAPIConnector(BaseMailConnector):
    """Gmail REST API (users.messages.list / get) OAuth2 Bearer bağlayıcısı."""

    BASE_URL = "https://gmail.googleapis.com/gmail/v1"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    provider_name = "Gmail"

    def __init__(
        self,
        access_token: Optional[str] = None,
        recipient_email: Optional[str] = None,
        user_id: str = "me",
        query: str = "is:unread",
        max_results: int = 20,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        refresh_token: Optional[str] = None,
        timeout: int = 15,
    ):
        self.access_token = access_token or ""
        self.recipient_email = recipient_email
        self.user_id = user_id
        self.query = query
        self.max_results = max_results
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.timeout = timeout
        self._seen_ids: set[str] = set()

    def _refresh_access_token(self) -> str:
        if not (self.client_id and self.client_secret and self.refresh_token):
            raise RuntimeError("Gmail OAuth2 access_token yok ve refresh_token bilgileri eksik.")
        resp = requests.post(
            self.TOKEN_URL,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        self.access_token = resp.json()["access_token"]
        return self.access_token

    def _headers(self) -> dict[str, str]:
        if not self.access_token:
            self._refresh_access_token()
        return {"Authorization": f"Bearer {self.access_token}"}

    def _request_json(self, url: str, params: Optional[dict] = None) -> dict:
        resp = requests.get(url, headers=self._headers(), params=params, timeout=self.timeout)
        if resp.status_code == 401 and self.refresh_token:
            self._refresh_access_token()
            resp = requests.get(url, headers=self._headers(), params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_new_mails(self) -> list[MailPayload]:
        list_url = f"{self.BASE_URL}/users/{self.user_id}/messages"
        listing = self._request_json(
            list_url,
            params={"q": self.query, "maxResults": self.max_results},
        )
        messages = listing.get("messages") or []
        results: list[MailPayload] = []

        for item in messages:
            msg_id = item.get("id")
            if not msg_id or msg_id in self._seen_ids:
                continue
            detail = self._request_json(
                f"{list_url}/{msg_id}",
                params={"format": "full"},
            )
            payload = detail.get("payload") or {}
            headers = {
                (h.get("name") or "").lower(): h.get("value") or ""
                for h in (payload.get("headers") or [])
            }
            sender = headers.get("from", "")
            subject = headers.get("subject", "")
            rfc_msg_id = headers.get("message-id") or f"gmail:{msg_id}"
            recipient = self.recipient_email or headers.get("delivered-to") or headers.get("to")
            body = _extract_gmail_body(payload) or detail.get("snippet", "")

            results.append(
                MailPayload(
                    sender=sender,
                    subject=subject,
                    body=body,
                    provider="Gmail",
                    recipient=recipient,
                    message_id=rfc_msg_id,
                    mail_url=f"https://mail.google.com/mail/u/0/#inbox/{msg_id}",
                )
            )
            self._seen_ids.add(msg_id)
        return results


class MicrosoftGraphMailConnector(BaseMailConnector):
    """Microsoft Graph API (Outlook / Hotmail /me/messages) OAuth2 Bearer bağlayıcısı."""

    GRAPH_BASE = "https://graph.microsoft.com/v1.0"
    provider_name = "Outlook"

    def __init__(
        self,
        access_token: Optional[str] = None,
        recipient_email: Optional[str] = None,
        user_principal: Optional[str] = None,
        provider_label: str = "Outlook",
        filter_expr: str = "isRead eq false",
        top: int = 20,
        tenant_id: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        refresh_token: Optional[str] = None,
        timeout: int = 15,
    ):
        self.access_token = access_token or ""
        self.recipient_email = recipient_email
        self.user_principal = user_principal
        self.provider_name = provider_label
        self.filter_expr = filter_expr
        self.top = top
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.timeout = timeout
        self._seen_ids: set[str] = set()

    def _refresh_access_token(self) -> str:
        if not (self.tenant_id and self.client_id and self.client_secret):
            raise RuntimeError("Microsoft Graph access_token yok ve OAuth2 uygulama bilgileri eksik.")
        token_url = f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token"
        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": "https://graph.microsoft.com/.default",
        }
        if self.refresh_token:
            data["grant_type"] = "refresh_token"
            data["refresh_token"] = self.refresh_token
        else:
            data["grant_type"] = "client_credentials"

        resp = requests.post(token_url, data=data, timeout=self.timeout)
        resp.raise_for_status()
        self.access_token = resp.json()["access_token"]
        return self.access_token

    def _headers(self) -> dict[str, str]:
        if not self.access_token:
            self._refresh_access_token()
        return {"Authorization": f"Bearer {self.access_token}"}

    def _request_json(self, url: str, params: Optional[dict] = None) -> dict:
        resp = requests.get(url, headers=self._headers(), params=params, timeout=self.timeout)
        if resp.status_code == 401 and self.tenant_id and self.client_id and self.client_secret:
            self._refresh_access_token()
            resp = requests.get(url, headers=self._headers(), params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_new_mails(self) -> list[MailPayload]:
        base_path = (
            f"{self.GRAPH_BASE}/users/{self.user_principal}/messages"
            if self.user_principal
            else f"{self.GRAPH_BASE}/me/messages"
        )
        params = {
            "$top": self.top,
            "$select": "id,internetMessageId,subject,from,toRecipients,body,bodyPreview,webLink,isRead",
            "$orderby": "receivedDateTime desc",
        }
        if self.filter_expr:
            params["$filter"] = self.filter_expr

        data = self._request_json(base_path, params=params)
        items = data.get("value") or []
        results: list[MailPayload] = []

        for item in items:
            msg_id = item.get("id")
            if not msg_id or msg_id in self._seen_ids:
                continue

            from_addr = ((item.get("from") or {}).get("emailAddress") or {})
            sender_name = from_addr.get("name") or ""
            sender_email = from_addr.get("address") or ""
            sender = f"{sender_name} <{sender_email}>".strip() if sender_name else sender_email

            body_obj = item.get("body") or {}
            raw_body = body_obj.get("content") or item.get("bodyPreview") or ""
            body = (
                _strip_html(raw_body)
                if (body_obj.get("contentType") or "").lower() == "html"
                else str(raw_body).strip()
            )

            to_list = item.get("toRecipients") or []
            first_to = ((to_list[0].get("emailAddress") or {}).get("address")) if to_list else None
            recipient = self.recipient_email or self.user_principal or first_to
            provider_label = (
                "Hotmail"
                if recipient and any(d in recipient.lower() for d in ("@hotmail.", "@live."))
                else self.provider_name
            )

            results.append(
                MailPayload(
                    sender=sender,
                    subject=item.get("subject") or "",
                    body=body,
                    provider=provider_label,
                    recipient=recipient,
                    message_id=item.get("internetMessageId") or f"graph:{msg_id}",
                    mail_url=item.get("webLink") or "https://outlook.office.com/mail/inbox",
                )
            )
            self._seen_ids.add(msg_id)
        return results


def start_imap_background_worker(
    on_mail_callback: Callable[[MailPayload], dict],
    stop_event: Optional[threading.Event] = None,
) -> None:
    """Ortam değişkenlerinden IMAP ayarlarını okuyup periyodik taramayı çalıştırır."""
    host = os.getenv("IMAP_HOST", "")
    port = int(os.getenv("IMAP_PORT", "993"))
    user = os.getenv("IMAP_USER", "")
    password = os.getenv("IMAP_PASSWORD", "")
    poll_seconds = int(os.getenv("IMAP_POLL_SECONDS", "30"))
    provider_name = os.getenv("IMAP_PROVIDER_NAME", "Şirket / Okul Maili (IMAP)")
    use_ssl = os.getenv("IMAP_USE_SSL", "true").lower() == "true"

    if not (host and user and password):
        return

    connector = IMAPMailConnector(
        host=host,
        port=port,
        username=user,
        password=password,
        provider_name=provider_name,
        use_ssl=use_ssl,
    )
    connector.run_polling_loop(on_mail_callback, poll_seconds=poll_seconds, stop_event=stop_event)


def start_enabled_background_workers(
    on_mail_callback: Callable[[MailPayload], dict],
    stop_event: Optional[threading.Event] = None,
) -> list[threading.Thread]:
    """Etkinleştirilmiş tüm kurumsal posta bağlayıcıları için daemon iş parçacıkları başlatır."""
    threads: list[threading.Thread] = []

    if os.getenv("ENABLE_IMAP_WORKER", "false").lower() == "true":
        if os.getenv("IMAP_HOST") and os.getenv("IMAP_USER") and os.getenv("IMAP_PASSWORD"):
            t = threading.Thread(
                target=start_imap_background_worker,
                args=(on_mail_callback, stop_event),
                name="bitphishder-imap-worker",
                daemon=True,
            )
            t.start()
            threads.append(t)

    if os.getenv("ENABLE_GMAIL_WORKER", "false").lower() == "true":
        gmail_token = os.getenv("GMAIL_ACCESS_TOKEN", "")
        gmail_refresh = os.getenv("GMAIL_REFRESH_TOKEN", "")
        if gmail_token or gmail_refresh:
            connector = GmailAPIConnector(
                access_token=gmail_token,
                recipient_email=os.getenv("GMAIL_RECIPIENT_EMAIL"),
                client_id=os.getenv("GMAIL_CLIENT_ID"),
                client_secret=os.getenv("GMAIL_CLIENT_SECRET"),
                refresh_token=gmail_refresh or None,
            )
            poll_sec = int(os.getenv("GMAIL_POLL_SECONDS", "30"))
            t = threading.Thread(
                target=connector.run_polling_loop,
                args=(on_mail_callback, poll_sec, stop_event),
                name="bitphishder-gmail-worker",
                daemon=True,
            )
            t.start()
            threads.append(t)

    if os.getenv("ENABLE_GRAPH_WORKER", "false").lower() == "true":
        graph_token = os.getenv("MS_GRAPH_ACCESS_TOKEN", "")
        tenant_id = os.getenv("MS_GRAPH_TENANT_ID", "")
        if graph_token or tenant_id:
            connector = MicrosoftGraphMailConnector(
                access_token=graph_token,
                recipient_email=os.getenv("MS_GRAPH_RECIPIENT_EMAIL"),
                user_principal=os.getenv("MS_GRAPH_USER_PRINCIPAL"),
                tenant_id=tenant_id or None,
                client_id=os.getenv("MS_GRAPH_CLIENT_ID"),
                client_secret=os.getenv("MS_GRAPH_CLIENT_SECRET"),
                refresh_token=os.getenv("MS_GRAPH_REFRESH_TOKEN"),
            )
            poll_sec = int(os.getenv("MS_GRAPH_POLL_SECONDS", "30"))
            t = threading.Thread(
                target=connector.run_polling_loop,
                args=(on_mail_callback, poll_sec, stop_event),
                name="bitphishder-graph-worker",
                daemon=True,
            )
            t.start()
            threads.append(t)

    return threads
