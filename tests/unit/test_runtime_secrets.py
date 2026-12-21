"""Runtime credential loading and redaction. Synthetic values only."""

import logging
import pickle
from urllib.parse import quote, quote_plus

import pytest
from hypothesis import given
from hypothesis import strategies as st

from equity_research.private_data.runtime_secrets import (
    REDACTED,
    MissingCredentialError,
    SecretValue,
    load_secret,
    redact_text,
    redact_url,
)

NAME = "SYNTHETIC_API_KEY"
# Built at runtime so no secret-shaped literal exists in this file.
VALUE = "synthetic" + "-" + "9f3k2m7q4x8z"


@pytest.mark.parametrize("env", [{}, {NAME: ""}, {NAME: "   "}, {"OTHER": VALUE}])
def test_missing_credential_fails_explicitly(env: dict[str, str]) -> None:
    with pytest.raises(MissingCredentialError, match=NAME):
        load_secret(env, NAME)


def test_loaded_secret_never_renders_its_value(caplog: pytest.LogCaptureFixture) -> None:
    secret = load_secret({NAME: f" {VALUE}\n"}, NAME)
    assert secret.reveal() == VALUE
    assert secret.name == NAME
    rendered = [repr(secret), str(secret), f"{secret}", f"{secret!r}", format(secret, "")]
    for text in rendered:
        assert VALUE not in text
        assert REDACTED in text
    with caplog.at_level(logging.INFO):
        logging.getLogger("synthetic").info("using %s", secret)
    assert VALUE not in caplog.text
    error = RuntimeError(f"request failed with {secret}")
    assert VALUE not in str(error)


def test_secret_cannot_be_pickled_or_compared_to_plain_text() -> None:
    secret = SecretValue(NAME, VALUE)
    with pytest.raises(TypeError, match="cannot be pickled"):
        pickle.dumps(secret)
    assert secret != VALUE
    assert secret == secret


def test_redact_url_removes_secret_parameters_and_userinfo() -> None:
    url = f"https://user:{VALUE}@api.example.invalid/v2/prices?identifier=X&API_KEY={VALUE}&page=2"
    redacted = redact_url(url)
    assert VALUE not in redacted
    assert redacted == (
        f"https://{REDACTED}@api.example.invalid/v2/prices?identifier=X&API_KEY={REDACTED}&page=2"
    )


def test_redact_url_keeps_non_secret_urls_unchanged() -> None:
    url = "https://api.example.invalid/v2/prices?identifier=X&page_size=100"
    assert redact_url(url) == url


def test_redact_url_with_custom_parameter_names() -> None:
    redacted = redact_url(f"https://x.invalid/?sig={VALUE}&q=1", ["sig"])
    assert redacted == f"https://x.invalid/?sig={REDACTED}&q=1"


def test_redact_text_replaces_every_occurrence() -> None:
    secret = SecretValue(NAME, VALUE)
    text = f"header {VALUE}; body {VALUE}"
    assert redact_text(text, [secret]) == f"header <{NAME}:{REDACTED}>; body <{NAME}:{REDACTED}>"


@given(st.text(alphabet="0123456789abcdefghjkmnpqrstuvwxyz", min_size=12, max_size=64))
def test_redacted_url_never_contains_the_secret(value: str) -> None:
    redacted = redact_url(f"https://api.example.invalid/a?api_key={value}&token={value}")
    assert value not in redacted
    assert value not in repr(SecretValue(NAME, value))


# --- Final 1D.1A verification ---------------------------------------------------------

# Synthetic value with characters that change under URL encoding.
ENCODABLE = "syn+th/etic=" + "9f3k2m7q"


def test_redact_url_handles_repeated_and_encoded_credential_parameters() -> None:
    encoded = quote(ENCODABLE, safe="")
    url = (
        f"https://api.example.invalid/a?api_key={encoded}&page=2"
        f"&API_KEY={quote_plus(ENCODABLE)}&api%5Fkey={encoded}&token={encoded}"
    )
    redacted = redact_url(url)
    for form in (ENCODABLE, encoded, quote_plus(ENCODABLE)):
        assert form not in redacted
    assert redacted.count(REDACTED) == 4
    assert "page=2" in redacted


@pytest.mark.parametrize(
    "template",
    [
        "raw {raw}",
        "401 for url: https://api.example.invalid/a?q=1&custom={quoted}",
        "form body custom={plus}",
    ],
)
def test_redact_text_removes_raw_and_url_encoded_forms(template: str) -> None:
    secret = SecretValue(NAME, ENCODABLE)
    text = template.format(
        raw=ENCODABLE, quoted=quote(ENCODABLE, safe=""), plus=quote_plus(ENCODABLE)
    )
    redacted = redact_text(text, [secret])
    for form in (ENCODABLE, quote(ENCODABLE, safe=""), quote_plus(ENCODABLE)):
        assert form not in redacted
    assert f"<{NAME}:{REDACTED}>" in redacted


def test_redact_text_leaves_no_fragment_when_one_secret_prefixes_another() -> None:
    longer = SecretValue("LONG", VALUE + "-tail7")
    shorter = SecretValue("SHORT", VALUE)
    redacted = redact_text(f"a={VALUE}-tail7 b={VALUE}", [shorter, longer])
    assert redacted == f"a=<LONG:{REDACTED}> b=<SHORT:{REDACTED}>"
    assert "tail7" not in redacted


@pytest.mark.parametrize(
    "url",
    [
        "https://[unclosed/a?api_key={value}",
        "https://user:{value}@[::1x]/a?api_key={value}",
    ],
)
def test_redaction_failure_does_not_echo_the_credential(url: str) -> None:
    with pytest.raises(ValueError, match="IPv") as error:
        redact_url(url.format(value=VALUE))
    assert VALUE not in str(error.value)
    assert VALUE not in repr(error.value)


def test_missing_credential_error_never_contains_other_values() -> None:
    with pytest.raises(MissingCredentialError) as error:
        load_secret({"NEARBY_VARIABLE": VALUE, NAME: "  \t"}, NAME)
    assert VALUE not in str(error.value)
    assert NAME in str(error.value)
