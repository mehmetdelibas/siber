from contextlib import asynccontextmanager, closing
from datetime import datetime
import hashlib
import hmac
import html
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Optional
import uuid

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
import joblib

from server.schemas import AlertItem, AnalyzeResponse, FeedbackPayload, MailPayload

MODEL_PATH = Path(os.getenv("BITPHISHDER_MODEL_PATH", "models/phishing_pipeline.pkl"))
FEEDBACK_DIR = Path(os.getenv("BITPHISHDER_FEEDBACK_DIR", "data/feedback"))
ALERTS_DB_PATH = Path(os.getenv("BITPHISHDER_ALERTS_DB", "data/alerts.db"))
DEFAULT_API_KEY = "bitphishder-local-key"

MODEL = None
_MODEL_LOCK = threading.Lock()
_WORKER_STOP_EVENT = threading.Event()
_WORKER_THREADS: list[threading.Thread] = []


def get_expected_api_key() -> str:
    return os.getenv("BITPHISHDER_API_KEY", DEFAULT_API_KEY)


def verify_api_key(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")) -> str:
    expected = get_expected_api_key()
    if not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Geçersiz veya eksik X-API-Key",
        )
    return x_api_key


def clean_text_for_model(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"https?://\S+|www\.\S+", " URL ", text)
    return re.sub(r"\s+", " ", text).strip()


def score_to_prob(margin: float) -> float:
    clamped = max(min(margin, 20.0), -20.0)
    return 1.0 / (1.0 + math.exp(-clamped))


def resolve_target_url(
    provider: str,
    mail_url: Optional[str] = None,
    recipient: Optional[str] = None,
) -> str:
    """Sağlayıcı ve varsa spesifik mail bağlantısına göre hedef webmail URL'si üretir."""
    if mail_url and mail_url.strip().startswith(("http://", "https://")):
        return mail_url.strip()

    prov = (provider or "").lower()
    rec = (recipient or "").lower()

    if "gmail" in prov or rec.endswith("@gmail.com"):
        return "https://mail.google.com/mail/u/0/#inbox"

    if "hotmail" in prov or "live" in prov or rec.endswith(("@hotmail.com", "@live.com", "@outlook.com")):
        return "https://outlook.live.com/mail/0/inbox"

    if "outlook" in prov or "office" in prov or "graph" in prov or "microsoft" in prov:
        return "https://outlook.office.com/mail/inbox"

    corporate_url = os.getenv("CORPORATE_WEBMAIL_URL", "https://stu.karaelmas.edu.tr/")
    if any(k in prov for k in ("okul", "şirket", "sirket", "kurum", "edu", "beun", "karaelmas", "imap", "webmail")):
        return corporate_url

    return corporate_url


class AlertStore:
    """SQLite tabanlı, tekilleştirilmiş ve kronolojik phishing uyarı kuyruğu."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_uid TEXT NOT NULL,
                    dedup_key TEXT NOT NULL UNIQUE,
                    provider TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    risk_score REAL NOT NULL,
                    probability REAL NOT NULL,
                    message_id TEXT,
                    mail_url TEXT,
                    target_url TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_recipient ON alerts (recipient)")
            conn.commit()

    @staticmethod
    def build_dedup_key(payload: MailPayload) -> str:
        rec_norm = (payload.recipient or "all").strip().lower()
        if payload.message_id and payload.message_id.strip():
            return f"msgid:{payload.message_id.strip().lower()}|{rec_norm}"
        raw = "|".join(
            [
                rec_norm,
                (payload.sender or "").strip().lower(),
                (payload.subject or "").strip().lower(),
                clean_text_for_model(payload.body)[:300].lower(),
            ]
        )
        digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()
        return f"hash:{digest}"

    def add_alert(self, payload: MailPayload, proba: float, target_url: str) -> int:
        dedup_key = self.build_dedup_key(payload)
        alert_uid = str(uuid.uuid4())
        recipient = (payload.recipient or "all").strip() or "all"
        created_at = datetime.now().isoformat()
        risk_score = round(proba * 100, 1)
        prob_rounded = round(proba, 4)

        with self._lock, closing(self._connect()) as conn:
            existing = conn.execute(
                "SELECT id FROM alerts WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
            if existing is not None:
                return int(existing["id"])

            cur = conn.execute(
                """
                INSERT INTO alerts (
                    alert_uid, dedup_key, provider, recipient, sender, subject,
                    risk_score, probability, message_id, mail_url, target_url, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert_uid,
                    dedup_key,
                    payload.provider,
                    recipient,
                    payload.sender,
                    payload.subject,
                    risk_score,
                    prob_rounded,
                    payload.message_id,
                    payload.mail_url,
                    target_url,
                    created_at,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def get_alerts(
        self,
        since_id: Optional[str] = None,
        recipient: Optional[str] = None,
        limit: int = 50,
    ) -> list[dict]:
        with self._lock, closing(self._connect()) as conn:
            since_num = 0
            if since_id is not None and str(since_id).strip():
                raw_since = str(since_id).strip()
                if raw_since.isdigit():
                    since_num = int(raw_since)
                else:
                    row = conn.execute(
                        "SELECT id FROM alerts WHERE alert_uid = ?",
                        (raw_since,),
                    ).fetchone()
                    since_num = int(row["id"]) if row is not None else 0

            params: list = [since_num]
            query = (
                "SELECT id, alert_uid, provider, recipient, sender, subject, "
                "risk_score, probability, message_id, mail_url, target_url, created_at "
                "FROM alerts WHERE id > ?"
            )
            if recipient and recipient.strip():
                query += " AND (LOWER(recipient) = LOWER(?) OR LOWER(recipient) = 'all' OR recipient = '')"
                params.append(recipient.strip())

            query += " ORDER BY id ASC LIMIT ?"
            params.append(max(1, min(limit, 200)))

            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]


