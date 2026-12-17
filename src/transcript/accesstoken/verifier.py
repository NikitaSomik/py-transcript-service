import re
from datetime import UTC, datetime

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from transcript.domain.access import AccessToken, TokenId
from transcript.domain.recording import HIGHEST_USER_ID, UserId

_A_USER_ID = re.compile(r"[0-9]+")


class InvalidAccessTokenError(Exception):
    """Every token Transcript does not take: forged, expired, without an expiry or with one
    past the years Python counts, signed with anything but RS256, naming no user, or without
    the id a logout names."""


class AccessTokenVerifier:
    """Verifies the monolith's access token with its public key and reads the user it
    names."""

    def __init__(self, public_key: RSAPublicKey) -> None:
        self._public_key = public_key

    def verify(self, token: str) -> AccessToken:
        """The token with its id in `jti`, the user it names in `sub` and its expiry, once its
        signature and expiry hold."""
        try:
            claims = jwt.decode(
                token,
                self._public_key,
                # Only the algorithm the monolith signs with: a token that picks its own,
                # such as HS256 with the public key as the secret, is refused before any key
                # is used.
                algorithms=["RS256"],
                # `iat` is not checked: a token issued by a monolith whose clock is a second
                # ahead is still a valid one, as Meet takes it.
                options={"require": ["exp", "sub", "jti"], "verify_iat": False},
            )
        except jwt.InvalidTokenError as error:
            raise InvalidAccessTokenError(str(error)) from error
        subject: object = claims["sub"]
        if not isinstance(subject, str) or not _A_USER_ID.fullmatch(subject):
            raise InvalidAccessTokenError("its sub is not a user id")
        user_id = int(subject)
        if not 0 < user_id <= HIGHEST_USER_ID:
            raise InvalidAccessTokenError("its sub is not a user id")
        # A token without an id could not be forgotten when it is logged out (monolith 0045).
        jti: object = claims["jti"]
        if not isinstance(jti, str) or jti == "":
            raise InvalidAccessTokenError("its jti is not a token id")
        return AccessToken(
            raw=token, jti=TokenId(jti), user_id=UserId(user_id), expires_at=_expiry_of(claims)
        )


def _expiry_of(claims: dict[str, object]) -> datetime:
    """PyJWT has checked that `exp` is a number in the future, not that it is a year a
    `datetime` holds."""
    expiry = claims["exp"]
    if not isinstance(expiry, int | float):
        raise InvalidAccessTokenError("its exp is not a number")
    try:
        return datetime.fromtimestamp(expiry, UTC)
    except (OverflowError, ValueError, OSError) as error:
        raise InvalidAccessTokenError(f"its exp is out of range: {error}") from error
