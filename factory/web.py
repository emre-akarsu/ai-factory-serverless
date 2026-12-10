"""Single-operator HTTP and ASGI interfaces for the factory runtime."""
import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 32_768
MAX_PROMPT = 2_000
DEADLINE = 10
WRITE_ROUTES = {"/v1/ask", "/v1/forget", "/v1/rfq", "/v1/rfq/agent"}


def response(status, data):
    return status, "application/json; charset=utf-8", json.dumps(data, allow_nan=False).encode()


def error(status, message):
    return response(status, {"error": message})


@dataclass(frozen=True)
class Principal:
    tenant: str
    app: str
    user: str
    role: str

    def scope(self):
        return {"tenant": self.tenant, "app": self.app, "user": self.user}


_VIEW_READ = re.compile(
    r"(?:what is my region[?.!]?|what is the [a-z0-9 -]{1,120}\??|who owns [a-z0-9 -]{1,80}\??"
    r"|show crm account [a-z][a-z0-9-]{0,31}|show receipt [0-9a-f]{64})", re.I | re.ASCII)


def read_registry(path):
    with path.open("rb") as stream:
        data = stream.read(131073)
    if len(data) > 131072:
        raise ValueError("Registry too large.")
    raw = json.loads(data)
    if (not isinstance(raw, dict) or set(raw) != {"version", "principals"}
            or type(raw["version"]) is not int or raw["version"] != 1):
        raise ValueError("Invalid registry.")
    entries = raw["principals"]
    if not isinstance(entries, list) or len(entries) > 512:
        raise ValueError("Invalid principal count.")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"token_sha256", "tenant", "app", "user", "role"}:
            raise ValueError("Invalid principal.")
        digest = entry["token_sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or digest in result:
            raise ValueError("Invalid token digest.")
        if (entry["role"] not in ("viewer", "operator")
                or any(not isinstance(entry[k], str) or not 0 < len(entry[k].strip()) <= 160
                       for k in ("tenant", "app", "user"))):
            raise ValueError("Invalid principal attributes.")
        result[digest] = Principal(entry["tenant"], entry["app"], entry["user"], entry["role"])
    return result


class Service:
    def __init__(self, db_path, token, tenant, app_id):
        registry = os.getenv("FACTORY_PRINCIPALS_FILE")
        identity_file = os.getenv("FACTORY_IDENTITY_FILE")
        self.identity = None
        if identity_file is not None:
            if not identity_file or registry is not None or token or os.getenv("FACTORY_API_TOKEN"):
                raise ValueError("JWT identity requires one identity file and no legacy credentials.")
            from .identity import IdentityVerifier
            self.identity = IdentityVerifier(identity_file)
        self.registry = Path(registry) if registry else None
        if self.registry:
            read_registry(self.registry)
        elif self.identity is None and (not isinstance(token, str) or not re.fullmatch(r"[!-~]{16,512}", token)):
            raise ValueError("Set FACTORY_API_TOKEN to a random secret of 16–512 printable ASCII characters.")
        from .engine import Engine, Features, from_manifest
        from .governance import Governance
        if not all(isinstance(value, str) and 0 < len(value.strip()) <= 160 for value in (tenant, app_id)):
            raise ValueError("Tenant and app IDs must be 1–160 characters.")
        manifest = os.getenv("FACTORY_MANIFEST")
        self.features = from_manifest(manifest) if manifest else Features()
        self.engine = Engine(db_path)
        self.governance = Governance(str(db_path) + ".governance.sqlite")
        self.auth = ("Bearer " + token).encode() if self.registry is None and self.identity is None else b""
        self.operator = Principal(tenant, app_id, "operator", "operator")
        self.jobs = threading.BoundedSemaphore(4)
        from .rfq import Procurement
        self.procurement = Procurement(db_path)
        self.rfq_ui = Path(__file__).with_name("rfq.html").read_bytes()
        self.ui = Path(__file__).with_name("ui.html").read_bytes()
        self.policy = "default-src 'none'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        for tag in ("script", "style"):
            hashes = []
            for page in (self.ui, self.rfq_ui):
                inline = page.split(("<" + tag + ">").encode())[1].split(("</" + tag + ">").encode())[0]
                hashes.append("'sha256-" + base64.b64encode(hashlib.sha256(inline).digest()).decode() + "'")
            self.policy += "; " + tag + "-src " + " ".join(hashes)

    def headers(self, content_type):
        return {"Content-Type": content_type, "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": self.policy, "X-Frame-Options": "DENY"}

    def authenticate(self, headers):
        credentials = headers.get("authorization", [])
        if len(credentials) != 1:
            return None
        supplied = credentials[0]
        if self.identity is not None:
            mapped = self.identity.resolve(supplied)
            return Principal(**mapped) if mapped is not None else None
        if self.registry is None:
            return self.operator if hmac.compare_digest(supplied, self.auth) else None
        if not re.fullmatch(rb"Bearer [!-~]{16,512}", supplied):
            return None
        digest = hashlib.sha256(supplied[7:]).hexdigest()
        return read_registry(self.registry).get(digest)

    def authorize(self, path, headers):
        try:
            principal = self.authenticate(headers)
        except (OSError, ValueError, RecursionError):
            return None, error(503, "Credential registry unavailable.")
        if principal is None:
            return None, error(401, "Operator access token required.")
        if path == "/v1/forget" and principal.role != "operator":
            return None, error(403, "Operator role required.")
        return principal, None

    def preflight(self, method, path, headers):
        if method == "GET" and path == "/":
            return 200, "text/html; charset=utf-8", self.ui
        if method == "GET" and path.partition("?")[0] in ("/rfq", "/rfq/"):
            return 200, "text/html; charset=utf-8", self.rfq_ui
        if method == "GET" and path == "/healthz":
            return response(200, {"status": "ok"})
        if path not in WRITE_ROUTES:
            return error(404, "Unknown route.")
        if method != "POST":
            return error(405, "POST required.")
        if path != "/v1/rfq/agent":
            _, denied = self.authorize(path, headers)
            if denied:
                return denied
        types = headers.get("content-type", [])
        if len(types) != 1 or types[0].partition(b";")[0].strip().lower() != b"application/json":
            return error(415, "Use application/json.")
        lengths = headers.get("content-length", [])
        if lengths:
            if len(lengths) != 1 or not re.fullmatch(rb"[0-9]{1,10}", lengths[0]):
                return error(400, "Invalid content length.")
            if int(lengths[0]) > MAX_BODY:
                return error(413, "Request too large.")
        return None

    def dispatch(self, path, body, headers):
        agent = path == "/v1/rfq/agent"
        if not agent:
            principal, denied = self.authorize(path, headers)
            if denied:
                return denied
            scope = principal.scope()
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            return error(400, "Expected a UTF-8 JSON object.")
        if not isinstance(data, dict):
            return error(400, "Expected a JSON object.")
        if path in ("/v1/rfq", "/v1/rfq/agent"):
            from .rfq import Fault, encoded
            if set(data) - {"action", "args", "key"}:
                return error(400, "Unknown envelope field.")
            if agent:
                supplied = headers.get("authorization", [])
                if len(supplied) != 1 or not re.fullmatch(rb"Bearer [A-Za-z0-9_-]{43}", supplied[0]):
                    return error(401, "Assistant grant required.")
                caller = {"credential": supplied[0][7:].decode("ascii")}
            else:
                if principal.role != "operator":
                    return error(403, "Operator role required.")
                caller = {"owner": encoded(scope)}
            try:
                result = self.procurement.call(**caller, action=data.get("action"), args=data.get("args",{}), key=data.get("key"))
                return response(200, result)
            except Fault as exc:
                return error(exc.status, str(exc))
            except Exception:
                return error(500, "Procurement request failed.")
        if path == "/v1/ask":
            if set(data) != {"prompt"}:
                return error(400, "Send only the prompt field.")
            prompt = data["prompt"]
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT:
                return error(400, "Send a prompt of 1–2000 characters.")
            try:
                prompt.encode("utf-8")
            except UnicodeEncodeError:
                return error(400, "Expected a Unicode prompt.")
            if principal.role == "viewer" and not _VIEW_READ.fullmatch(prompt.strip()):
                return error(403, "Viewer role permits only handbook, region, CRM and receipt lookups.")
        elif data:
            return error(400, "Send an empty object to erase operator data.")
        if not self.jobs.acquire(blocking=False):
            return error(429, "Busy. Retry shortly.")
        try:
            if not self.governance.allow_request(**scope, limit=60, window_seconds=60):
                return error(429, "Operator rate limit reached. Retry after one minute.")
            if path == "/v1/ask":
                return response(200, self.engine.ask(prompt, **scope, features=self.features))
            self.engine.forget(**scope)
            return response(200, {"erased": True})
        except Exception:
            return error(500, "The request could not be completed.")
        finally:
            self.jobs.release()


def normalized(headers):
    result = {}
    for key, value in headers:
        result.setdefault(key.decode("latin-1").lower(), []).append(value)
    return result


def make_asgi(db_path, token, tenant="demo", app_id="ops"):
    service = Service(db_path, token, tenant, app_id)

    async def application(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                if event["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif event["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return
        path = scope["path"]
        headers = normalized(scope["headers"])
        result = service.preflight(scope["method"], path, headers)
        if result is None:
            async def collect():
                body = bytearray()
                while True:
                    chunk = await receive()
                    if chunk["type"] == "http.disconnect":
                        raise ConnectionAbortedError
                    part = chunk.get("body", b"")
                    if len(body) + len(part) > MAX_BODY:
                        raise OverflowError
                    body.extend(part)
                    if not chunk.get("more_body"):
                        return bytes(body)
            try:
                body = await asyncio.wait_for(collect(), DEADLINE)
            except ConnectionAbortedError:
                return
            except OverflowError:
                result = error(413, "Request too large.")
            except asyncio.TimeoutError:
                result = error(408, "Request timed out.")
            else:
                result = await asyncio.to_thread(service.dispatch, path, body, headers)
        status, content_type, body = result
        headers = [(k.lower().encode(), v.encode()) for k, v in service.headers(content_type).items()]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    return application


def make_server(address, db_path, token, tenant="demo", app_id="ops"):
    service = Service(db_path, token, tenant, app_id)

    class Handler(BaseHTTPRequestHandler):
        timeout = DEADLINE
        server_version = "Factory"
        sys_version = ""

        def log_message(self, *args):
            pass  # Request targets and headers can contain accidentally pasted credentials.

        def handle_request(self):
            headers = normalized((k.encode("latin-1"), v.encode("latin-1")) for k, v in self.headers.items())
            result = service.preflight(self.command, self.path, headers)
            if result is None:
                if "transfer-encoding" in headers:
                    result = error(400, "Use a fixed content length.")
                elif "content-length" not in headers:
                    result = error(411, "Content length required.")
                else:
                    try:
                        length = int(headers["content-length"][0])
                        body = self.rfile.read(length)
                        result = service.dispatch(self.path, body, headers) if len(body) == length else error(400, "Incomplete body.")
                    except TimeoutError:
                        result = error(408, "Request timed out.")
            status, content_type, body = result
            self.send_response(status)
            for key, value in service.headers(content_type).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = handle_request

    return ThreadingHTTPServer(address, Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8180)
    parser.add_argument("--db", default="factory.sqlite")
    args = parser.parse_args()
    token = os.getenv("FACTORY_API_TOKEN", "")
    try:
        server = make_server((args.host, args.port), args.db, token,
                             os.getenv("FACTORY_TENANT", "demo"), os.getenv("FACTORY_APP", "ops"))
    except ValueError as exc:
        parser.error(str(exc))
    with server:
        print(f"Ops assistant listening on {args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
