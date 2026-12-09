import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from factory.web import Service

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    jwt = rsa = None


@unittest.skipUnless(jwt and rsa, "install requirements-identity.txt for optional JWT verifier")
class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "identity.json"
        env = patch.dict(os.environ, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FACTORY_PRINCIPALS_FILE", None)
        os.environ.pop("FACTORY_API_TOKEN", None)
        os.environ["FACTORY_IDENTITY_FILE"] = str(self.path)
        self.config = {
            "version": 1, "issuer": "https://issuer.example.test", "audience": "mobile-api",
            "max_lifetime_seconds": 900, "jwks": {"keys": [self.public_key(self.signing_key, "current")]},
            "subjects": {
                "viewer-1": {"tenant": "north", "app": "support", "user": "lee", "role": "viewer"},
                "owner-1": {"tenant": "south", "app": "support", "user": "lee", "role": "operator"}},
        }
        self.publish()
        self.service = self.open_service()
        self.addCleanup(self.service.engine.close)

    def open_service(self, token=""):
        return Service(str(Path(self.temp.name) / "runtime.sqlite"), token, "default", "app")

    @staticmethod
    def public_key(key, kid):
        return dict(json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), kid=kid,
                    use="sig", alg="RS256")

    def publish(self):
        update = self.path.with_suffix(".next")
        update.write_text(json.dumps(self.config), encoding="utf-8")
        update.replace(self.path)

    def token(self, *, claims=None, header=None, key=None, omit=()):
        now = int(time.time())
        values = {"iss": self.config["issuer"], "aud": "mobile-api", "sub": "viewer-1",
                  "iat": now - 1, "exp": now + 120, "jti": "fixture-1", "client_id": "mobile"}
        values.update(claims or {})
        for name in omit:
            del values[name]
        headers = {"kid": "current", "typ": "at+jwt", **(header or {})}
        return jwt.encode(values, key or self.signing_key, algorithm="RS256", headers=headers).encode()

    @staticmethod
    def headers(token):
        return {"authorization": [b"Bearer " + token]}

    def status(self, token, path="/v1/ask", prompt="Who owns Orion?"):
        payload = {"prompt": prompt} if path == "/v1/ask" else {}
        return self.service.dispatch(path, json.dumps(payload).encode(), self.headers(token))[0]

    def test_mapped_identity_drives_scope_and_role(self):
        signed = self.token(claims={"tenant": "south", "role": "operator"})
        principal = self.service.authenticate(self.headers(signed))
        self.assertEqual(principal.scope(), {"tenant": "north", "app": "support", "user": "lee"})
        self.assertEqual(self.status(signed), 200)
        self.assertEqual(self.status(signed, path="/v1/forget"), 403)
        self.assertEqual(self.status(signed, prompt="Remember my region is Oslo"), 403)
        self.assertEqual(self.status(self.token(claims={"sub": "owner-1"}), path="/v1/forget"), 200)

    def test_claim_boundaries(self):
        now = int(time.time())
        for alternate in ({"iss": "https://second.example.test"}, {"aud": "other"},
                          {"aud": ["mobile-api", "other"]}, {"sub": "unknown"},
                          {"exp": now - 1}, {"nbf": now + 120}, {"iat": now + 60},
                          {"exp": now + 901}, {"exp": str(now + 60)}, {"jti": "x"*257}):
            with self.subTest(field=list(alternate)):
                self.assertEqual(self.status(self.token(claims=alternate)), 401)
        for name in ("iss", "aud", "sub", "client_id", "jti", "iat", "exp"):
            with self.subTest(missing=name):
                self.assertEqual(self.status(self.token(omit=(name,))), 401)

    def test_type_key_and_header_binding(self):
        for token in (self.token(header={"typ": "JWT"}), self.token(header={"kid": "retired"}),
                      self.token(key=self.other_key), b"static-test-operator", b"x" * 8193):
            self.assertEqual(self.status(token), 401)
        duplicated = self.headers(self.token())
        duplicated["authorization"] *= 2
        self.assertIsNone(self.service.authenticate(duplicated))

    def test_atomic_subject_revocation_and_bad_update(self):
        token = self.token()
        self.assertEqual(self.status(token), 200)
        self.config["subjects"].pop("viewer-1")
        self.publish()
        self.assertEqual(self.status(token), 401)
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(self.status(token), 503)
        self.path.unlink()
        self.assertEqual(self.status(token), 503)
        self.publish()
        self.assertEqual(self.status(self.token(claims={"sub": "owner-1"})), 200)

    def test_key_rotation_and_specific_token_revocation(self):
        current = self.token()
        new = self.token(header={"kid": "next"}, key=self.other_key, claims={"jti": "fixture-2"})
        self.assertEqual(self.status(new), 401)
        self.config["jwks"]["keys"].append(self.public_key(self.other_key, "next"))
        self.publish()
        self.assertEqual([self.status(t) for t in (current, new)], [200, 200])
        self.config["revoked_jti"] = ["fixture-1"]
        self.publish()
        self.assertEqual([self.status(t) for t in (current, new)], [401, 200])
        self.config["jwks"]["keys"] = self.config["jwks"]["keys"][1:]
        self.config["revoked_jti"] = []
        self.publish()
        self.assertEqual([self.status(t) for t in (current, new)], [401, 200])

    def test_reject_invalid_configuration_and_mixed_modes(self):
        with self.assertRaises(ValueError):
            self.open_service("fixture-operator-token")
        with patch.dict(os.environ, {"FACTORY_PRINCIPALS_FILE": str(self.path)}), self.assertRaises(ValueError):
            self.open_service()
        with patch.dict(os.environ, {"FACTORY_IDENTITY_FILE": ""}), self.assertRaises(ValueError):
            self.open_service()
        self.config["jwks"]["keys"].append(self.config["jwks"]["keys"][0])
        self.publish()
        with self.assertRaises(ValueError):
            self.open_service()
        self.path.write_bytes(b" " * 131073)
        with self.assertRaises(ValueError):
            self.open_service()
