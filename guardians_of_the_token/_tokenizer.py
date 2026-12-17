"""Load a Hugging Face ``tokenizer.json`` under ``tokenizers`` 0.x or 1.x.

1.0 split ``Tokenizer`` into an editable config (``.padding``/``.truncation``)
and a ``CompiledTokenizer`` from ``compile()`` that encodes, and dropped
``token_to_id``, ``enable_padding`` and ``enable_truncation`` from
``Tokenizer`` and ``offsets`` from ``Encoding``. Both versions return an object
with ``encode``, ``encode_batch`` and ``token_to_id`` whose encodings carry
``ids`` and ``attention_mask``; ``offsets`` rebuilds character spans on 1.x.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path


def load(path: Path, *, max_length: int, pad: bool):
    """Return an encoder that truncates to ``max_length`` and pads batches if ``pad``."""
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(path))
    if hasattr(tok, "compile"):  # tokenizers >= 1.0
        from tokenizers import Padding, Truncation

        tok.padding = Padding(**_pad_args(tok.compile())) if pad else None
        tok.truncation = Truncation(max_length=max_length)
        return tok.compile()
    if pad:
        tok.enable_padding(**_pad_args(tok))
    else:
        tok.no_padding()
    tok.enable_truncation(max_length=max_length)
    return tok


def _pad_args(tok) -> dict:
    pad = next((p for p in ("[PAD]", "<pad>") if tok.token_to_id(p) is not None), None)
    return {"pad_id": tok.token_to_id(pad) if pad else 0, "pad_token": pad or "[PAD]"}


def offsets(tok, enc, text: str) -> list[tuple[int, int]]:
    """(start, end) of each token in ``text``; (0, 0) for special tokens.

    0.x encodings carry them. On 1.x they are rebuilt for BERT WordPiece
    tokenizers by finding each token, in order, in the text lowercased with
    accents stripped (what a BERT normalizer does). An unknown token covers the
    word the BERT pre-tokenizer split off. The spans match what 0.x reports.
    """
    native = getattr(enc, "offsets", None)
    if native is not None:
        return list(native)
    added = tok.added_tokens
    norm, source = _normalize(text)
    cursor = 0
    spans = []
    for token_id in enc.ids:
        token = tok.id_to_token(token_id)
        if token is None or (token_id in added and added[token_id].special and token != "[UNK]"):
            spans.append((0, 0))
            continue
        if token == "[UNK]":
            pos = cursor
            while pos < len(norm) and norm[pos].isspace():
                pos += 1
            length = _word_length(norm, pos)
        else:
            piece = _normalize(token[2:] if token.startswith("##") else token)[0]
            pos = norm.find(piece, cursor) if piece else -1
            length = len(piece)
        if pos < 0 or not length:
            spans.append((0, 0))
            continue
        spans.append((source[pos], source[pos + length - 1] + 1))
        cursor = pos + length
    return spans


def _word_length(norm: str, pos: int) -> int:
    """Length of the BERT pre-tokenizer word at ``pos``: one punctuation or CJK
    character, else a run of other non-space characters."""
    end = pos
    while end < len(norm) and not norm[end].isspace():
        if _single(norm[end]):
            return max(end - pos, 1)
        end += 1
    return end - pos


def _single(ch: str) -> bool:
    cp = ord(ch)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    if unicodedata.category(ch).startswith("P"):
        return True
    return any(lo <= cp <= hi for lo, hi in _CJK)


# The CJK blocks BERT's pre-tokenizer splits into single characters.
_CJK = (
    (0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0x20000, 0x2A6DF), (0x2A700, 0x2B73F),
    (0x2B740, 0x2B81F), (0x2B820, 0x2CEAF), (0xF900, 0xFAFF), (0x2F800, 0x2FA1F),
)


def _normalize(text: str) -> tuple[str, list[int]]:
    """Lowercase, strip accents, and map each output character to its index in ``text``."""
    out: list[str] = []
    source: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFD", ch.lower()):
            if unicodedata.category(c) != "Mn":
                out.append(c)
                source.append(i)
    return "".join(out), source
