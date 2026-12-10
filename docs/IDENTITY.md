# Verify enterprise access tokens locally

The HTTP and ASGI services can accept signed OAuth access tokens from one configured issuer for one API audience. Every request resolves its verified subject through a server-owned mapping to a tenant, app, user and role. The operator controls that mapping. A token with extra tenant or role fields receives only the mapped permissions.

## Configure the resource server

Install the optional packages with `python -m pip install -r requirements-identity.txt`. Create a private, operator-writable configuration file using this shape. Replace the example modulus with the public RSA modulus supplied by your issuer. Use only public key fields.

```json
{
  "version": 1,
  "issuer": "https://id.example.com/tenant",
  "audience": "factory-mobile-api",
  "max_lifetime_seconds": 900,
  "jwks": {"keys": [
    {"kty": "RSA", "kid": "current", "alg": "RS256", "use": "sig", "e": "AQAB", "n": "<base64url public modulus>"}
  ]},
  "subjects": {
    "idp-subject-42": {"tenant": "north", "app": "support", "user": "operator-17", "role": "viewer"}
  },
  "revoked_jti": []
}
```

Remove legacy `FACTORY_API_TOKEN` and `FACTORY_PRINCIPALS_FILE` settings. Start the local server with `FACTORY_IDENTITY_FILE=/private/identity.json python -m factory.web --db /private/factory.sqlite`. The service binds to loopback by default. Client requests use `Authorization: Bearer <access-token>`. The browser's token field also accepts the access token. The dependency-free mode remains available when the identity feature is unset.

## Issuer and signing profile

Configure the identity provider to issue RS256 access tokens with a single string audience for this API. Use a distinct audience for each trust boundary. This profile accepts the JOSE headers `alg`, `typ` (`at+jwt` or `application/at+jwt`) and `kid`. Each token must include `iss`, `aud`, `sub`, `iat`, `exp`, `jti` and `client_id`. Keep system clocks synchronized. Optional `nbf` is enforced. A mapped subject identifies one local principal per issuer configuration. Deploy separate configurations or implement an explicitly authorized app selector for subjects that need multiple principals.

Retrieve the issuer’s JWKS through your existing trusted provisioning channel. Copy only the public RSA modulus, exponent and key ID, plus optional algorithm, use and verification key operations, into the local snapshot. The profile accepts 2048–4096 bit RSA keys with exponent 65537. No request-time key fetching or discovery is needed. Keep snapshot write access separate from service read access.

## Rotate, revoke and qualify

Publish a complete snapshot with a same-filesystem atomic rename. Add the next public key before switching issuer signing keys, allow the old key for the intended overlap, then remove it. Remove a subject to disable every mapped token for that subject. Revoke individual tokens with their issuer-unique `jti`, retaining entries through expiration. Each authorization decision reads the current snapshot. In-flight work already admitted can finish. Invalid replacement data fails closed with HTTP 503. An invalid token or missing subject returns HTTP 401.

Run `python -m unittest discover -s tests -p test_identity.py -v` after installing the optional dependencies. Qualification against your real identity provider requires a staging client and test tenant. Validate issuance and refresh on a mobile device using the provider SDK and authorization-code flow with PKCE. Exercise audience binding, key rollover, subject deprovisioning and revocation, including propagation across replicas. Capture outcomes and timing without retaining bearer tokens. The included tests use ephemeral test keys and verify API behavior locally. The standard container and Modal pilot images require an explicit identity-enabled build and protected snapshot mount to serve this configuration.

[JWT access token profile](https://www.rfc-editor.org/rfc/rfc9068) · [JWT implementation guidance](https://www.rfc-editor.org/rfc/rfc8725)
