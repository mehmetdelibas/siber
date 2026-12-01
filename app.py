import email
from email.header import decode_header
import html
import math
from pathlib import Path
import re
import joblib
import streamlit as st

st.set_page_config(page_title="MailGuard — Phishing Inbox", layout="wide")
MODEL_PATH = Path("models/phishing_pipeline.pkl")

if "mails" not in st.session_state:
    st.session_state.mails = []
    st.session_state.selected_id = None


@st.cache_resource
def load_model():
    return joblib.load(MODEL_PATH)


def decode_mime_header(raw_value: str) -> str:
    if not raw_value:
        return ""
    parts = decode_header(raw_value)
    decoded_chunks = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            decoded_chunks.append(chunk.decode(charset or "utf-8", errors="ignore"))
        else:
            decoded_chunks.append(chunk)
    return "".join(decoded_chunks).strip()


def clean_text_for_model(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    # Style/script bloklari ve HTML etiketlerini temizle
    text = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    # Uzun takip linklerini tek belirtece indirge (URL gurultusunu onler)
    text = re.sub(r"https?://\S+|www\.\S+", " URL ", text)
    # Fazla bosluklari duzenle
    text = re.sub(r"\s+", " ", text).strip()
    return text


def score_to_prob(margin: float) -> float:
    clamped = max(min(margin, 20.0), -20.0)
    return 1.0 / (1.0 + math.exp(-clamped))


def predict_mail(model, sender: str, subject: str, body: str):
    cleaned_sender = clean_text_for_model(sender)
    cleaned_subject = clean_text_for_model(subject)
    cleaned_body = clean_text_for_model(body)
    full_text = f"{cleaned_sender} {cleaned_subject} {cleaned_body}".strip()

    pred = int(model.predict([full_text])[0])

    if hasattr(model, "predict_proba"):
        proba = float(model.predict_proba([full_text])[0][1])
    elif hasattr(model, "decision_function"):
        margin = float(model.decision_function([full_text])[0])
        proba = score_to_prob(margin)
    else:
        proba = float(pred)

    return pred, proba


def parse_eml_bytes(raw_bytes: bytes):
    msg = email.message_from_bytes(raw_bytes)
    sender = decode_mime_header(msg.get("From", "unknown@sender.com"))
    subject = decode_mime_header(msg.get("Subject", "(Konu Yok)"))
    body_text = ""

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition", ""))
            if content_type == "text/plain" and "attachment" not in disposition:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_text = payload.decode(charset, errors="ignore")
                    break
        if not body_text:
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        body_text = clean_text_for_model(payload.decode(charset, errors="ignore"))
                        break
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            body_text = payload.decode(charset, errors="ignore")

    return sender, subject, body_text.strip()


st.title("MailGuard — Yapay Zeka Destekli Gelen Kutusu")
st.caption("Model: TF-IDF (1-2 gram) + LinearSVC | 164.501 tekil e-posta ile eğitildi")

if not MODEL_PATH.exists():
    st.error("`models/phishing_pipeline.pkl` bulunamadı. Önce `python src/train.py` çalıştır.")
    st.stop()

model = load_model()

with st.expander("Yeni E-posta Yapıştır veya .eml Dosyası Yükle", expanded=True):
    col_left, col_right = st.columns([2, 1])

    with col_right:
        uploaded_eml = st.file_uploader(".eml dosyası yükle", type=["eml"])
        default_sender = ""
        default_subject = ""
        default_body = ""
        if uploaded_eml is not None:
            default_sender, default_subject, default_body = parse_eml_bytes(uploaded_eml.getvalue())

    with col_left:
        in_sender = st.text_input("Gönderen", value=default_sender, placeholder="ornek@domain.com")
        in_subject = st.text_input("Konu", value=default_subject, placeholder="E-posta konusu")
        in_body = st.text_area("E-posta İçeriği", value=default_body, height=130, placeholder="E-posta metnini buraya yapıştırın...")

    btn_col1, btn_col2 = st.columns([1, 4])
    with btn_col1:
        submit_clicked = st.button("Analiz Et ve Ekle", type="primary")
    with btn_col2:
        if st.session_state.mails and st.button("Gelen Kutusunu Temizle"):
            st.session_state.mails = []
            st.session_state.selected_id = None
            st.rerun()

    if submit_clicked:
        if not (in_sender.strip() or in_subject.strip() or in_body.strip()):
            st.warning("Lütfen analiz için bir e-posta metni girin veya .eml dosyası yükleyin.")
        else:
            new_id = (max(m["id"] for m in st.session_state.mails) + 1) if st.session_state.mails else 1
            st.session_state.mails.insert(0, {
                "id": new_id,
                "sender": in_sender.strip() or "unknown@sender.com",
                "subject": in_subject.strip() or "(Konu Yok)",
                "body": in_body.strip()
            })
            st.session_state.selected_id = new_id
            st.rerun()

if not st.session_state.mails:
    st.info("Gelen kutusu şu an boş. Yukarıdan bir `.eml` dosyası yükleyin veya e-posta içeriği yapıştırıp **Analiz Et ve Ekle** butonuna basın.")
    st.stop()

inbox_col, detail_col = st.columns([1.15, 1.85])

with inbox_col:
    st.subheader(f"Gelen Kutusu ({len(st.session_state.mails)})")
    for mail_item in st.session_state.mails:
        pred, proba = predict_mail(model, mail_item["sender"], mail_item["subject"], mail_item["body"])
        status_tag = "PHISHING" if pred == 1 else "SAFE"
        btn_text = f"[{status_tag} %{proba * 100:.0f}] {mail_item['subject']}\n{mail_item['sender']}"
        if st.button(btn_text, key=f"mail_{mail_item['id']}", use_container_width=True):
            st.session_state.selected_id = mail_item["id"]
            st.rerun()

with detail_col:
    st.subheader("E-posta Detayı ve Risk Analizi")
    selected = next(
        (m for m in st.session_state.mails if m["id"] == st.session_state.selected_id),
        st.session_state.mails[0]
    )
    pred, proba = predict_mail(model, selected["sender"], selected["subject"], selected["body"])

    if pred == 1:
        st.error(f"Kimlik Avı (Phishing) Tespit Edildi — Risk Skoru: %{proba * 100:.1f}")
    else:
        st.success(f"Güvenli E-posta (Safe) — Phishing Olasılığı: %{proba * 100:.1f}")

    st.progress(min(max(proba, 0.0), 1.0))
    st.markdown(f"**Gönderen:** `{selected['sender']}`")
    st.markdown(f"**Konu:** {selected['subject']}")
    st.divider()
    st.text(selected["body"] if selected["body"] else "(Boş içerik)")