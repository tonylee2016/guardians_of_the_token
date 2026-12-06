"""Tests for the local privacy engine (privacy.py) and the optional NER model (ner.py).

Fake secrets are assembled at runtime so this file itself does not look like
it holds secrets to scanners (including GitHub push protection and GOT).
"""

import io
import json
import sys
import types

import numpy as np
import pytest

from guardians_of_the_token import ner, privacy

AWS = "AKIA" + "Z7QW3RTYUIOP4XYZ"
GH = "ghp" + "_aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW3xY5"
SLACK = "xox" + "b-1234567890-abcdefghij"
STRIPE = "sk" + "_live_" + "a1B2c3D4e5F6g7H8i9"
ANTHROPIC = "sk-" + "ant-api03-" + "a1B2c3D4e5F6g7H8i9J0k"
OPENAI = "sk-" + "proj-" + "a1B2c3D4e5F6g7H8i9J0k"
GOOGLE = "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0In0." + "abcdefghijklmnop"
PEM = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEow\n-----END " + "RSA PRIVATE KEY-----"
CARD = "4111 1111 1111 1111"
SSN = "123-45-" + "6789"


def kinds(text, config=None):
    return [f.kind for f in privacy.scan(text, config)]


@pytest.mark.parametrize(
    "text, kind",
    [
        (f"key={AWS}", "aws_access_key"),
        (GH, "github_token"),
        (SLACK, "slack_token"),
        (STRIPE, "stripe_key"),
        (ANTHROPIC, "anthropic_key"),
        (OPENAI, "openai_key"),
        (GOOGLE, "google_api_key"),
        (JWT, "jwt"),
        (PEM, "private_key"),
        ("-----BEGIN " + "PRIVATE KEY-----\ntruncated", "private_key"),
        (  # BEGIN line cut off, e.g. `tail key.pem` or a sampled summary
            "  Zq9vX2mK8pL4wR7tY6uI3oP1aS5dF7gH9jK2lZ4xC6vB8n\n  M0qW3eR5tY7uI9oPZq9vX2mK8pL4wR7tY6uI3oP1aS5\n  -----END "
            + "PRIVATE KEY-----",
            "private_key",
        ),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456", "bearer_token"),
        ("postgres://admin:" + "s3cr3tP4ss@db:5432/app", "url_credentials"),
        ('SECRET_KEY = "k9#Lq2!vZx8@Wm4$"', "assigned_secret"),
        ("db_password: 'Zq9vX2mK8pL4'", "assigned_secret"),
        ("SECRET_KEY_BASE=Zq9vX2mK8pL4wR7t", "assigned_secret"),
        (f"card {CARD}", "credit_card"),
        ("amex 3782 822463 10005", "credit_card"),
        ("card 4111111111111111.", "credit_card"),
        (f"ssn {SSN}", "ssn"),
        ("Date of birth: 14/02/1990", "date_of_birth"),
        ("DOB 1975-03-22", "date_of_birth"),
        ("she was born on 3 May 1988.", "date_of_birth"),
        ('"birth_date": "1984-07-12"', "date_of_birth"),
        ("birthday: March 5th, 1990", "date_of_birth"),
    ],
)
def test_rules_find_default_kinds(text, kind):
    assert kinds(text) == [kind]


@pytest.mark.parametrize(
    "text",
    [
        "AKIA" + "IOSFODNN7EXAMPLE",  # AWS's documented example key
        "API_KEY=${API_KEY}",
        'password = os.environ["PW"]',
        "token = get_token()",
        "token_count = 1234567890",
        "secret_key = settings.SECRET_KEY",
        "/guardians-of-the-token:got-unblock plan",
        "live_tokens = (usage.input_tokens or 0)",
        "tokenizer_class: DebertaV2Tokenizer",
        "api_key = 'phc_" + "nh4ZxPkc7Y2QHZqRzu88NWuPKJNcHJwSf7'",
        "password: changeme123",
        "secret = short",
        "token: aaaaaaaaaaaa1",  # low entropy
        "SECRET=/run/secrets/db",
        "-12.4111111111111111",
        "4111 1111-1111 1111",  # mixed separators
        "4111 1111 1111 1112",  # bad Luhn
        "0000 0000 0000 0000",
        "1.123-45-6789",
        "released 2026-12-03",
        "2026-12-03T08:52:30 INFO born again",
        "postgres://user:${DB_PASS}@db/app",
        "Bearer <token-goes-here-placeholder>",
        "Zq9vX2mK8pL4wR7tY6uI3oP1aS5dF7gH9jK2lZ4xC6vB8n\n-----END " + "CERTIFICATE-----",
    ],
)
def test_rules_ignore_references_and_lookalikes(text):
    assert kinds(text) == []


