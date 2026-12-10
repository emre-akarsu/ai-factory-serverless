"""Verify JWT access tokens against an operator-pinned local identity snapshot."""
import json
from pathlib import Path
import re
from threading import Lock
from urllib.parse import urlsplit


MAX_CONFIG = 128 * 1024
MAX_TOKEN = 8192
_NAME = re.compile(r"[A-Za-z0-9._~-]{1,128}")
_COMPACT = re.compile(rb"Bearer ([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")


def bounded_text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value == value.strip() and value.isprintable())


def unique_object(pairs):
    data = {}
    for name, value in pairs:
        if name in data:
            raise ValueError("Duplicate property in identity settings.")
        data[name] = value
    return data


def parse_snapshot(raw, jwt):
    config = json.loads(raw, object_pairs_hook=unique_object)
    required = {"version", "issuer", "audience", "max_lifetime_seconds", "jwks", "subjects"}
    if (not isinstance(config, dict) or not required <= config.keys() <= required | {"revoked_jti"}
            or type(config["version"]) is not int or config["version"] != 1):
        raise ValueError("Invalid identity settings.")
    issuer, audience = config["issuer"], config["audience"]
    if not bounded_text(issuer, 512) or not bounded_text(audience, 256):
        raise ValueError("Invalid identity issuer or audience.")
    location = urlsplit(issuer)
    if (location.scheme != "https" or not location.hostname or location.username is not None
            or location.password is not None or location.query or location.fragment):
        raise ValueError("Configure an HTTPS issuer identifier.")
    lifetime = config["max_lifetime_seconds"]
    if type(lifetime) is not int or not 1 <= lifetime <= 86400:
        raise ValueError("Invalid access token lifetime.")
    jwks = config["jwks"]
    if (not isinstance(jwks, dict) or set(jwks) != {"keys"} or not isinstance(jwks["keys"], list)
            or len(jwks["keys"]) > 16):
        raise ValueError("Invalid pinned JWKS.")
    keys = {}
    for jwk in jwks["keys"]:
        required_key = {"kty", "kid", "n", "e"}
        if not isinstance(jwk, dict) or not required_key <= jwk.keys() <= required_key | {"alg", "use", "key_ops"}:
            raise ValueError("Supply only public verification key material.")
        kid = jwk["kid"]
        if (not isinstance(kid, str) or not _NAME.fullmatch(kid) or kid in keys or jwk["kty"] != "RSA"
                or jwk.get("alg", "RS256") != "RS256" or jwk.get("use", "sig") != "sig"
                or jwk.get("key_ops", ["verify"]) != ["verify"] or jwk["e"] != "AQAB"
                or not isinstance(jwk["n"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{342,683}", jwk["n"])):
            raise ValueError("Invalid RSA verification key.")
        try:
            key = jwt.PyJWK.from_dict(jwk, algorithm="RS256").key
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError) as exc:
            raise ValueError("Unreadable RSA verification key.") from exc
        if not 2048 <= key.key_size <= 4096:
            raise ValueError("Unsupported RSA key size.")
        keys[kid] = key
    subjects = config["subjects"]
    if not isinstance(subjects, dict) or len(subjects) > 512:
        raise ValueError("Invalid subject mapping.")
    for sub, entry in subjects.items():
        if (not bounded_text(sub, 256) or not isinstance(entry, dict)
                or set(entry) != {"tenant", "app", "user", "role"}
                or entry["role"] not in ("operator", "viewer")
                or not all(bounded_text(entry[k], 160) for k in ("tenant", "app", "user"))):
            raise ValueError("Invalid mapped principal.")
    revoked = config.get("revoked_jti", [])
    if not isinstance(revoked, list) or len(revoked) > 2048 or not all(bounded_text(v, 256) for v in revoked):
        raise ValueError("Invalid revoked token IDs.")
    return issuer, audience, lifetime, keys, subjects, frozenset(revoked)


class IdentityVerifier:
    def __init__(self, filename):
        try:
            import jwt
            from jwt.algorithms import has_crypto
        except ImportError as exc:
            raise ValueError("Install requirements-identity.txt for JWT identity mode.") from exc
        if not has_crypto:
            raise ValueError("Install requirements-identity.txt for RSA verification.")
        self.jwt = jwt
        self.path = Path(filename)
        self._lock = Lock()
        self._raw = None
        self._snapshot = None
        self.snapshot()

    def snapshot(self):
        # Opening on every decision observes atomic replacements, even with identical mtime.
        # Parse the signing keys only if the bounded file contents changed.
        with self._lock, self.path.open("rb") as stream:
            raw = stream.read(MAX_CONFIG + 1)
            if len(raw) > MAX_CONFIG:
                raise ValueError("Identity settings exceed the allowed size.")
            if raw != self._raw:
                self._snapshot = parse_snapshot(raw, self.jwt)
                self._raw = raw
            return self._snapshot

    def resolve(self, supplied):
        if not isinstance(supplied, bytes) or len(supplied) > MAX_TOKEN:
            return None
        matched = _COMPACT.fullmatch(supplied)
        if not matched:
            return None
        token = matched.group(1)
        issuer, audience, lifetime, keys, subjects, revoked = self.snapshot()
        jwt = self.jwt
        try:
            header = jwt.get_unverified_header(token)
            if (set(header) != {"typ", "alg", "kid"} or header["alg"] != "RS256"
                    or header["typ"] not in ("at+jwt", "application/at+jwt")
                    or not isinstance(header["kid"], str) or header["kid"] not in keys):
                return None
            claims = jwt.decode(token, keys[header["kid"]], algorithms=["RS256"], issuer=issuer,
                                audience=audience, options={"strict_aud": True, "require":
                                ["iss", "aud", "sub", "iat", "exp", "client_id", "jti"]})
            # Keep the one-audience contract on hosts with older system JWT packages, too.
            if (claims["aud"] != audience or claims["iss"] != issuer
                    or any(type(claims[k]) is not int for k in ("iat", "exp"))
                    or ("nbf" in claims and type(claims["nbf"]) is not int)
                    or not 0 < claims["exp"] - claims["iat"] <= lifetime
                    or not all(bounded_text(claims[k], 256) for k in ("sub", "client_id", "jti"))
                    or claims["jti"] in revoked):
                return None
            return subjects.get(claims["sub"])
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError, RecursionError):
            return None
