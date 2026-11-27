import re

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from transcript.domain.recording import HIGHEST_USER_ID, UserId

_A_USER_ID = re.compile(r"[0-9]+")


class InvalidAccessTokenError(Exception):
    """Every token Transcript does not take: forged, expired, without an expiry, signed with
    anything but RS256, or naming no user."""


class AccessTokenVerifier:
    """Verifies the monolith's access token with its public key and reads the user it
    names."""

    def __init__(self, public_key: RSAPublicKey) -> None:
        self._public_key = public_key

    def user_of(self, token: str) -> UserId:
        """The user the token names in `sub`, once its signature and expiry hold."""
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
                options={"require": ["exp", "sub"], "verify_iat": False},
            )
        except jwt.InvalidTokenError as error:
            raise InvalidAccessTokenError(str(error)) from error
        subject: object = claims["sub"]
        if not isinstance(subject, str) or not _A_USER_ID.fullmatch(subject):
            raise InvalidAccessTokenError("its sub is not a user id")
        user_id = int(subject)
        if not 0 < user_id <= HIGHEST_USER_ID:
            raise InvalidAccessTokenError("its sub is not a user id")
        return UserId(user_id)
