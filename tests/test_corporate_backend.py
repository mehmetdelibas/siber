import asyncio
import base64
from email.message import EmailMessage
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

import server.api as api_mod
from server.mail_connectors import (
    GmailAPIConnector,
    MicrosoftGraphMailConnector,
    fetch_unread_imap_mails,
)
from server.schemas import FeedbackPayload, MailPayload
from src.train import _extract_json_items


class CorporateBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        tmp_path = Path(self.tmp_dir.name)
        self.orig_db = api_mod.ALERTS_DB_PATH
        self.orig_store = api_mod.ALERT_STORE
        self.orig_feedback_dir = api_mod.FEEDBACK_DIR
        self.orig_key = os.environ.get("BITPHISHDER_API_KEY")

        os.environ["BITPHISHDER_API_KEY"] = "test-corporate-key"
        api_mod.ALERTS_DB_PATH = tmp_path / "alerts.db"
        api_mod.ALERT_STORE = api_mod.AlertStore(api_mod.ALERTS_DB_PATH)
        api_mod.FEEDBACK_DIR = tmp_path / "feedback"
        api_mod.load_pipeline_model()

    def tearDown(self):
        api_mod.ALERTS_DB_PATH = self.orig_db
        api_mod.ALERT_STORE = self.orig_store
        api_mod.FEEDBACK_DIR = self.orig_feedback_dir
        if self.orig_key is None:
            os.environ.pop("BITPHISHDER_API_KEY", None)
        else:
            os.environ["BITPHISHDER_API_KEY"] = self.orig_key
        self.tmp_dir.cleanup()

    def test_auth_required_on_app_routes(self):
        # Tüm route'ların app seviyesinde X-API-Key bağımlılığına sahip olduğunu doğrula
        self.assertTrue(len(api_mod.app.router.dependencies) >= 1)
        with self.assertRaises(HTTPException) as ctx_missing:
            api_mod.verify_api_key(None)
        self.assertEqual(ctx_missing.exception.status_code, 401)

        with self.assertRaises(HTTPException) as ctx_wrong:
            api_mod.verify_api_key("wrong-key")
        self.assertEqual(ctx_wrong.exception.status_code, 401)

        self.assertEqual(api_mod.verify_api_key("test-corporate-key"), "test-corporate-key")

    def test_lifespan_loads_model(self):
        api_mod.MODEL = None

        async def _run_lifespan():
            async with api_mod.lifespan(api_mod.app):
                self.assertIsNotNone(api_mod.MODEL)

        asyncio.run(_run_lifespan())

    def test_analyze_dedup_recipient_and_chronological_alerts(self):
        health = api_mod.health()
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["model_loaded"])

        phish_1 = MailPayload(
            sender="security@account-verify-support.com",
            subject="Urgent: Your account will be suspended in 24 hours",
            body="Click immediately to verify your password and billing details: http://suspicious-login.xyz/login",
            provider="Outlook",
            recipient="ayse@sirket.com",
            message_id="<msg-101@phish>",
        )
        d1 = api_mod.analyze_mail(phish_1)
        self.assertTrue(d1["is_phishing"])
        self.assertEqual(d1["label"], 1)
        self.assertGreater(d1["risk_score"], 50.0)
        self.assertEqual(d1["target_url"], "https://outlook.office.com/mail/inbox")

        # Aynı message_id + aynı recipient tekrar analiz edildiğinde tekilleştirilmeli
        d1_dup = api_mod.analyze_mail(phish_1)
        self.assertEqual(d1_dup["alert_id"], d1["alert_id"])

        # Farklı alıcı + Gmail sağlayıcısı + özel mail_url
        phish_2 = MailPayload(
            sender="billing@paypa1-verify.com",
            subject="Action required: Update your suspended account password",
            body="Verify your credit card and login now at http://verify-login.biz/auth",
            provider="Gmail",
            recipient="mehmet@sirket.com",
            message_id="<msg-102@phish>",
            mail_url="https://mail.google.com/mail/u/0/#inbox/abc123",
        )
        d2 = api_mod.analyze_mail(phish_2)
        self.assertTrue(d2["is_phishing"])
        self.assertGreater(d2["alert_id"], d1["alert_id"])
        self.assertEqual(d2["target_url"], "https://mail.google.com/mail/u/0/#inbox/abc123")

        # Tüm uyarılar kronolojik sırada gelmeli
        all_alerts = api_mod.get_alerts(since_id=None, recipient=None, limit=50)["alerts"]
        self.assertEqual([a["id"] for a in all_alerts], [d1["alert_id"], d2["alert_id"]])

        # since_id filtresi yalnızca yeni uyarıyı döndürmeli
        newer = api_mod.get_alerts(since_id=str(d1["alert_id"]), recipient=None, limit=50)["alerts"]
        self.assertEqual(len(newer), 1)
        self.assertEqual(newer[0]["id"], d2["alert_id"])

        # recipient filtresi sadece o çalışanın (veya 'all') uyarılarını döndürmeli
        ayse_alerts = api_mod.get_alerts(since_id=None, recipient="ayse@sirket.com", limit=50)["alerts"]
        self.assertEqual(len(ayse_alerts), 1)
        self.assertEqual(ayse_alerts[0]["recipient"], "ayse@sirket.com")

    def test_feedback_saved_in_train_schema(self):
        fb = FeedbackPayload(
            sender="ik@sirket.com",
            subject="Yıllık izin planlaması hakkında",
            body="Lütfen yıllık izin tarihlerinizi ay sonuna kadar insan kaynaklarına iletiniz.",
            label=0,
            provider="Şirket / Okul Maili",
            recipient="ayse@sirket.com",
            model_pred=1,
            model_proba=0.61,
        )
        body = api_mod.save_feedback(fb)
        self.assertTrue(body["saved"])

        saved_file = api_mod.FEEDBACK_DIR / body["file"]
        self.assertTrue(saved_file.exists())
        items = _extract_json_items(saved_file)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["label"], 0)
        self.assertEqual(items[0]["label_name"], "safe")
        self.assertEqual(items[0]["source"], "Şirket / Okul Maili")

    def test_imap_connector_parses_unseen_and_feeds_analyze(self):
        msg = EmailMessage()
        msg["From"] = "security@bank-alert.xyz"
        msg["Subject"] = "Urgent account verification required"
        msg["Message-ID"] = "<imap-1@test>"
        msg.set_content("Verify your password now: http://login-check.xyz")
        raw_bytes = msg.as_bytes()

        mock_imap = MagicMock()
        mock_imap.uid.side_effect = [
            ("OK", [b"42"]),
            ("OK", [(b"42 (BODY[] {123})", raw_bytes)]),
        ]

        with patch("server.mail_connectors.imaplib.IMAP4_SSL", return_value=mock_imap):
            mails = fetch_unread_imap_mails(
                host="mail.example.edu.tr",
                port=993,
                username="calisan@example.edu.tr",
                password="secret",
            )

        self.assertEqual(len(mails), 1)
        self.assertEqual(mails[0].recipient, "calisan@example.edu.tr")
        self.assertEqual(mails[0].message_id, "<imap-1@test>")

        res = api_mod.analyze_internal(mails[0])
        self.assertIn("is_phishing", res)
        self.assertIn("risk_score", res)

    def test_gmail_and_graph_connectors_transform_and_analyze(self):
        encoded_body = base64.urlsafe_b64encode(
            b"Urgent: click http://phish-login.xyz to reset password"
        ).decode("ascii")

        gmail_list_resp = MagicMock()
        gmail_list_resp.status_code = 200
        gmail_list_resp.json.return_value = {"messages": [{"id": "gm_1"}]}

        gmail_detail_resp = MagicMock()
        gmail_detail_resp.status_code = 200
        gmail_detail_resp.json.return_value = {
            "id": "gm_1",
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": "alerts@verify-now.xyz"},
                    {"name": "Subject", "value": "Password Reset Required"},
                    {"name": "Message-ID", "value": "<gm-1@mail.gmail.com>"},
                    {"name": "Delivered-To", "value": "emp@gmail.com"},
                ],
                "body": {"data": encoded_body},
            },
        }

        with patch("server.mail_connectors.requests.get", side_effect=[gmail_list_resp, gmail_detail_resp]):
            gm_conn = GmailAPIConnector(access_token="fake-gmail-token")
            gm_mails = gm_conn.fetch_new_mails()

        self.assertEqual(len(gm_mails), 1)
        self.assertEqual(gm_mails[0].provider, "Gmail")
        self.assertEqual(gm_mails[0].mail_url, "https://mail.google.com/mail/u/0/#inbox/gm_1")

        graph_resp = MagicMock()
        graph_resp.status_code = 200
        graph_resp.json.return_value = {
            "value": [
                {
                    "id": "ms_1",
                    "internetMessageId": "<ms-1@outlook.com>",
                    "subject": "Verify your Outlook mailbox immediately",
                    "from": {"emailAddress": {"name": "IT Helpdesk", "address": "helpdesk@verify-mail.xyz"}},
                    "toRecipients": [{"emailAddress": {"address": "emp@hotmail.com"}}],
                    "body": {"contentType": "html", "content": "<p>Click <a href='http://bad.xyz'>here</a></p>"},
                    "webLink": "https://outlook.live.com/mail/0/inbox/id/ms_1",
                }
            ]
        }

        with patch("server.mail_connectors.requests.get", return_value=graph_resp):
            ms_conn = MicrosoftGraphMailConnector(access_token="fake-graph-token")
            ms_mails = ms_conn.fetch_new_mails()

        self.assertEqual(len(ms_mails), 1)
        self.assertEqual(ms_mails[0].provider, "Hotmail")
        self.assertEqual(ms_mails[0].mail_url, "https://outlook.live.com/mail/0/inbox/id/ms_1")

        gm_res = api_mod.analyze_internal(gm_mails[0])
        ms_res = api_mod.analyze_internal(ms_mails[0])
        self.assertTrue(gm_res["is_phishing"])
        self.assertTrue(ms_res["is_phishing"])

    def test_asgi_http_roundtrip_with_api_key_header(self):
        async def asgi_call(method: str, path: str, headers: dict | None = None, body_obj: dict | None = None):
            raw_body = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
            raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
            if body_obj is not None:
                raw_headers.append((b"content-type", b"application/json"))
                raw_headers.append((b"content-length", str(len(raw_body)).encode("latin-1")))

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method.upper(),
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": b"",
                "headers": raw_headers,
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8000),
            }
            sent_messages = []
            body_sent = False

            async def receive():
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": raw_body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message):
                sent_messages.append(message)

            await api_mod.app(scope, receive, send)
            status_code = next(m["status"] for m in sent_messages if m["type"] == "http.response.start")
            resp_bytes = b"".join(m.get("body", b"") for m in sent_messages if m["type"] == "http.response.body")
            return status_code, json.loads(resp_bytes.decode("utf-8"))

        async def run_all():
            async with api_mod.lifespan(api_mod.app):
                s_unauth, _ = await asgi_call("GET", "/health")
                self.assertEqual(s_unauth, 401)

                s_health, d_health = await asgi_call("GET", "/health", headers={"X-API-Key": "test-corporate-key"})
                self.assertEqual(s_health, 200)
                self.assertTrue(d_health["model_loaded"])

                s_analyze, d_analyze = await asgi_call(
                    "POST",
                    "/api/v1/analyze",
                    headers={"X-API-Key": "test-corporate-key"},
                    body_obj={
                        "sender": "security@paypa1-verify.xyz",
                        "subject": "Urgent: Verify your password now",
                        "body": "Click http://login-alert.xyz to prevent account suspension",
                        "provider": "Gmail",
                        "recipient": "personel@sirket.com",
                        "message_id": "<asgi-test-1>",
                    },
                )
                self.assertEqual(s_analyze, 200)
                self.assertTrue(d_analyze["is_phishing"])

                s_alerts, d_alerts = await asgi_call("GET", "/api/v1/alerts", headers={"X-API-Key": "test-corporate-key"})
                self.assertEqual(s_alerts, 200)
                self.assertEqual(len(d_alerts["alerts"]), 1)
                self.assertEqual(d_alerts["alerts"][0]["target_url"], "https://mail.google.com/mail/u/0/#inbox")

        asyncio.run(run_all())


if __name__ == "__main__":
    unittest.main()
