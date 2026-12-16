import time
from datetime import UTC, datetime

import jwt
import pytest

from tests.running import access_token_of, monoliths_signing_key
from transcript.accesstoken.verifier import AccessTokenVerifier, InvalidAccessTokenError
from transcript.domain.recording import UserId


def verifier() -> AccessTokenVerifier:
    return AccessTokenVerifier(monoliths_signing_key().public_key())


def test_a_verified_token_carries_itself_its_id_its_user_and_its_expiry() -> None:
    sent = access_token_of("7")
    claims = jwt.decode(sent, options={"verify_signature": False})
    expiry: object = claims["exp"]
    assert isinstance(expiry, int)

    token = verifier().verify(sent)

    assert (token.raw, token.jti, token.user_id) == (sent, claims["jti"], UserId(7))
    assert token.expires_at == datetime.fromtimestamp(expiry, UTC)


@pytest.mark.parametrize(
    "jti",
    [
        pytest.param("", id="empty"),
        pytest.param(42, id="a number"),
        pytest.param(None, id="null"),
    ],
)
def test_a_token_whose_id_is_not_a_text_is_refused(jti: object) -> None:
    sent = jwt.encode(
        {"sub": "7", "jti": jti, "exp": int(time.time()) + 60},
        monoliths_signing_key(),
        algorithm="RS256",
    )

    with pytest.raises(InvalidAccessTokenError):
        verifier().verify(sent)


def test_a_verified_token_keeps_itself_and_its_id_out_of_its_text() -> None:
    sent = access_token_of("7")

    token = verifier().verify(sent)

    for text in (str(token), repr(token)):
        assert sent not in text
        assert token.jti not in text


def test_a_token_expiring_past_the_years_python_can_count_is_refused() -> None:
    beyond_year_9999 = 10**12
    sent = jwt.encode(
        {"sub": "7", "jti": "a1b2", "exp": beyond_year_9999},
        monoliths_signing_key(),
        algorithm="RS256",
    )

    with pytest.raises(InvalidAccessTokenError):
        verifier().verify(sent)
