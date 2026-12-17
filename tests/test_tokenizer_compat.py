"""The tokenizer loader and offsets work under tokenizers 0.x and 1.x."""

from __future__ import annotations

import json
import sys
import types

import pytest

from guardians_of_the_token import _tokenizer

VOCAB = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "alice", "smith", "zoe", "in", "paris", ",", ".", "##s"]


def _tiny_bert(path):
    """A minimal BERT WordPiece tokenizer.json that both major versions load."""
    special = [
        {"id": i, "content": t, "single_word": False, "lstrip": False, "rstrip": False,
         "normalized": False, "special": True}
        for i, t in enumerate(VOCAB[:4])
    ]
    path.write_text(json.dumps({
        "version": "1.0",
        "truncation": None,
        "padding": None,
        "added_tokens": special,
        "normalizer": {"type": "BertNormalizer", "clean_text": True, "handle_chinese_chars": True,
                       "strip_accents": None, "lowercase": True},
        "pre_tokenizer": {"type": "BertPreTokenizer"},
        "post_processor": {
            "type": "TemplateProcessing",
            "single": [{"SpecialToken": {"id": "[CLS]", "type_id": 0}},
                       {"Sequence": {"id": "A", "type_id": 0}},
                       {"SpecialToken": {"id": "[SEP]", "type_id": 0}}],
            "pair": [{"Sequence": {"id": "A", "type_id": 0}}, {"Sequence": {"id": "B", "type_id": 1}}],
            "special_tokens": {t: {"id": t, "ids": [i], "tokens": [t]} for i, t in ((2, "[CLS]"), (3, "[SEP]"))},
        },
        "decoder": None,
        "model": {"type": "WordPiece", "unk_token": "[UNK]", "continuing_subword_prefix": "##",
                  "max_input_chars_per_word": 100, "vocab": {t: i for i, t in enumerate(VOCAB)}},
    }))
    return path


def test_real_tokenizer_pads_truncates_and_finds_offsets(tmp_path):
    # Runs against whichever tokenizers is installed; CI covers both majors.
    path = _tiny_bert(tmp_path / "tokenizer.json")
    tok = _tokenizer.load(path, max_length=4, pad=True)
    short, long = tok.encode_batch(["zoe", "alice smith in paris"])
    assert short.ids == [2, 6, 3, 0] and short.attention_mask == [1, 1, 1, 0]
    assert long.ids == [2, 4, 5, 3]

    tok = _tokenizer.load(path, max_length=64, pad=False)
    text = "Zoë Smith, in Pariss 🎉."
    enc = tok.encode(text)
    assert enc.ids == [2, 6, 5, 9, 7, 8, 11, 1, 10, 3]
    assert _tokenizer.offsets(tok, enc, text) == [
        (0, 0), (0, 3), (4, 9), (9, 10), (11, 13), (14, 19), (19, 20), (21, 22), (22, 23), (0, 0),
    ]


class _Old:
    """tokenizers 0.x: Tokenizer encodes directly."""

    def __init__(self, vocab):
        self.vocab = vocab
        self.calls = []

    def token_to_id(self, token):
        return self.vocab.get(token)

    def enable_padding(self, **kw):
        self.calls.append(("pad", kw))

    def no_padding(self):
        self.calls.append(("no_pad",))

    def enable_truncation(self, max_length):
        self.calls.append(("trunc", max_length))


class _New:
    """tokenizers 1.x: Tokenizer is a config; compile() returns the encoder."""

    def __init__(self, vocab):
        self.vocab = vocab
        self.padding = "unset"
        self.truncation = None

    def compile(self):
        return types.SimpleNamespace(token_to_id=self.vocab.get, padding=self.padding,
                                     truncation=self.truncation)


def _fake_tokenizers(monkeypatch, tok):
    module = types.SimpleNamespace(
        Tokenizer=types.SimpleNamespace(from_file=lambda path: tok),
        Padding=lambda **kw: ("Padding", kw),
        Truncation=lambda **kw: ("Truncation", kw),
    )
    monkeypatch.setitem(sys.modules, "tokenizers", module)


@pytest.mark.parametrize("vocab, expected", [
    ({"[PAD]": 0}, {"pad_id": 0, "pad_token": "[PAD]"}),
    ({"<pad>": 1}, {"pad_id": 1, "pad_token": "<pad>"}),
    ({}, {"pad_id": 0, "pad_token": "[PAD]"}),
])
def test_old_api(monkeypatch, vocab, expected):
    tok = _Old(vocab)
    _fake_tokenizers(monkeypatch, tok)
    assert _tokenizer.load("t.json", max_length=8, pad=True) is tok
    assert tok.calls == [("pad", expected), ("trunc", 8)]

    tok = _Old(vocab)
    _fake_tokenizers(monkeypatch, tok)
    _tokenizer.load("t.json", max_length=8, pad=False)
    assert tok.calls == [("no_pad",), ("trunc", 8)]


def test_new_api(monkeypatch):
    _fake_tokenizers(monkeypatch, _New({"<pad>": 1}))
    compiled = _tokenizer.load("t.json", max_length=8, pad=True)
    assert compiled.padding == ("Padding", {"pad_id": 1, "pad_token": "<pad>"})
    assert compiled.truncation == ("Truncation", {"max_length": 8})

    _fake_tokenizers(monkeypatch, _New({}))
    assert _tokenizer.load("t.json", max_length=8, pad=False).padding is None


def test_native_offsets_are_used():
    enc = types.SimpleNamespace(offsets=[(0, 1)])
    assert _tokenizer.offsets(None, enc, "a") == [(0, 1)]


class _Compiled:
    def __init__(self, tokens):
        self.tokens = tokens

    def id_to_token(self, i):
        return self.tokens.get(i)

    @property
    def added_tokens(self):
        return {i: types.SimpleNamespace(special=True) for i, t in self.tokens.items() if t.startswith("[")}


def _rebuilt(tokens, text):
    names = dict(enumerate(tokens))
    enc = types.SimpleNamespace(ids=list(names))
    return _tokenizer.offsets(_Compiled({i: t for i, t in names.items() if t is not None}), enc, text)


def test_rebuilt_offsets_edge_cases():
    # Unmapped id, a token missing from the text, a bare "##", an accent, and [UNK] at the end.
    assert _rebuilt([None, "bob", "##", "a", "[UNK]"], "á") == [(0, 0), (0, 0), (0, 0), (0, 1), (0, 0)]


def test_unknown_token_covers_its_word():
    text = "x «ab» 山田 ab!"
    unk = ["[UNK]"] * 8
    assert _rebuilt(unk, text) == [(0, 1), (2, 3), (3, 5), (5, 6), (7, 8), (8, 9), (10, 12), (12, 13)]
