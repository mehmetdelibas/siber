from datetime import datetime
import json
from pathlib import Path
import joblib
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
from sklearn.model_selection import train_test_split
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.svm import LinearSVC

DATA_DIR = Path("data")
FEEDBACK_DIR = Path("data/feedback")
ARCHIVE_DIR = Path("data/feedback_archive")
ARCHIVE_FILE = ARCHIVE_DIR / "all_feedback.json"
MODEL_DIR = Path("models")
MODEL_DIR.mkdir(exist_ok=True)

# Kullanici geri bildirimlerinin egitim setindeki agirlik carpani (data leakage onlemek icin sadece X_train'e uygulanir)
FEEDBACK_REPEAT = 5

KATEGORI_MAP = {
    "oltalama": 1,
    "phishing": 1,
    "guvenilir": 0,
    "güvenilir": 0,
    "safe": 0,
}


def extract_text(df: pd.DataFrame) -> pd.Series:
    if "text_combined" in df.columns:
        return df["text_combined"].fillna("").astype(str).str.strip()

    parts = []
    for col in ["sender", "subject", "body", "urls", "konu", "icerik"]:
        if col in df.columns:
            parts.append(df[col].fillna("").astype(str))

    if not parts:
        return pd.Series([""] * len(df), index=df.index)

    combined = parts[0]
    for p in parts[1:]:
        combined = combined + " " + p
    return combined.str.strip()


def extract_labels(df: pd.DataFrame) -> pd.Series:
    if "label" in df.columns:
        return pd.to_numeric(df["label"], errors="coerce")

    if "kategori" in df.columns:
        normalized = df["kategori"].fillna("").astype(str).str.strip().str.lower()
        return normalized.map(KATEGORI_MAP)

    return pd.Series([float("nan")] * len(df), index=df.index)


def clean_text(text: str) -> str:
    if not text:
        return ""
    return " ".join(str(text).split()).strip()


def make_dedup_key(item: dict) -> str:
    combined = clean_text(
        f"{item.get('sender', '')} {item.get('subject', '')} {item.get('body', '')}"
    ).lower()
    if combined:
        return combined
    return str(item.get("id", "")).strip()


def _extract_json_items(json_path: Path) -> list[dict]:
    with json_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return [item for item in data["items"] if isinstance(item, dict)]
    return []


def _deduplicate_feedback_items(items: list[dict]) -> list[dict]:
    # Ayni icerikte kayit varsa son gelen kaydi (ve guncel etiketi) korur
    deduped: dict[str, dict] = {}
    for item in items:
        key = make_dedup_key(item)
        if not key:
            continue
        if key in deduped:
            deduped.pop(key)
        deduped[key] = item
    return list(deduped.values())


def load_csv_datasets() -> pd.DataFrame:
    frames = []
    for csv_path in sorted(DATA_DIR.rglob("*.csv")):
        df = pd.read_csv(csv_path, low_memory=False)
        labels = extract_labels(df)
        if labels.isna().all():
            print(f"Atlandi (etiket kolonu bulunamadi): {csv_path.name}")
            continue

        texts = extract_text(df).map(clean_text)

        temp = pd.DataFrame({
            "source_file": csv_path.name,
            "text": texts,
            "label": labels
        }).dropna(subset=["label"])

        temp["label"] = temp["label"].astype(int)
        temp = temp[temp["label"].isin([0, 1])]
        temp = temp[temp["text"].str.len() > 15]
        frames.append(temp)
        print(f"Yuklendi: {csv_path.name:22s} -> {len(temp):6d} satir")

    if not frames:
        raise RuntimeError("Hicbir CSV dosyasi yuklenemedi. data/ klasorunu kontrol et.")

    return pd.concat(frames, ignore_index=True)


def load_feedback_dataset() -> pd.DataFrame:
    raw_items: list[dict] = []

    if ARCHIVE_FILE.exists():
        raw_items.extend(_extract_json_items(ARCHIVE_FILE))

    if FEEDBACK_DIR.exists():
        for json_path in sorted(FEEDBACK_DIR.glob("*.json")):
            raw_items.extend(_extract_json_items(json_path))

    if not raw_items:
        return pd.DataFrame(columns=["source_file", "text", "label"])

    clean_items = _deduplicate_feedback_items(raw_items)
    rows = []
    for item in clean_items:
        if "label" not in item:
            continue
        label_val = pd.to_numeric(item["label"], errors="coerce")
        if pd.isna(label_val) or int(label_val) not in (0, 1):
            continue

        combined = clean_text(
            f"{item.get('sender', '')} {item.get('subject', '')} {item.get('body', '')}"
        )
        if len(combined) > 5:
            rows.append({
                "source_file": "all_feedback.json",
                "text": combined,
                "label": int(label_val)
            })

    if not rows:
        return pd.DataFrame(columns=["source_file", "text", "label"])

    fb_df = pd.DataFrame(rows).drop_duplicates(subset=["text"], keep="last").reset_index(drop=True)
    print(f"Geri bildirimlerden {len(raw_items)} ham kayit okundu, {len(fb_df)} tekil ornek hazirlandi.")
    return fb_df