def test_slugged_path_secret_is_kept():
    assert kinds("token = abc/" + "Zq9vX2mK8pL4wR7tY6uI3oP1==") == ["assigned_secret"]


def test_email_and_phone_are_opt_in():
    text = "mail tony@realcompany.io or bob@example.com, call (415) 555-0123"
    assert kinds(text) == []
    config = {"privacy_guard": {"kinds": ["email", "phone"]}}
    assert kinds(text, config) == ["email", "phone"]


def test_secret_beats_overlapping_pii():
    config = {"privacy_guard": {"kinds": ["email", "url_credentials"]}}
    assert kinds("postgres://admin:" + "s3cr3tP4ss@db.internal/app", config) == ["url_credentials"]


def test_allow_patterns_skip_matches_and_bad_regex_is_ignored():
    config = {"privacy_guard": {"allow_patterns": ["^AKIA", "("]}}
    assert kinds(f"{AWS} {GH}", config) == ["github_token"]


def test_empty_text():
    assert privacy.scan("") == []


def test_redact_restore_and_reuse_of_placeholders():
    text = f"a={AWS}\nb={AWS}\nc={GH}"
    findings = privacy.scan(text)
    redacted, mapping = privacy.redact(text, findings)
    assert AWS not in redacted and GH not in redacted
    assert redacted.count("[GOT_REDACTED:aws_access_key#1]") == 2
    assert "[GOT_REDACTED:github_token#1]" in redacted
    assert privacy.restore(redacted, mapping) == text
    assert privacy.redact("clean", []) == ("clean", {})


def test_counts_summary_mask_and_hash():
    text = "\n".join([AWS] * 5 + [GH, SLACK, STRIPE, ANTHROPIC, GOOGLE, JWT, f"ssn {SSN}"])
    findings = privacy.scan(text)
    assert privacy.counts(findings)["aws_access_key"] == 5
    summary = privacy.summarize(findings, text)
    assert "aws_access_key x5 (lines 1, 2, 3…)" in summary
    assert "+2 more kinds" in summary
    assert AWS not in summary
    single = privacy.summarize(privacy.scan(GH), GH)
    assert single == "github_token (line 1)"
    assert privacy.mask(AWS) == "AKIA…(20 chars)"
    assert privacy.mask("short") == "s…(5 chars)"
    assert len(privacy.value_hash(AWS)) == 12


def test_entropy_and_luhn_helpers():
    assert privacy._entropy("") == 0.0
    assert privacy._luhn("4111111111111111")
    assert not privacy._valid_card("1234")


def test_read_text_for_scan(tmp_path):
    text_file = tmp_path / "a.txt"
    text_file.write_text("hello")
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00\x01")
    assert privacy.read_text_for_scan(str(text_file), 100) == "hello"
    assert privacy.read_text_for_scan(str(binary), 100) is None
    assert privacy.read_text_for_scan(str(tmp_path / "missing"), 100) is None


def test_kinds_setting():
    assert privacy.enabled_kinds({}) == set(privacy.DEFAULT_KINDS)
    assert privacy.enabled_kinds({"kinds": ["ssn"]}) == {"ssn"}
    assert kinds(f"{AWS} {SSN}", {"privacy_guard": {"kinds": ["ssn"]}}) == ["ssn"]


# ----- NER in scan() -----


def test_ner_findings_when_enabled(monkeypatch):
    text = "Ask Alice Smith in Paris."
    monkeypatch.setattr(
        ner, "detect", lambda t: [("person", 4, 15, 0.99), ("location", 19, 24, 0.4), ("organization", 0, 3, 0.99)]
    )
    assert kinds(text) == []  # off by default
    config = {"privacy_guard": {"ner_enabled": True}}
    found = privacy.scan(text, config)
    assert [(f.kind, f.source) for f in found] == [("person", "ner")]
    config["privacy_guard"]["ner_min_score"] = 0.3
    assert kinds(text, config) == ["person", "location"]


def test_ner_failure_falls_back_to_rules(monkeypatch):
    def boom(text):
        raise ner.NerUnavailable("missing")

    monkeypatch.setattr(ner, "detect", boom)
    assert kinds(f"Alice {AWS}", {"privacy_guard": {"ner_enabled": True}}) == ["aws_access_key"]


# ----- ner.py -----


