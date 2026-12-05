from datetime import UTC, datetime

import jwt
import pytest

from tests.running import access_token_of, monoliths_signing_key
from transcript.accesstoken.verifier import AccessTokenVerifier, InvalidAccessTokenError
from transcript.domain.recording import UserId


def verifier() -> AccessTokenVerifier:
    return AccessTokenVerifier(monoliths_signing_key().public_key())


def test_a_verified_token_carries_itself_its_user_and_its_expiry() -> None:
    sent = access_token_of("7")
    expiry: object = jwt.decode(sent, options={"verify_signature": False})["exp"]
    assert isinstance(expiry, int)

    token = verifier().verify(sent)

    assert (token.raw, token.user_id) == (sent, UserId(7))
    assert token.expires_at == datetime.fromtimestamp(expiry, UTC)


def test_a_verified_token_keeps_itself_out_of_its_text() -> None:
    sent = access_token_of("7")

    token = verifier().verify(sent)

    assert sent not in str(token)
    assert sent not in repr(token)


def test_a_token_expiring_past_the_years_python_can_count_is_refused() -> None:
    beyond_year_9999 = 10**12
    sent = jwt.encode(
        {"sub": "7", "exp": beyond_year_9999}, monoliths_signing_key(), algorithm="RS256"
    )

    with pytest.raises(InvalidAccessTokenError):
        verifier().verify(sent)
