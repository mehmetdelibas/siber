// Shared Offline TF-IDF + Linear Model Engine for BitPhishder (popup.js & background.js)
(function (globalScope) {
  let cachedModel = null;
  let cachedStopWords = new Set();

  async function loadModel() {
    if (cachedModel) return cachedModel;
    const url = chrome.runtime.getURL("model_weights.json");
    const res = await fetch(url);
    cachedModel = await res.json();
    cachedStopWords = new Set(cachedModel.stop_words || []);
    return cachedModel;
  }

  function cleanText(text) {
    if (!text) return "";
    return String(text)
      .replace(/<[^>]+>/g, " ")
      .replace(/https?:\/\/\S+|www\.\S+/gi, " URL ")
      .toLowerCase();
  }

  function tokenize(text) {
    const matches = text.match(/[\p{L}\p{N}_]{2,}/gu) || [];
    return matches.filter((tok) => !cachedStopWords.has(tok));
  }

  function extractNgrams(tokens, maxN) {
    const ngrams = [];
    for (let i = 0; i < tokens.length; i++) {
      ngrams.push(tokens[i]);
      if (maxN >= 2 && i + 1 < tokens.length) {
        ngrams.push(`${tokens[i]} ${tokens[i + 1]}`);
      }
    }
    return ngrams;
  }

  function predictLocal(sender, subject, body, model) {
    const rawCombined = `${sender || ""} ${subject || ""} ${body || ""}`;
    const cleaned = cleanText(rawCombined);
    const tokens = tokenize(cleaned);
    const maxN = (model.meta && model.meta.ngram_range && model.meta.ngram_range[1]) || 2;
    const sublinearTf = Boolean(model.meta && model.meta.sublinear_tf);
    const terms = extractNgrams(tokens, maxN);

    const tfMap = new Map();
    for (const term of terms) {
      if (Object.prototype.hasOwnProperty.call(model.weights, term)) {
        tfMap.set(term, (tfMap.get(term) || 0) + 1);
      }
    }

    let normSq = 0;
    const tfidfEntries = [];

    for (const [term, count] of tfMap.entries()) {
      const [idf, coef] = model.weights[term];
      const tf = sublinearTf ? 1 + Math.log(count) : count;
      const tfidf = tf * idf;
      normSq += tfidf * tfidf;
      tfidfEntries.push({ term, tfidf, coef });
    }

    const l2Norm = Math.sqrt(normSq) || 1.0;

    let margin = model.intercept;
    const contributions = [];

    for (const item of tfidfEntries) {
      const normalizedVal = item.tfidf / l2Norm;
      const contrib = normalizedVal * item.coef;
      margin += contrib;
      contributions.push({ term: item.term, contrib });
    }

    const clamped = Math.max(Math.min(margin, 20), -20);
    const proba = 1.0 / (1.0 + Math.exp(-clamped));
    const isPhishing = margin > 0;

    contributions.sort((a, b) => Math.abs(b.contrib) - Math.abs(a.contrib));
    const topReasons = contributions.slice(0, 4).map((c) => c.term);

    return {
      isPhishing,
      proba,
      margin,
      topReasons,
      source: "Offline JS ML"
    };
  }

  globalScope.BitPhishderML = {
    loadModel,
    predictLocal
  };
})(typeof self !== "undefined" ? self : window);
