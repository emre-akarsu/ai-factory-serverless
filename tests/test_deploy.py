import ast
import asyncio
import importlib.util
import hashlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
# The default suite is offline and has no dependency on the deployment SDK.
# Run this same suite in the release venv to validate actual Modal decorators.
if importlib.util.find_spec("modal"):
    import modal_app as release
else:
    sdk_stub = MagicMock()
    # Preserve the standalone ASGI factory on machines without the SDK.
    for decorator in (sdk_stub.App.return_value.function, sdk_stub.concurrent, sdk_stub.asgi_app):
        decorator.return_value = lambda function: function
    with patch.dict("sys.modules", {"modal": sdk_stub}):
        import modal_app as release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.today = datetime.now(timezone.utc).date().isoformat()
        self.settings = {
            "EXPECTED_MODAL_WORKSPACE": "example",
            "MODAL_ENVIRONMENT": "demo",
            "MODAL_TOKEN_ID": "fixture",
            "MODAL_TOKEN_SECRET": "fixture",
            "MODAL_NET_SPEND_LIMIT_USD": "0",
            "MODAL_CAP_CHECKED_ON": self.today,
            "GITHUB_SHA": "a" * 40,
        }

    def test_unattested_settings_cannot_contact_modal(self):
        for field in self.settings:
            with self.subTest(field=field):
                env = self.settings.copy()
                env.pop(field)
                with patch.dict(os.environ, env, clear=True), patch.object(release, "modal") as sdk:
                    with self.assertRaises(ValueError):
                        release.deploy()
                    sdk.Workspace.from_context.assert_not_called()

    def test_paid_stale_and_invalid_revision_refused(self):
        for key, value in (("MODAL_NET_SPEND_LIMIT_USD", "1"), ("MODAL_CAP_CHECKED_ON", "2000-01-01"),
                           ("GITHUB_SHA", "main")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                release.release_settings({**self.settings, key: value}, self.today)

    def test_wrong_workspace_cannot_deploy(self):
        with patch.dict(os.environ, self.settings, clear=True), patch.object(release, "modal") as sdk, \
                patch.object(release.subprocess, "run") as command:
            sdk.Workspace.from_context.return_value.name = "other"
            with self.assertRaises(ValueError):
                release.deploy()
            command.assert_not_called()

    def test_tested_revision_targets_expected_environment_then_checks_endpoint(self):
        with patch.dict(os.environ, self.settings, clear=True), patch.object(release, "modal") as sdk, \
                patch.object(release.subprocess, "run") as command, patch.object(release, "check_health") as health:
            sdk.Workspace.from_context.return_value.name = "example"
            release.deploy()
            argv = command.call_args.args[0]
            self.assertEqual(argv[argv.index("--env") + 1], "demo")
            self.assertEqual(argv[argv.index("--tag") + 1], self.settings["GITHUB_SHA"])
            health.assert_called_once_with("demo")

    def test_health_response_is_verified(self):
        with patch.object(release, "modal") as sdk, patch.object(release, "urlopen") as opener:
            sdk.Function.from_name.return_value.get_web_url.return_value = "https://example.invalid"
            http = opener.return_value.__enter__.return_value
            http.status = 200
            http.read.return_value = b'{"status":"broken"}'
            with self.assertRaises(RuntimeError):
                release.check_health("demo")
            http.read.return_value = b'{"status":"ok"}'
            with patch("sys.stdout", new_callable=io.StringIO):
                release.check_health("demo")
            opener.assert_called_with("https://example.invalid/healthz", timeout=60)

    def test_cloud_registry_is_private_validated_and_binds_scope(self):
        from factory.web import read_registry
        digest = hashlib.sha256(b"synthetic-principal-token").hexdigest()
        registry = {"version": 1, "principals": [{"token_sha256": digest, "tenant": "alpha",
                    "app": "ops", "user": "reader", "role": "viewer"}]}
        with tempfile.TemporaryDirectory() as directory, patch.object(tempfile, "tempdir", directory):
            with patch.dict(os.environ, {"FACTORY_PRINCIPALS_JSON": json.dumps(registry)}, clear=True):
                release.install_principal_registry()
                path = Path(os.environ["FACTORY_PRINCIPALS_FILE"])
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                principal = read_registry(path)[digest]
                self.assertEqual(principal.scope(), {"tenant": "alpha", "app": "ops", "user": "reader"})
                self.assertEqual(principal.role, "viewer")
                path.unlink()
            with patch.dict(os.environ, {"FACTORY_PRINCIPALS_JSON": "{}"}, clear=True):
                with self.assertRaises(ValueError):
                    release.install_principal_registry()
                self.assertNotIn("FACTORY_PRINCIPALS_FILE", os.environ)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_custom_deployment_manifest_changes_the_served_response(self):
        from factory.web import make_asgi

        async def ask(handler, token):
            sent = []
            async def receive():
                return {"type": "http.request", "body": b'{"prompt":"What is the Atlas recovery window?"}'}
            async def send(event):
                sent.append(event)
            await handler({"type": "http", "path": "/v1/ask", "method": "POST",
                           "headers": [(b"authorization", ("Bearer " + token).encode()),
                                       (b"content-type", b"application/json")]}, receive, send)
            self.assertEqual(sent[0]["status"], 200)
            return json.loads(sent[1]["body"])

        async def inline(function, *args):
            return function(*args)

        token = "fixture-local-deployment-token"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            profile = root / "app.json"
            for enabled in (True, False):
                with self.subTest(enabled=enabled):
                    profile.write_text(json.dumps({"features": {"rag": enabled}}))
                    env = {"FACTORY_MANIFEST": str(profile), "FACTORY_API_TOKEN": token}
                    with patch.dict(os.environ, env, clear=True), patch.object(release, "state_volume", None), \
                            patch("factory.web.make_asgi", side_effect=lambda _, t: make_asgi(root / f"{enabled}.sqlite", t)):
                        entrypoint = getattr(release.api, "local", release.api)
                        with patch("asyncio.to_thread", inline):
                            result = asyncio.run(ask(entrypoint(), token))
                    self.assertEqual("24 hours" in result["answer"], enabled)
                    self.assertEqual("atlas" in result["citations"], enabled)

    def test_image_mount_matches_runtime_manifest_setting(self):
        source = ast.parse((ROOT / "modal_app.py").read_text())
        mount = next(node for node in ast.walk(source) if isinstance(node, ast.Call)
                     and getattr(node.func, "attr", None) == "add_local_file")
        self.assertEqual([node.id for node in mount.args], ["LOCAL_MANIFEST", "CONTAINER_MANIFEST"])
        endpoint = next(node for node in source.body if getattr(node, "name", "") == "api")
        env = next(k.value for k in endpoint.decorator_list[0].keywords if k.arg == "env")
        self.assertIn(("FACTORY_MANIFEST", "CONTAINER_MANIFEST"),
                      [(key.value, value.id) for key, value in zip(env.keys, env.values)])
        self.assertEqual(release.LOCAL_MANIFEST, ROOT / "app.json")
        self.assertEqual(release.CONTAINER_MANIFEST, "/root/app.json")

    def test_ephemeral_and_checkpoint_factories_wire_the_selected_database(self):
        volume = object()
        entrypoint = getattr(release.api, "local", release.api)
        with patch.dict(os.environ, {"FACTORY_API_TOKEN": "x" * 32}), \
                patch("factory.web.make_asgi") as make, patch("factory.checkpoint.checkpointed_asgi") as checkpoint:
            with patch.object(release, "state_volume", None):
                self.assertIs(entrypoint(), make.return_value)
                make.assert_called_once_with("/tmp/factory-demo.sqlite3", "x" * 32)
            with patch.object(release, "state_volume", volume):
                self.assertIs(entrypoint(), checkpoint.return_value)
                create, folder, handle = checkpoint.call_args.args
                self.assertEqual((folder, handle), ("/state", volume))
                create("/private/restore.sqlite")
                make.assert_called_with("/private/restore.sqlite", "x" * 32)

    def test_modal_caps_and_runtime_file_selection(self):
        source = ast.parse((ROOT / "modal_app.py").read_text())
        endpoint = next(node for node in source.body if getattr(node, "name", "") == "api")
        config = {k.arg: k.value for k in endpoint.decorator_list[0].keywords}
        expected = {"min_containers": 0, "buffer_containers": 0, "max_containers": 1,
                    "scaledown_window": 2, "cpu": (0.125, 1.0), "memory": (128, 256), "timeout": 30}
        self.assertEqual({key: ast.literal_eval(config[key]) for key in expected}, expected)
        self.assertTrue({"schedule", "gpu"}.isdisjoint(config))
        self.assertEqual(ast.literal_eval(config["volumes"].orelse), {})
        self.assertEqual(ast.literal_eval(endpoint.decorator_list[1].keywords[0].value), 1)
        for name in ("web.py", "ui.html", "catalog.json"):
            self.assertFalse(release.exclude_build_file(Path(name)))
        for name in (".env", "ops.sqlite3", "profile.toml", "key.pem", "private_registry.json"):
            self.assertTrue(release.exclude_build_file(Path(name)))