def archive_processed_feedback() -> None:
    if not FEEDBACK_DIR.exists():
        return

    json_files = sorted(FEEDBACK_DIR.glob("*.json"))
    if not json_files:
        return

    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    merged_items: list[dict] = []
    if ARCHIVE_FILE.exists():
        merged_items.extend(_extract_json_items(ARCHIVE_FILE))

    before_count = len(merged_items)
    new_raw_count = 0
    for json_path in json_files:
        items = _extract_json_items(json_path)
        merged_items.extend(items)
        new_raw_count += len(items)

    final_items = _deduplicate_feedback_items(merged_items)
    removed_dups = (before_count + new_raw_count) - len(final_items)

    with ARCHIVE_FILE.open("w", encoding="utf-8") as f:
        json.dump(final_items, f, ensure_ascii=False, indent=2)

    for json_path in json_files:
        json_path.unlink()

    print(
        f"Arsiv guncellendi ({ARCHIVE_FILE}): yeni okunan={new_raw_count}, "
        f"temizlenen duplicate={removed_dups}, toplam tekil kayit={len(final_items)}."
    )


def build_features() -> FeatureUnion:
    # Kelime (1-2 gram) ve karakter (3-5 gram) TF-IDF ozelliklerini birlestirir
    return FeatureUnion([
        (
            "word_tfidf",
            TfidfVectorizer(
                max_features=30000,
                ngram_range=(1, 2),
                stop_words="english",
                sublinear_tf=True
            )
        ),
        (
            "char_tfidf",
            TfidfVectorizer(
                analyzer="char_wb",
                max_features=30000,
                ngram_range=(3, 5),
                sublinear_tf=True
            )
        )
    ])


def main():
    csv_df = load_csv_datasets()
    fb_df = load_feedback_dataset()

    # Geri bildirimde yeniden etiketlenen metinler varsa CSV'deki eski kopyasini cikar
    if not fb_df.empty:
        fb_texts = set(fb_df["text"])
        csv_df = csv_df[~csv_df["text"].isin(fb_texts)]

    csv_df = csv_df.drop_duplicates(subset=["text"]).reset_index(drop=True)
    print(f"\nCSV tekil satir: {len(csv_df)}")
    print("CSV sinif dagilimi (0=Safe, 1=Phishing):")
    print(csv_df["label"].value_counts())

    X_train, X_test, y_train, y_test = train_test_split(
        csv_df["text"],
        csv_df["label"],
        test_size=0.2,
        random_state=42,
        stratify=csv_df["label"]
    )

    # Geri bildirim verilerini sadece egitim setine ekle (test setini kirletmeden)
    if not fb_df.empty:
        fb_train_df = pd.concat([fb_df] * FEEDBACK_REPEAT, ignore_index=True)
        X_train = pd.concat([X_train, fb_train_df["text"]], ignore_index=True)
        y_train = pd.concat([y_train, fb_train_df["label"]], ignore_index=True)
        print(f"Egitim setine {len(fb_train_df)} geri bildirim satiri eklendi (x{FEEDBACK_REPEAT}).")

    candidates = {
        "LogisticRegression": Pipeline([
            ("features", build_features()),
            ("clf", LogisticRegression(max_iter=1000, class_weight="balanced"))
        ]),
        "MultinomialNB": Pipeline([
            ("features", build_features()),
            ("clf", MultinomialNB(alpha=0.3))
        ]),
        "CalibratedLinearSVC": Pipeline([
            ("features", build_features()),
            ("clf", CalibratedClassifierCV(
                estimator=LinearSVC(class_weight="balanced", random_state=42),
                cv=3,
                method="sigmoid"
            ))
        ])
    }

    best_name = None
    best_f1 = -1.0
    best_pipeline = None

    for name, pipe in candidates.items():
        pipe.fit(X_train, y_train)
        preds = pipe.predict(X_test)
        acc = accuracy_score(y_test, preds)
        f1 = f1_score(y_test, preds)
        cm = confusion_matrix(y_test, preds)

        print(f"\n================ {name} ================")
        print(f"Accuracy : {acc:.4f}")
        print(f"F1-Score : {f1:.4f}")
        print("Confusion Matrix [TN FP / FN TP]:")
        print(cm)
        print(classification_report(y_test, preds, target_names=["Safe (0)", "Phishing (1)"], digits=4))

        if f1 > best_f1:
            best_f1 = f1
            best_name = name
            best_pipeline = pipe

    output_path = MODEL_DIR / "phishing_pipeline.pkl"
    joblib.dump(best_pipeline, output_path)
    print(f"\nEn iyi model ({best_name}, F1={best_f1:.4f}) su dosyaya kaydedildi: {output_path}")

    archive_processed_feedback()


if __name__ == "__main__":
    main()