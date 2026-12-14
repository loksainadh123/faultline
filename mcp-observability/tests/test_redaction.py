import pytest

from mcp_observability.redaction import CARD, EMAIL, REDACTED, redact, redact_text

# Fake credentials are assembled at runtime: written out whole, they look real to the
# repository's secret scanner (gitleaks), which is right to fail on them.
FAKE_AWS_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
FAKE_GOOGLE_KEY = "AIza" + "A" * 35
KEY_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
KEY_END = "-----END " + "RSA PRIVATE KEY-----"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("connect postgres://faultline_svc:hunter2pass@postgres:5432/db", "hunter2pass"),
        ("Authorization: Bearer abcdef0123456789xyz", "abcdef0123456789xyz"),
        (f"key {FAKE_GOOGLE_KEY} used", FAKE_GOOGLE_KEY),
        (f"aws {FAKE_AWS_KEY} here", FAKE_AWS_KEY),
        ("jwt eyJhbGciOi.eyJzdWIiOiIx.c2lnbmF0dXJl end", "eyJhbGciOi.eyJzdWIiOiIx.c2lnbmF0dXJl"),
        ("password=s3cr3t&user=a", "s3cr3t"),
        ('{"db_password": "s3cr3t"}', "s3cr3t"),
        ("GEMINI_API_KEY: abc123def", "abc123def"),
        ("client_secret = 'xyz789'", "xyz789"),
        (f"{KEY_BEGIN}\nMIIEow\n{KEY_END}", "MIIEow"),
        (f"{KEY_BEGIN}\ncut off before the end", "cut off"),
    ],
)
def test_secrets_are_removed(text: str, secret: str) -> None:
    redacted = redact_text(text)
    assert secret not in redacted
    assert REDACTED in redacted


def test_url_credentials_keep_the_user_and_host() -> None:
    assert (
        redact_text("postgres://faultline_svc:pw@postgres:5432/x")
        == f"postgres://faultline_svc:{REDACTED}@postgres:5432/x"
    )


def test_emails_are_masked() -> None:
    assert (
        redact_text("notified customer jane.doe+1@example.com ok")
        == f"notified customer {EMAIL} ok"
    )


@pytest.mark.parametrize("card", ["4111111111111111", "4111 1111 1111 1111", "5500-0000-0000-0004"])
def test_card_numbers_that_pass_luhn_are_masked(card: str) -> None:
    assert redact_text(f"card {card} declined") == f"card {CARD} declined"


@pytest.mark.parametrize(
    "harmless",
    [
        "4111111111111112",  # fails the Luhn check
        # Epoch timestamps that happen to pass the Luhn check: only the 2-6 prefix rule
        # keeps them, and log timestamps are everywhere in the evidence.
        "1765708800005",  # epoch milliseconds
        "1765708800000000005",  # epoch nanoseconds
        "trace 4bf92f3577b34da6a3ce929d0e0e4736",
        "order 3f2504e0-4f89-41d3-9a0c-0305e82c3301",
        'sum(rate(http_server_requests_seconds_count{job="order-service"}[60s]))',
        "max_tokens 50 and token bucket refilled",
        "tool_call_id tc_0123456789abcdef",
    ],
)
def test_ordinary_evidence_survives(harmless: str) -> None:
    assert redact_text(harmless) == harmless


def test_redact_walks_nested_values_and_masks_secret_named_keys() -> None:
    value = {
        "labels": {"job": "order-service", "api_key": "plain-looking-value"},
        "lines": ["user a@b.io logged in", 42, None],
        "password_changed": True,
    }
    assert redact(value) == {
        "labels": {"job": "order-service", "api_key": REDACTED},
        "lines": [f"user {EMAIL} logged in", 42, None],
        "password_changed": True,
    }
