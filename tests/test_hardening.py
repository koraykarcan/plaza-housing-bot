"""Regression tests for the pre-release security review."""

from __future__ import annotations

import pytest

from plazabot.source import _parse_positive_float, is_allowed_site_url
from plazabot.telegram import redact_secrets

TOKEN = "123456789:AAFakeFakeFakeFakeFakeFakeFakeFake1-"


@pytest.mark.parametrize("text", [TOKEN, TOKEN.replace(":", "%3A"), TOKEN.replace(":", "%3a"), TOKEN[10:]])
def test_every_form_of_the_token_is_redacted(text: str) -> None:
    assert TOKEN[10:] not in redact_secrets(f"error at {text} end", [TOKEN])


@pytest.mark.parametrize(
    "url",
    [
        "http://plaza.newnewnew.space/",
        "https://user@plaza.newnewnew.space/",
        "https://plaza.newnewnew.space:8443/",
        "https://evil.example\\\\@plaza.newnewnew.space/",
    ],
)
def test_unsafe_urls_are_rejected(url: str) -> None:
    assert not is_allowed_site_url(url)


@pytest.mark.parametrize("value", ["nan", "inf", float("inf"), -1])
def test_non_finite_numbers_are_ignored(value: object) -> None:
    assert _parse_positive_float(value) is None
