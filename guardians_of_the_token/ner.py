"""Optional local named-entity model for the privacy guard.

A quantized PII token classifier (``gravitee-io/bert-small-pii-detection``,
Apache-2.0, ~29 MB) run through onnxruntime on CPU, the same stack as the
prompt guard's embeddings. It was picked over a general news NER model and
four other PII models with ``bench/pii_model_eval.py``: best recall on names
and addresses in prose and code, one false hit in 25 lines of dev output, and
~30 ms per 4,000 characters. It is
opt-in (``privacy_guard.ner_enabled``) and downloaded on request with
``guardians privacy scan --ner`` or
``python -m guardians_of_the_token.ner --download``. When it is missing,
``detect`` raises ``NerUnavailable`` and the privacy guard uses rules only.
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

import numpy as np

from guardians_of_the_token import _tokenizer
from guardians_of_the_token.embeddings import _MODELS_DIR

NER_DIR = _MODELS_DIR / "pii-ner"
_REPO = "https://huggingface.co/gravitee-io/bert-small-pii-detection/resolve/main"
NER_FILES = {
    "model.onnx": f"{_REPO}/model.quant.onnx",
    "tokenizer.json": f"{_REPO}/tokenizer.json",
    "config.json": f"{_REPO}/config.json",
}
MAX_TOKENS = 512
CHUNK_CHARS = 1_500  # well under 512 word pieces for most text

# Model label (after B-/I-) -> privacy kind. Labels left out (URL, IP_ADDRESS,
# DATE_TIME, NRP, TITLE, ...) would redact normal dev output; emails, phones,
# cards and SSNs are left to the rules.
LABEL_KINDS = {
    "PERSON": "person",
    "LOCATION": "location",
    "ORGANIZATION": "organization",
    "US_PASSPORT": "passport",
    "US_DRIVER_LICENSE": "drivers_license",
    "IBAN_CODE": "iban",
    "US_BANK_NUMBER": "bank_account",
    "US_ITIN": "tax_id",
}


class NerUnavailable(RuntimeError):
    """The NER model or its runtime is not installed."""


def ensure_ner_model() -> Path:
    NER_DIR.mkdir(parents=True, exist_ok=True)
    for name, url in NER_FILES.items():
        path = NER_DIR / name
        if path.exists() and path.stat().st_size > 0:
            continue
        tmp = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(url) as resp, tmp.open("wb") as out:
            out.write(resp.read())
        tmp.replace(path)
    return NER_DIR


def is_installed() -> bool:
    return all((NER_DIR / name).exists() for name in NER_FILES)


_loaded = None


def _load():
    global _loaded
    if _loaded is not None:
        return _loaded
    if not is_installed():
        raise NerUnavailable(
            f"NER model not found under {NER_DIR}. Run `guardians privacy scan --ner` to download it."
        )
    try:
        import onnxruntime as ort
        import tokenizers  # noqa: F401 -- fail here with install advice, not in _tokenizer.load
    except ImportError as exc:
        raise NerUnavailable("onnxruntime and tokenizers are required for NER.") from exc

    tok = _tokenizer.load(NER_DIR / "tokenizer.json", max_length=MAX_TOKENS, pad=False)
    sess = ort.InferenceSession(str(NER_DIR / "model.onnx"), providers=["CPUExecutionProvider"])
    id2label = {int(k): v for k, v in json.loads((NER_DIR / "config.json").read_text())["id2label"].items()}
    _loaded = (sess, tok, id2label, {i.name for i in sess.get_inputs()})
    return _loaded


def _chunks(text: str):
    """Split on line ends near CHUNK_CHARS so entities are rarely cut."""
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            cut = text.rfind("\n", start, end)
            if cut > start:
                end = cut + 1
        yield start, text[start:end]
        start = end


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - logits.max(axis=-1, keepdims=True)
    exp = np.exp(shifted)
    return exp / exp.sum(axis=-1, keepdims=True)


def _entities(offsets, labels, scores, base: int):
    """Group B-/I- word pieces into (kind, start, end, score) spans."""
    out = []
    current = None
    for (start, end), label, score in zip(offsets, labels, scores):
        if start == end:  # [CLS], [SEP], padding
            continue
        prefix, _, tag = label.partition("-")
        kind = LABEL_KINDS.get(tag)
        if kind and current and current[0] == kind and (prefix == "I" or start == current[2]):
            current[2] = end
            current[3].append(score)
            continue
        if current:
            out.append(current)
            current = None
        if kind:
            current = [kind, start, end, [score]]
    if current:
        out.append(current)
    # Mean over word pieces: one unsure piece ("##riya") should not sink a confident name.
    return [(k, base + s, base + e, float(sum(sc) / len(sc))) for k, s, e, sc in out]


def detect(text: str) -> list[tuple[str, int, int, float]]:
    """Return (kind, start, end, score) for names, places, IDs and account numbers."""
    sess, tok, id2label, input_names = _load()
    found = []
    for base, chunk in _chunks(text):
        enc = tok.encode(chunk)
        ids = np.array([enc.ids], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": np.array([enc.attention_mask], dtype=np.int64)}
        if "token_type_ids" in input_names:
            feed["token_type_ids"] = np.zeros_like(ids)
        probs = _softmax(sess.run(None, feed)[0][0])
        best = probs.argmax(axis=-1)
        labels = [id2label.get(int(i), "O") for i in best]
        scores = [float(probs[n, i]) for n, i in enumerate(best)]
        found.extend(_entities(_tokenizer.offsets(tok, enc, chunk), labels, scores, base))
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description="Download the privacy guard's local NER model.")
    parser.add_argument("--download", action="store_true", help="Download the model files (default).")
    parser.parse_args()
    print(f"NER model ready in {ensure_ner_model()}")


if __name__ == "__main__":
    main()