ALERT_STORE = AlertStore(ALERTS_DB_PATH)


def load_pipeline_model():
    global MODEL
    with _MODEL_LOCK:
        if MODEL is not None:
            return MODEL
        if not MODEL_PATH.exists():
            raise RuntimeError(f"Model bulunamadı: {MODEL_PATH}. Önce `python src/train.py` çalıştır.")
        MODEL = joblib.load(MODEL_PATH)
        return MODEL


def run_prediction(sender: str, subject: str, body: str) -> tuple[int, float]:
    model = MODEL if MODEL is not None else load_pipeline_model()
    full_text = (
        f"{clean_text_for_model(sender)} "
        f"{clean_text_for_model(subject)} "
        f"{clean_text_for_model(body)}"
    ).strip()

    pred = int(model.predict([full_text])[0])
    if hasattr(model, "predict_proba"):
        proba = float(model.predict_proba([full_text])[0][1])
    elif hasattr(model, "decision_function"):
        margin = float(model.decision_function([full_text])[0])
        proba = score_to_prob(margin)
    else:
        proba = float(pred)
    return pred, proba


def analyze_internal(payload: MailPayload) -> dict:
    """E-postayı modelden geçirir; phishing tespit edilirse uyarı kuyruğuna ekler."""
    pred, proba = run_prediction(payload.sender, payload.subject, payload.body)
    is_phishing = bool(pred == 1)
    target_url = resolve_target_url(payload.provider, payload.mail_url, payload.recipient)

    alert_id: Optional[int] = None
    if is_phishing:
        alert_id = ALERT_STORE.add_alert(payload, proba, target_url)

    return {
        "is_phishing": is_phishing,
        "label": pred,
        "risk_score": round(proba * 100, 1),
        "probability": round(proba, 4),
        "provider": payload.provider,
        "alert_id": alert_id,
        "target_url": target_url if is_phishing else None,
    }


def _start_background_workers() -> None:
    _WORKER_STOP_EVENT.clear()
    from server.mail_connectors import start_enabled_background_workers

    threads = start_enabled_background_workers(analyze_internal, stop_event=_WORKER_STOP_EVENT)
    _WORKER_THREADS.extend(threads)


def _stop_background_workers() -> None:
    _WORKER_STOP_EVENT.set()
    for t in _WORKER_THREADS:
        if t.is_alive():
            t.join(timeout=2.0)
    _WORKER_THREADS.clear()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    load_pipeline_model()
    _start_background_workers()
    try:
        yield
    finally:
        _stop_background_workers()


app = FastAPI(
    title="BitPhishder Kurumsal API",
    version="1.1.0",
    dependencies=[Depends(verify_api_key)],
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model_loaded": MODEL is not None,
        "alerts_db": str(ALERTS_DB_PATH),
    }


@app.post("/api/v1/analyze", response_model=AnalyzeResponse)
def analyze_mail(payload: MailPayload):
    return analyze_internal(payload)


@app.get("/api/v1/alerts")
def get_alerts(
    since_id: Optional[str] = Query(default=None),
    recipient: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    alerts = ALERT_STORE.get_alerts(since_id=since_id, recipient=recipient, limit=limit)
    return {"alerts": alerts}


@app.post("/api/v1/feedback")
def save_feedback(payload: FeedbackPayload):
    if payload.label not in (0, 1):
        raise HTTPException(status_code=400, detail="label değeri 0 veya 1 olmalıdır.")

    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_path = FEEDBACK_DIR / f"api_feedback_{stamp}.json"
    record = {
        "id": str(uuid.uuid4()),
        "source": payload.provider,
        "sender": payload.sender,
        "subject": payload.subject,
        "body": payload.body,
        "label": int(payload.label),
        "label_name": "safe" if payload.label == 0 else "phishing",
        "model_pred": payload.model_pred,
        "model_proba": payload.model_proba,
        "recipient": payload.recipient,
        "created_at": datetime.now().isoformat(),
    }
    with out_path.open("w", encoding="utf-8") as f:
        json.dump([record], f, ensure_ascii=False, indent=2)
    return {"saved": True, "file": out_path.name}