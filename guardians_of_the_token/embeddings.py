"""Sentence embeddings for the prompt guard.

The default model is IBM's granite-embedding-30m-english (fp32 ONNX, ~121 MB,
Apache-2.0), under ``models/granite-embedding-30m-english/``. The older
quantized all-MiniLM-L6-v2 (~23 MB) sits directly under ``models/`` and is
still selectable with ``"embedding_model": "all-MiniLM-L6-v2"``. On the
off-topic benchmark (``bench/offtopic_eval.py`` in the dev repo) granite
wrongly blocks 8% of on-topic prompts where MiniLM blocks 22%, at the same
80% catch rate, for ~70 ms more load time per prompt.

The files are too large to commit, so they're downloaded on install via
``ensure_model()`` — also exposed as ``guardians-download-models``.

ONNX sessions and tokenizers are cached at module scope; the hook is a
short-lived process but this keeps repeated imports fast inside the same
interpreter (e.g. tests).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import urllib  # noqa: F401 -- urllib.request imported lazily in ensure_model (saves ~30 ms per hook)
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Sequence

if TYPE_CHECKING:
    import numpy as np

_MODELS_DIR = Path(__file__).parent / "models"


@dataclass(frozen=True)
class ModelSpec:
    subdir: str            # under _MODELS_DIR; "" for the legacy MiniLM layout
    repo: str              # Hugging Face repo
    revision: str          # pinned commit (or "main")
    files: dict            # local name -> path in the repo
    pooling: str           # "mean" or "cls"
    max_seq_len: int
    threshold: float       # cosine to the anchor centroid below which a prompt blocks
    sha256: dict = field(default_factory=dict)  # local name -> expected digest


# Thresholds were calibrated on bench/offtopic_eval.py (613 on-topic and 552
# off-topic scorings over 12 synthetic sessions, plus replayed real sessions).
# MiniLM 0.12 predates that benchmark: it was set by replaying ~160 real
# prompts. Granite at 0.60 wrongly blocks 6% of on-topic prompts and catches
# 78% of off-topic ones; MiniLM at 0.12 blocks 27% and catches 86%.
MODELS: dict[str, ModelSpec] = {
    "granite-embedding-30m-english": ModelSpec(
        subdir="granite-embedding-30m-english",
        repo="ibm-granite/granite-embedding-30m-english",
        revision="9b5b096411652ec1189c68fcfb90d0a82c5b45af",
        files={
            "model.onnx": "model.onnx",
            "tokenizer.json": "tokenizer.json",
            "config.json": "config.json",
        },
        pooling="cls",
        max_seq_len=512,
        threshold=0.60,
        sha256={"model.onnx": "3a85876825c5144a646dd4da8d05271e2536774481849e8825102ca2126770fc"},
    ),
    "all-MiniLM-L6-v2": ModelSpec(
        subdir="",
        repo="Xenova/all-MiniLM-L6-v2",
        revision="main",
        files={
            "model.onnx": "onnx/model_quantized.onnx",
            "tokenizer.json": "tokenizer.json",
            "tokenizer_config.json": "tokenizer_config.json",
            "config.json": "config.json",
        },
        pooling="mean",
        max_seq_len=256,
        threshold=0.12,
    ),
}
_DEFAULT_MODEL = "granite-embedding-30m-english"
LEGACY_MODEL = "all-MiniLM-L6-v2"

SIMILARITY_DEFAULTS: dict[str, float] = {name: spec.threshold for name, spec in MODELS.items()}


class EmbeddingUnavailable(RuntimeError):
    """Raised when the embedding backend cannot be loaded."""


def _spec(model_name: Optional[str]) -> ModelSpec:
    spec = MODELS.get(model_name or _DEFAULT_MODEL)
    if spec is None:
        raise EmbeddingUnavailable(
            f"Unknown embedding model {model_name!r}. Choose one of: {', '.join(MODELS)}."
        )
    return spec


def model_dir(model_name: str = _DEFAULT_MODEL) -> Path:
    spec = _spec(model_name)
    return _MODELS_DIR / spec.subdir if spec.subdir else _MODELS_DIR


def runtime_available() -> bool:
    """True when onnxruntime can be imported. It has no build for every Python
    version (none yet for 3.15), so it is not installed there."""
    import importlib.util

    return importlib.util.find_spec("onnxruntime") is not None


def is_available(model_name: str = _DEFAULT_MODEL) -> bool:
    try:
        d = model_dir(model_name)
    except EmbeddingUnavailable:
        return False
    return (d / "model.onnx").exists() and (d / "tokenizer.json").exists()


def ensure_model(model_name: str = _DEFAULT_MODEL) -> Path:
    """Download the model's files if missing and return its directory."""
    import urllib.request

    spec = _spec(model_name)
    target = model_dir(model_name)
    target.mkdir(parents=True, exist_ok=True)
    for name, remote in spec.files.items():
        path = target / name
        if path.exists() and path.stat().st_size > 0:
            continue
        url = f"https://huggingface.co/{spec.repo}/resolve/{spec.revision}/{remote}"
        tmp = path.with_name(path.name + ".part")
        digest = hashlib.sha256()
        with urllib.request.urlopen(url) as resp, tmp.open("wb") as out:
            while chunk := resp.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
        expected = spec.sha256.get(name)
        if expected and digest.hexdigest() != expected:
            tmp.unlink(missing_ok=True)
            raise EmbeddingUnavailable(f"Checksum mismatch for {url}")
        os.replace(tmp, path)
    return target


