import json
from pathlib import Path
import joblib
import numpy as np

MODEL_PATH = Path("models/phishing_pipeline.pkl")
OUT_PATH = Path("extension/model_weights.json")


def find_word_vectorizer(pipeline):
    for _, step in pipeline.steps:
        if hasattr(step, "transformer_list"):
            for name, trans in step.transformer_list:
                if name == "word_tfidf" and hasattr(trans, "vocabulary_") and hasattr(trans, "idf_"):
                    return trans
        elif hasattr(step, "vocabulary_") and hasattr(step, "idf_"):
            return step
    raise ValueError("Pipeline icinde kelime TF-IDF vektorlestiricisi bulunamadi.")


def extract_linear_weights(clf, word_feature_count: int):
    # CalibratedClassifierCV icindeki katlanmis modellerin ortalamasini alir
    if hasattr(clf, "calibrated_classifiers_"):
        coefs = []
        intercepts = []
        for cal in clf.calibrated_classifiers_:
            est = getattr(cal, "estimator", None) or getattr(cal, "base_estimator", None)
            if est is not None and hasattr(est, "coef_"):
                coefs.append(np.asarray(est.coef_[0], dtype=float))
                intercepts.append(float(est.intercept_[0]))
        if not coefs:
            raise ValueError("CalibratedClassifierCV icinde coef_ bulunan estimator bulunamadi.")
        coef_full = np.mean(coefs, axis=0)
        intercept = float(np.mean(intercepts))
        return coef_full[:word_feature_count], intercept

    if hasattr(clf, "coef_") and hasattr(clf, "intercept_"):
        coef_full = np.asarray(clf.coef_[0], dtype=float)
        intercept = float(clf.intercept_[0])
        return coef_full[:word_feature_count], intercept

    # MultinomialNB gibi coef_ icermeyen modellerde feature_log_prob_ farkini yaklasik agirlik olarak kullan
    if hasattr(clf, "feature_log_prob_") and clf.feature_log_prob_.shape[0] >= 2:
        log_odds = clf.feature_log_prob_[1] - clf.feature_log_prob_[0]
        intercept = float(getattr(clf, "class_log_prior_", [0.0, 0.0])[1] - getattr(clf, "class_log_prior_", [0.0, 0.0])[0])
        return np.asarray(log_odds[:word_feature_count], dtype=float), intercept

    raise ValueError(f"Desteklenmeyen siniflandirici tipi: {type(clf).__name__}")


def export_pipeline(max_exported_features: int = 20000):
    if not MODEL_PATH.exists():
        raise FileNotFoundError(f"{MODEL_PATH} bulunamadı. Önce `python src/train.py` çalıştırmalısın.")

    pipeline = joblib.load(MODEL_PATH)

    vectorizer = find_word_vectorizer(pipeline)
    classifier = None
    for _, step in pipeline.steps:
        if hasattr(step, "calibrated_classifiers_") or hasattr(step, "coef_") or hasattr(step, "feature_log_prob_"):
            classifier = step

    if classifier is None:
        raise ValueError("Pipeline icinde gecerli bir siniflandirici bulunamadi.")

    vocab = vectorizer.vocabulary_
    idf = vectorizer.idf_
    coef, intercept = extract_linear_weights(classifier, len(vocab))

    usable_len = min(len(vocab), len(idf), len(coef))
    if max_exported_features and usable_len > max_exported_features:
        top_indices = set(np.argsort(np.abs(coef[:usable_len]))[-max_exported_features:].tolist())
    else:
        top_indices = set(range(usable_len))

    # { "kelime_veya_bigram": [idf_degeri, agirlik_katsayisi] }
    weights = {}
    for term, idx in vocab.items():
        if idx < usable_len and idx in top_indices:
            weights[term] = [
                round(float(idf[idx]), 6),
                round(float(coef[idx]), 6)
            ]

    stop_words = sorted(list(vectorizer.get_stop_words())) if vectorizer.get_stop_words() else []

    payload = {
        "meta": {
            "ngram_range": list(vectorizer.ngram_range),
            "sublinear_tf": bool(getattr(vectorizer, "sublinear_tf", False)),
            "norm": vectorizer.norm or "l2",
            "classifier_type": type(classifier).__name__,
            "feature_count": len(weights)
        },
        "intercept": round(intercept, 6),
        "stop_words": stop_words,
        "weights": weights
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    size_kb = OUT_PATH.stat().st_size / 1024
    print(f"Başarılı! {len(weights)} özellik ({payload['meta']['classifier_type']}) -> {OUT_PATH} ({size_kb:.1f} KB).")


if __name__ == "__main__":
    export_pipeline()