@pytest.fixture
def ner_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ner, "NER_DIR", tmp_path / "ner")
    monkeypatch.setattr(ner, "_loaded", None)
    return tmp_path / "ner"


def test_ensure_ner_model_downloads_missing_files(ner_dir, monkeypatch):
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(url):
        calls.append(url)
        return Resp(b"data")

    monkeypatch.setattr(ner.urllib.request, "urlopen", fake_urlopen)
    ner_dir.mkdir(parents=True)
    (ner_dir / "config.json").write_text("{}")
    assert ner.ensure_ner_model() == ner_dir
    assert len(calls) == 2
    assert ner.is_installed()


def test_load_errors(ner_dir, monkeypatch):
    with pytest.raises(ner.NerUnavailable):
        ner._load()
    ner_dir.mkdir(parents=True)
    for name in ner.NER_FILES:
        (ner_dir / name).write_text("{}")
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    with pytest.raises(ner.NerUnavailable):
        ner._load()


LABELS = {0: "O", 1: "B-PERSON", 2: "I-PERSON", 3: "B-LOCATION", 4: "B-URL", 5: "B-US_PASSPORT"}


def _install_fakes(ner_dir, monkeypatch, label_ids, offsets, inputs=("input_ids", "attention_mask", "token_type_ids")):
    ner_dir.mkdir(parents=True)
    (ner_dir / "model.onnx").write_text("x")
    (ner_dir / "tokenizer.json").write_text("x")
    (ner_dir / "config.json").write_text(json.dumps({"id2label": {str(k): v for k, v in LABELS.items()}}))
    seen = {}

    class Enc:
        def __init__(self):
            self.ids = list(range(len(offsets)))
            self.attention_mask = [1] * len(offsets)
            self.offsets = offsets

    class Tok:
        @staticmethod
        def from_file(path):
            return Tok()

        def enable_truncation(self, max_length):
            pass

        def no_padding(self):
            pass

        def encode(self, text):
            return Enc()

    class Sess:
        def __init__(self, path, providers):
            pass

        def get_inputs(self):
            return [types.SimpleNamespace(name=n) for n in inputs]

        def run(self, _, feed):
            seen["feed"] = feed
            logits = np.full((1, len(label_ids), len(LABELS)), -5.0)
            for i, label in enumerate(label_ids):
                logits[0, i, label] = 5.0
            return [logits]

    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(InferenceSession=Sess))
    monkeypatch.setitem(sys.modules, "tokenizers", types.SimpleNamespace(Tokenizer=Tok))
    return seen


def test_detect_groups_word_pieces(ner_dir, monkeypatch):
    # "[CLS] Ali ##ce Smith in Paris foo [SEP]"
    text = "Alice Smith in Paris foo"
    offsets = [(0, 0), (0, 3), (3, 5), (6, 11), (12, 14), (15, 20), (21, 24), (0, 0)]
    label_ids = [0, 1, 1, 2, 0, 3, 4, 0]
    seen = _install_fakes(ner_dir, monkeypatch, label_ids, offsets)
    found = ner.detect(text)
    assert [(k, text[s:e]) for k, s, e, _ in found] == [("person", "Alice Smith"), ("location", "Paris")]
    assert "token_type_ids" in seen["feed"]
    assert ner._load() is ner._load()  # cached


def test_detect_without_token_type_ids_and_trailing_entity(ner_dir, monkeypatch):
    offsets = [(0, 5)]
    seen = _install_fakes(ner_dir, monkeypatch, [1], offsets, inputs=("input_ids", "attention_mask"))
    assert [k for k, *_ in ner.detect("Alice")] == ["person"]
    assert "token_type_ids" not in seen["feed"]


def test_detect_maps_id_labels(ner_dir, monkeypatch):
    _install_fakes(ner_dir, monkeypatch, [5], [(0, 9)])
    assert [k for k, *_ in ner.detect("X12345678")] == ["passport"]


def test_chunks_split_on_newlines(monkeypatch):
    monkeypatch.setattr(ner, "CHUNK_CHARS", 10)
    text = "aaaa\nbbbb\ncccccccccccccc"
    chunks = list(ner._chunks(text))
    assert "".join(c for _, c in chunks) == text
    assert chunks[0] == (0, "aaaa\nbbbb\n")
    assert all(text[base:base + len(c)] == c for base, c in chunks)


def test_ner_main(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(ner, "ensure_ner_model", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", ["ner", "--download"])
    ner.main()
    assert str(tmp_path) in capsys.readouterr().out