_loaded: dict[str, tuple] = {}


def _load(model_name: str = _DEFAULT_MODEL):
    cached = _loaded.get(model_name)
    if cached is not None:
        return cached

    spec = _spec(model_name)
    directory = model_dir(model_name)
    model_path = directory / "model.onnx"
    tokenizer_path = directory / "tokenizer.json"
    if not model_path.exists() or not tokenizer_path.exists():
        raise EmbeddingUnavailable(
            f"Embedding model {model_name} not found under {directory}. "
            "Run `guardians-download-models` to fetch it."
        )

    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as exc:
        raise EmbeddingUnavailable(
            "onnxruntime and tokenizers are required for the prompt guard. "
            "Install with: pip install onnxruntime tokenizers"
        ) from exc

    tok = Tokenizer.from_file(str(tokenizer_path))
    pad = next((p for p in ("[PAD]", "<pad>") if tok.token_to_id(p) is not None), None)
    tok.enable_padding(pad_id=tok.token_to_id(pad) if pad else 0, pad_token=pad or "[PAD]")
    tok.enable_truncation(max_length=spec.max_seq_len)

    sess = ort.InferenceSession(
        str(model_path), providers=["CPUExecutionProvider"]
    )

    _loaded[model_name] = (sess, tok)
    return sess, tok


def embed(texts: Sequence[str], model_name: str = _DEFAULT_MODEL) -> np.ndarray:
    """Return L2-normalized sentence embeddings (mean or CLS pooling per model)."""
    import numpy as np

    spec = _spec(model_name)
    sess, tok = _load(model_name)
    encodings = tok.encode_batch(list(texts))
    ids = np.array([e.ids for e in encodings], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
    feed = {"input_ids": ids, "attention_mask": mask}
    if any(i.name == "token_type_ids" for i in sess.get_inputs()):
        feed["token_type_ids"] = np.zeros_like(ids)

    hidden = sess.run(None, feed)[0]

    if spec.pooling == "cls":
        pooled = hidden[:, 0]
    else:
        mask_f = mask[..., None].astype(np.float32)
        pooled = (hidden * mask_f).sum(axis=1) / np.clip(mask_f.sum(axis=1), 1, None)
    norm = np.linalg.norm(pooled, axis=1, keepdims=True)
    return pooled / np.clip(norm, 1e-9, None)


_CACHE_MAX = 512  # embeddings kept between prompts (~1.5 KB each)


def _cache_path(model_name: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in model_name)
    return Path("~/.guardians").expanduser() / f"embedding-cache-{safe}.npz"


def embed_cached(texts: Sequence[str], model_name: str = _DEFAULT_MODEL) -> np.ndarray:
    """Like embed(), but reuses vectors for texts seen on earlier prompts.

    The prompt guard re-scores the same session chunks on every prompt; only
    the new prompt and the odd new chunk need the model. Any cache error just
    falls back to embedding everything.
    """
    import numpy as np

    keys = [hashlib.sha1(t.encode("utf-8")).hexdigest() for t in texts]
    path = _cache_path(model_name)
    cached: dict = {}
    try:
        with np.load(path) as data:
            cached = dict(zip(data["keys"].tolist(), data["vectors"]))
    except Exception:
        cached = {}
    missing = sorted({k for k in keys if k not in cached})
    if missing:
        index = {k: i for i, k in enumerate(keys)}
        fresh = embed([texts[index[k]] for k in missing], model_name=model_name)
        cached.update(zip(missing, fresh))
        # Keep this call's entries plus the most recent others, newest last.
        order = [k for k in cached if k not in set(keys)] + list(dict.fromkeys(keys))
        order = order[-_CACHE_MAX:]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp.npz")
            np.savez(tmp, keys=np.array(order), vectors=np.array([cached[k] for k in order]))
            os.replace(tmp, path)
        except Exception:
            pass
    return np.array([cached[k] for k in keys])


def default_similarity_threshold(model_name: Optional[str]) -> float:
    return SIMILARITY_DEFAULTS.get(model_name or _DEFAULT_MODEL, SIMILARITY_DEFAULTS[_DEFAULT_MODEL])


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch a prompt-guard embedding model.")
    # Accepted for compatibility with older hints; downloading is the default.
    parser.add_argument("--download", action="store_true", help="Download the model files (default).")
    parser.add_argument("--model", choices=sorted(MODELS), default=None,
                        help="Model to fetch (default: the configured prompt_guard.embedding_model).")
    args = parser.parse_args()
    model = args.model or configured_model()
    path = ensure_model(model)
    print(f"Model {model} ready in {path}")


def configured_model() -> str:
    try:
        from guardians_of_the_token.config import load_config

        name = load_config().get("prompt_guard", {}).get("embedding_model")
    except Exception:
        name = None
    return name if name in MODELS else _DEFAULT_MODEL


if __name__ == "__main__":
    main()
