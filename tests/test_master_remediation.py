"""Regression coverage for the master security, dashboard, cancellation and audio fixes."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import subprocess
import tarfile
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
import zipfile
from unittest.mock import patch

from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.authorization import Authorization


class _ChildModel:
    def complete(self, *args, **kwargs):
        return json.dumps({"goal": "cancel child", "assumptions": [], "steps": [{
            "id": "0", "objective": "Run the cancellable child process", "tool": "run_child",
            "inputs": {}, "depends_on": [], "verification": "Observe process termination",
        }]})


class MasterRemediationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.root.mkdir(exist_ok=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_tar_traversal_symlink_and_zip_bomb_are_rejected(self):
        from actions import file_processor as fp
        tar_slip = self.root / "slip.tar"
        with tarfile.open(tar_slip, "w") as archive:
            payload = b"escaped"
            member = tarfile.TarInfo("../escaped.txt")
            member.size = len(payload)
            import io
            archive.addfile(member, io.BytesIO(payload))
        tar_link = self.root / "link.tar"
        with tarfile.open(tar_link, "w") as archive:
            link = tarfile.TarInfo("link")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../escaped"
            archive.addfile(link)
        bomb = self.root / "bomb.zip"
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("large.txt", b"A" * 4096)

        with patch.object(fp.Path, "home", return_value=self.root), \
             patch.object(fp, "_approved_archive_roots", return_value=(self.root,)):
            slip_result = fp._process_archive(tar_slip, "extract", {"destination": str(self.root / "slip-out")})
            link_result = fp._process_archive(tar_link, "extract", {"destination": str(self.root / "link-out")})
            with patch.object(fp, "MAX_SINGLE_FILE_BYTES", 128), patch.object(fp, "MAX_TOTAL_EXTRACTED_BYTES", 256):
                bomb_result = fp._process_archive(bomb, "extract", {"destination": str(self.root / "bomb-out")})

        self.assertTrue(slip_result.startswith("Extract failed:"), slip_result)
        self.assertTrue(link_result.startswith("Extract failed:"), link_result)
        self.assertTrue(bomb_result.startswith("Extract failed:"), bomb_result)
        self.assertFalse((self.root / "escaped.txt").exists())
        self.assertFalse((self.root / "slip-out").exists())
        self.assertFalse((self.root / "link-out").exists())
        self.assertFalse((self.root / "bomb-out").exists())
        self.assertFalse(any(self.root.glob(".zorvex_extract_*")))

    def test_zip_metadata_is_bounded_before_zipfile_builds_entry_objects(self):
        from actions import file_processor as fp
        archive_path = self.root / "many-entries.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            for index in range(fp.MAX_ARCHIVE_FILES + 1):
                archive.writestr(f"entry-{index}.txt", b"x")
        with patch.object(fp.zipfile, "ZipFile", side_effect=AssertionError("ZipFile must not be constructed")):
            with self.assertRaisesRegex(ValueError, "more than 2000 entries"):
                fp._extract_zip(archive_path, self.root / "staging")

    def test_model_project_paths_and_owner_approval_gate(self):
        from actions import dev_agent
        for bad in ("", "../outside.py", "/tmp/outside.py", "C:/outside.py", "a/../../outside.py"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                dev_agent._project_parts(bad)
        workspace = self.root / "workspace"
        workspace.mkdir()
        external = self.root / "outside"
        external.mkdir()
        (workspace / "jump").symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            dev_agent._resolve_contained_path(workspace, "jump/owned.txt")

        auth = OwnerAuth(self.root / "owner.db")
        auth.enroll("master remediation test password")
        token = auth.login("master remediation test password")
        authority = Authorization(auth, Profiles(auth)).bind(token)
        plan = {"project_name": "review_me", "entry_point": "main.py",
                "files": [{"path": "main.py", "description": "entry", "imports": []}],
                "run_command": "python main.py", "dependencies": ["requests"]}

        def write_stub(file_info, project_dir, remaining_bytes, **kwargs):
            source = "print('approved only')\n"
            dev_agent._safe_write_text(project_dir / file_info["path"], source, remaining_bytes)
            return source

        with patch.object(dev_agent, "PROJECTS_DIR", self.root / "Projects"), \
             patch.object(dev_agent.Path, "home", return_value=self.root), \
             patch.object(dev_agent, "_plan_project", return_value=plan), \
             patch.object(dev_agent, "_write_file", side_effect=write_stub), \
             patch("core.confirm.request", return_value="approval is pending") as confirm, \
             patch.object(dev_agent, "_install_dependencies") as install, \
             patch.object(dev_agent, "_run_project") as execute:
            result = dev_agent._build_project("test project", "python", "review_me", 10,
                                              authority=authority)
            self.assertIn("approval_required=true", result)
            self.assertIn("approval is pending", result)
            self.assertTrue(Path(confirm.call_args.kwargs["detail"].splitlines()[0].replace("Project folder: ", "")).is_dir())
            install.assert_not_called()
            execute.assert_not_called()

    def test_locked_config_permissions_concurrency_and_corrupt_backup(self):
        from memory import config_manager as cm
        config_dir = self.root / "config"
        config_file = config_dir / "api_keys.json"
        with patch.object(cm, "CONFIG_DIR", config_dir), patch.object(cm, "CONFIG_FILE", config_file), \
             patch.object(cm, "_CORRUPT_CONFIG", None):
            with ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(lambda i: cm.save_assistant_config(f"Zorvex-{i}", f"Owner-{i}"), range(40)))
            data = cm.load_api_keys()
            self.assertEqual(data["assistant_name"].replace("Zorvex-", ""),
                             data["user_name"].replace("Owner-", ""))
            self.assertEqual(config_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(config_file.stat().st_mode & 0o777, 0o600)

            corrupt = b'{"gemini_api_key": '
            config_file.write_bytes(corrupt)
            with self.assertRaises(cm.ConfigCorruptError):
                cm.load_api_keys()
            backups = list(config_dir.glob("api_keys.json.corrupt.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), corrupt)
            with self.assertRaises(cm.ConfigCorruptError):
                cm.save_voice("Fenrir")
            self.assertEqual(config_file.read_bytes(), corrupt)

    def test_legacy_credentials_migrate_to_keychain_and_config_stays_secret_free(self):
        from memory import config_manager as cm
        config_dir = self.root / "keychain-config"
        config_file = config_dir / "api_keys.json"
        config_dir.mkdir(mode=0o700)
        legacy = {
            "gemini_api_key": "legacy-gemini-secret",
            "assistant_name": "Zorvex",
            "providers": {"creds": {"llm": {"api_key": "provider-secret"}}},
            "plugin_config": {"sample": {"access_token": "plugin-secret"}},
        }
        config_file.write_text(json.dumps(legacy), encoding="utf-8")
        secrets = {}

        def set_secret(account, secret):
            secrets[account] = secret

        def get_secret(account):
            return secrets.get(account)

        def delete_secret(account):
            secrets.pop(account, None)

        with patch.object(cm, "CONFIG_DIR", config_dir), patch.object(cm, "CONFIG_FILE", config_file), \
             patch.object(cm, "_CORRUPT_CONFIG", None), patch.object(cm, "_KEYCHAIN_MIGRATION_ATTEMPTED", False), \
             patch.object(cm, "_KEYCHAIN_MIGRATION_WARNING_SHOWN", False), \
             patch.object(cm.credential_store, "set_secret", side_effect=set_secret), \
             patch.object(cm.credential_store, "get_secret", side_effect=get_secret), \
             patch.object(cm.credential_store, "delete_secret", side_effect=delete_secret):
            loaded = cm.load_api_keys()
            self.assertEqual(loaded["gemini_api_key"], "legacy-gemini-secret")
            self.assertEqual(loaded["providers"]["creds"]["llm"]["api_key"], "provider-secret")
            self.assertEqual(loaded["plugin_config"]["sample"]["access_token"], "plugin-secret")
            stored_text = config_file.read_text(encoding="utf-8")
            for secret in ("legacy-gemini-secret", "provider-secret", "plugin-secret"):
                self.assertNotIn(secret, stored_text)
            self.assertEqual(len(json.loads(stored_text)["_zorvex_keychain_refs"]), 3)
            self.assertEqual(secrets["/gemini_api_key"], "legacy-gemini-secret")

    def test_failed_keychain_write_falls_back_to_private_config(self):
        from memory import config_manager as cm
        config_dir = self.root / "keychain-failure"
        config_file = config_dir / "api_keys.json"
        config_dir.mkdir(mode=0o700)
        config_file.write_text('{"assistant_name":"Zorvex"}\n', encoding="utf-8")
        with patch.object(cm, "CONFIG_DIR", config_dir), patch.object(cm, "CONFIG_FILE", config_file), \
             patch.object(cm, "_KEYCHAIN_MIGRATION_WARNING_SHOWN", False), \
             patch.object(cm.credential_store, "set_secret", side_effect=RuntimeError("Keychain locked")):
            fallback = cm._atomic_write_json(
                config_file, {"assistant_name": "Zorvex", "gemini_api_key": "new-secret"}
            )
        stored = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertTrue(fallback)
        self.assertEqual(stored["gemini_api_key"], "new-secret")
        self.assertNotIn("_zorvex_keychain_refs", stored)
        self.assertEqual(config_file.stat().st_mode & 0o777, 0o600)

    def test_keychain_readback_failure_falls_back_to_private_config(self):
        from memory import config_manager as cm
        config_dir = self.root / "keychain-readback-failure"
        config_file = config_dir / "api_keys.json"
        config_dir.mkdir(mode=0o700)
        with patch.object(cm, "CONFIG_DIR", config_dir), patch.object(cm, "CONFIG_FILE", config_file), \
             patch.object(cm, "_KEYCHAIN_MIGRATION_WARNING_SHOWN", True), \
             patch.object(cm.credential_store, "set_secret"), \
             patch.object(cm.credential_store, "get_secret",
                          side_effect=cm.credential_store.CredentialStoreError("Keychain read failed")):
            fallback = cm._atomic_write_json(
                config_file, {"assistant_name": "Zorvex", "gemini_api_key": "new-secret"}
            )
        stored = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertTrue(fallback)
        self.assertEqual(stored["gemini_api_key"], "new-secret")
        self.assertNotIn("_zorvex_keychain_refs", stored)
        self.assertEqual(config_file.stat().st_mode & 0o777, 0o600)

    def test_keychain_adapter_adds_reads_updates_and_deletes_without_cli_arguments(self):
        from memory import credential_store as store
        class FakeSecurity:
            kSecClass = "class"
            kSecClassGenericPassword = "generic"
            kSecAttrService = "service"
            kSecAttrAccount = "account"
            kSecReturnData = "return-data"
            kSecMatchLimit = "match-limit"
            kSecMatchLimitOne = "one"
            kSecValueData = "value-data"
            errSecSuccess = 0
            errSecItemNotFound = -1
            errSecDuplicateItem = -2

            def __init__(self):
                self.items = {}

            def SecItemCopyMatching(self, query, _result):
                value = self.items.get(query["account"])
                return (self.errSecItemNotFound, None) if value is None else (self.errSecSuccess, value)

            def SecItemAdd(self, item, _result):
                account = item["account"]
                if account in self.items:
                    return self.errSecDuplicateItem, None
                self.items[account] = item["value-data"]
                return self.errSecSuccess, object()

            def SecItemUpdate(self, query, fields):
                self.items[query["account"]] = fields["value-data"]
                return self.errSecSuccess

            def SecItemDelete(self, query):
                self.items.pop(query["account"], None)
                return self.errSecSuccess

        fake = FakeSecurity()
        with patch.object(store, "_security", return_value=fake):
            store.clear_cache_for_tests()
            store.set_secret("/gemini_api_key", "first-secret")
            self.assertEqual(store.get_secret("/gemini_api_key"), "first-secret")
            store.set_secret("/gemini_api_key", "rotated-secret")
            self.assertEqual(store.get_secret("/gemini_api_key"), "rotated-secret")
            store.delete_secret("/gemini_api_key")
            self.assertIsNone(store.get_secret("/gemini_api_key"))
            self.assertNotIn("/gemini_api_key", fake.items)
            store.clear_cache_for_tests()

    def test_tls_bootstrap_and_dashboard_tickets(self):
        from dashboard import server as dashboard
        from dashboard.server import DashboardServer
        from security import TicketStore
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography is not installed in this environment")
        with patch.object(dashboard, "BASE_DIR", self.root):
            self.assertTrue(dashboard._ensure_certs())
            certs = self.root / "config" / "certs"
            self.assertEqual(certs.stat().st_mode & 0o777, 0o700)
            self.assertEqual((certs / "zorvex.key").stat().st_mode & 0o777, 0o600)
            self.assertEqual((certs / "zorvex.crt").stat().st_mode & 0o777, 0o644)
            self.assertTrue(dashboard._ensure_certs())
            with patch.object(DashboardServer, "_ssl_enabled", return_value=True):
                certificate_view = object.__new__(DashboardServer)
                fingerprint = certificate_view.get_certificate_fingerprint()
            self.assertRegex(fingerprint, r"^(?:[A-F0-9]{2}:){31}[A-F0-9]{2}$")

        auth = OwnerAuth(self.root / "dashboard.db")
        auth.enroll("dashboard remediation test password")
        token = auth.login("dashboard remediation test password")
        tickets = TicketStore(auth)
        one = tickets.mint(token, "ws", "/ws")
        self.assertIsNone(tickets.consume(one, "ws", "/ws/phone-audio", auth.valid))
        self.assertIsNone(tickets.consume(one, "ws", "/ws", auth.valid))
        self.assertIsNotNone(tickets.consume(tickets.mint(token, "ws", "/ws"), "ws", "/ws", auth.valid))

        companion = DashboardServer(auth=auth)
        upload_dir = self.root / "uploads"
        upload_dir.mkdir()
        companion._uploads_dir = upload_dir
        (upload_dir / "sample.txt").write_text("one-use", encoding="utf-8")
        from fastapi.testclient import TestClient
        from starlette.websockets import WebSocketDisconnect
        client = TestClient(companion.app, base_url="https://testserver")
        try:
            raw = client.get("/uploads/sample.txt?token=" + token)
            self.assertEqual(raw.status_code, 401)
            response = client.post("/api/auth/ticket", headers={"Authorization": "Bearer " + token},
                                  json={"purpose": "download", "resource_id": "sample.txt"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            ticket = response.json()["ticket"]
            self.assertEqual(client.get("/uploads/sample.txt?ticket=" + ticket).text, "one-use")
            self.assertEqual(client.get("/uploads/sample.txt?ticket=" + ticket).status_code, 401)

            response = client.post("/api/auth/ticket", headers={"Authorization": "Bearer " + token},
                                  json={"purpose": "ws", "resource_id": "/ws"})
            ws_ticket = response.json()["ticket"]
            with client.websocket_connect("wss://testserver/ws?ticket=" + ws_ticket) as websocket:
                websocket.close()
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("wss://testserver/ws?ticket=" + ws_ticket):
                    pass
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("wss://testserver/ws?token=" + token):
                    pass
        finally:
            client.close()

    def test_task_cancellation_terminates_subprocess_group_before_terminal_state(self):
        if os.name != "posix":
            self.skipTest("process-group termination is a POSIX behavior")
        from core.intelligence.runtime import Runtime
        from core.intelligence.tools import Tool, Tools
        from core.sandbox import run as sandbox_run

        auth = OwnerAuth(self.root / "runtime.db")
        auth.enroll("cancellation remediation test password")
        token = auth.login("cancellation remediation test password")
        profiles = Profiles(auth)
        ids_path = self.root / "process_ids.json"
        ready_path = self.root / "child_ready.txt"
        marker_path = self.root / "child_terminated.txt"
        child_code = (
            "import pathlib,signal,time; "
            f"signal.signal(signal.SIGTERM, lambda *_: pathlib.Path({str(marker_path)!r}).write_text('term')); "
            f"pathlib.Path({str(ready_path)!r}).write_text('ready'); "
            "time.sleep(30)"
        )
        parent_code = (
            "import json,pathlib,subprocess,sys,time,os; "
            f"child=subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
            f"pathlib.Path({str(ids_path)!r}).write_text(json.dumps([os.getpid(),child.pid])); "
            "time.sleep(30)"
        )
        tools = Tools()

        async def run_child(inputs, authority, cancellation=None):
            authority.check(write=True, admin=True)
            return await asyncio.to_thread(
                sandbox_run, [sys.executable, "-c", parent_code], cwd=self.root,
                timeout=20, cancellation=cancellation,
            )

        tools.add(Tool("run_child", "Run a test process", {"type": "object", "properties": {}},
                       run_child, approval=True))
        runtime = Runtime(auth, profiles, tools)
        task = runtime.create(token, "run a cancellable test process", _ChildModel())["id"]

        async def cancel_running_task():
            await runtime.tick()
            runtime.approve(token, task, "0")
            worker = asyncio.create_task(runtime.tick())
            deadline = time.monotonic() + 5
            while (not ids_path.exists() or not ready_path.exists()) and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertTrue(ids_path.exists() and ready_path.exists(), "child process did not become ready")
            runtime.cancel(token, task)
            await asyncio.wait_for(worker, timeout=5)

        with patch("core.sandbox.os.killpg", wraps=os.killpg) as killpg:
            asyncio.run(cancel_running_task())
            self.assertTrue(any(call.args[1] == signal.SIGTERM for call in killpg.call_args_list))
        state = runtime.get(token, task)["state"]
        self.assertEqual(state, "cancelled")
        self.assertTrue(marker_path.exists(), "child in the process group did not receive SIGTERM")

    def test_child_environment_scrubs_credentials_and_sandbox_fails_closed(self):
        from core import sandbox

        probe = "import os,json; print(json.dumps({k:v for k,v in os.environ.items() if 'KEY' in k or 'TOKEN' in k or 'VAULT' in k}))"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "must-not-leak", "ZORVEX_VAULT_PATH": "/private/vault"}):
            result = sandbox.run([sys.executable, "-c", probe], cwd=self.root, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})

        with patch.object(sandbox.sys, "platform", "darwin"), patch.object(sandbox.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "sandbox-exec is unavailable"):
                sandbox._sandbox_argv([sys.executable, "-c", "pass"], self.root, True, False)

    def test_all_subprocesses_scrub_secret_environment_variables(self):
        from core import process as child_process
        original = child_process.install_subprocess_environment_filter()
        probe = (
            "import json,os; names=('GEMINI_API_KEY','AWS_SECRET_ACCESS_KEY','ZORVEX_VAULT_PATH'); "
            "print(json.dumps({k:os.environ[k] for k in names if k in os.environ}))"
        )
        try:
            with patch.dict(os.environ, {
                "GEMINI_API_KEY": "no-child", "AWS_SECRET_ACCESS_KEY": "no-child",
                "ZORVEX_VAULT_PATH": "/private/vault", "ZORVEX_DEPLOYMENT": "production",
            }):
                result = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                                        text=True, timeout=10, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {})
            self.assertIn("production", child_process.scrub_child_environment({
                "ZORVEX_DEPLOYMENT": "production"
            })["ZORVEX_DEPLOYMENT"])
        finally:
            if original is not None:
                child_process.restore_subprocess_class(original)

    def test_generated_command_paths_stay_inside_approved_workspaces(self):
        from core.sandbox import resolve_workspace_path, validate_workspace_dir
        from actions import code_helper
        allowed = self.root / "workspace-roots"
        allowed.mkdir()
        workspace = allowed / "project"
        workspace.mkdir()
        (workspace / "inside.py").write_text("pass\n", encoding="utf-8")
        self.assertEqual(validate_workspace_dir(workspace, roots=(allowed,)), workspace)
        self.assertEqual(resolve_workspace_path(workspace / "inside.py", roots=(allowed,), must_exist=True),
                         workspace / "inside.py")
        outside = self.root / "outside"
        outside.mkdir()
        with self.assertRaises(ValueError):
            validate_workspace_dir(outside, roots=(allowed,))
        (workspace / "escape").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            resolve_workspace_path(workspace / "escape" / "secret.py", roots=(allowed,))
        with patch.object(code_helper, "DESKTOP", allowed), \
             patch("core.sandbox._approved_workspace_roots", return_value=(allowed,)):
            self.assertEqual(code_helper._resolve_save_path("nested/generated.py", "python"),
                             allowed / "nested" / "generated.py")
            with self.assertRaises(ValueError):
                code_helper._resolve_save_path(str(outside / "generated.py"), "python")

    def test_plugin_requires_owner_authority_and_marks_output_unverified(self):
        from core.plugin_loader import PluginRecord, PluginRegistry
        auth = OwnerAuth(self.root / "plugin-owner.db")
        auth.enroll("plugin remediation test password")
        token = auth.login("plugin remediation test password")
        authority = Authorization(auth, Profiles(auth)).bind(token)
        registry = PluginRegistry({"sample": PluginRecord(name="sample", valid=True,
                                  run=lambda parameters: "operation returned")}, lambda _: None)
        with patch("core.plugin_loader.get_plugin_enabled", return_value=True):
            self.assertTrue(registry.run("sample", {}).startswith("status=failed"))
            result = registry.run("sample", {}, authority=authority)
        self.assertTrue(result.startswith("status=unverified"), result)
        self.assertIn("<<<UNTRUSTED source=pluginsample>>>", result)

    def test_plugin_discovery_never_executes_external_module_code(self):
        from core.plugin_loader import discover_plugins
        plugin_dir = self.root / "plugins"
        plugin_dir.mkdir()
        marker = self.root / "executed.txt"
        (plugin_dir / "sample.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('ran')\n"
            "PLUGIN = {'name': 'sample', 'description': 'demo'}\n"
            "def run(parameters): return 'ran'\n",
            encoding="utf-8",
        )
        registry = discover_plugins(plugin_dir, set(), logger=lambda _: None)
        self.assertFalse(marker.exists())
        self.assertFalse(registry.has("sample"))
        row = registry.list_for_ui()[0]
        self.assertTrue(row["blocked"])
        self.assertIn("isolated plugin runtime", row["error"])

    def test_persistent_terminal_refuses_to_start_unsandboxed_commands(self):
        from actions.terminal_tmux_runner import terminal_tmux_runner
        with patch("actions.terminal_tmux_runner._backend") as backend:
            with self.assertRaisesRegex(RuntimeError, "outside Zorvex's command sandbox"):
                terminal_tmux_runner({"action": "start", "cwd": str(self.root),
                                      "argv": [sys.executable, "-c", "pass"]})
            backend.assert_not_called()

    def test_integration_children_use_scrubbed_sandbox_and_confirmation_gate(self):
        from actions import repo_integrations as integrations
        from core.sandbox import validate_workspace_dir
        from types import SimpleNamespace
        import subprocess

        with patch.dict(os.environ, {"GEMINI_API_KEY": "never-child"}):
            with patch("core.sandbox.run", return_value=subprocess.CompletedProcess(
                    ["openspec", "--version"], 0, "1.2.3\n", "")) as runner:
                result = integrations._run(["openspec", "--version"], cwd=integrations.BASE_DIR)
        self.assertEqual(result["status"], "succeeded")
        runner.assert_called_once()
        child_env = runner.call_args.kwargs["env"]
        self.assertNotIn("GEMINI_API_KEY", child_env)
        self.assertTrue(runner.call_args.kwargs["sandboxed"])
        self.assertFalse(runner.call_args.kwargs["allow_network"])

        authority = SimpleNamespace(check=lambda **_: None)
        with patch("actions.repo_integrations._openspec", return_value={"status": "done"}) as execute, \
             patch("core.confirm.request", return_value="pending") as request:
            response = integrations.repo_integrations(
                {"integration": "openspec", "action": "init", "cwd": str(integrations.BASE_DIR)},
                authority=authority,
            )
            self.assertEqual(response, "pending")
            execute.assert_not_called()
            callback = request.call_args.kwargs["run"]
            self.assertTrue(callback().startswith("<<<UNTRUSTED source=openspec>>>"))
            execute.assert_called_once()

        with patch("actions.repo_integrations._cli_hub_command", return_value=["cli-hub"]):
            with self.assertRaisesRegex(RuntimeError, "installation and removal are disabled"):
                integrations._cli_anything("install", {"name": "untrusted-cli"})

    def test_sandbox_process_group_limit_kills_fork_bomb(self):
        from core import sandbox
        child_code = (
            "import subprocess,sys,time; "
            "children=[subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)']) "
            "for _ in range(10)]; time.sleep(10)"
        )
        with patch("core.sandbox._sandbox_argv",
                   side_effect=lambda argv, cwd, enabled, allow_network, writable_paths=(), **kwargs: (argv, None)), \
             patch("core.sandbox._process_group_count", return_value=5):
            with self.assertRaisesRegex(RuntimeError, "process-group limit"):
                sandbox.run([sys.executable, "-c", child_code], cwd=self.root,
                            timeout=15, sandboxed=True, workspace_roots=(self.root,),
                            max_processes=4)

    def test_process_group_timeout_kills_children_after_leader_exits(self):
        from core import sandbox
        marker = self.root / "orphan-survived.txt"
        child_code = (
            "import pathlib,time; time.sleep(1.5); "
            f"pathlib.Path({str(marker)!r}).write_text('survived')"
        )
        parent_code = (
            "import subprocess,sys; "
            f"subprocess.Popen([sys.executable,'-c',{child_code!r}])"
        )
        with self.assertRaises(subprocess.TimeoutExpired):
            sandbox.run([sys.executable, "-c", parent_code], cwd=self.root, timeout=0.3)
        time.sleep(1.7)
        self.assertFalse(marker.exists(), "a child survived after its group leader exited")

    def test_audio_resampling_echo_recovery_and_all_live_voices(self):
        import numpy as np
        from core.echo import EchoGuard
        from providers.audio import LinearPCM16Resampler
        from memory import config_manager as cm

        samples = (12000 * np.sin(2 * np.pi * 440 * np.arange(48000) / 48000)).astype("<i2")
        resampler = LinearPCM16Resampler(48000, 16000)
        result = b"".join(resampler.process(samples[index:index + 480].tobytes())
                            for index in range(0, samples.size, 480))
        self.assertEqual(len(result), 16000 * 2)

        echo = EchoGuard()
        silence = np.zeros(1024, dtype=np.int16)
        echo.note_output(silence, 16000, 0.5)
        echo.reset()
        voice = (4000 * np.sin(2 * np.pi * 440 * np.arange(1024) / 16000)).astype(np.int16)
        self.assertTrue(echo.is_user_speech(voice, 16000, 0.5))

        config_dir = self.root / "voice-config"
        with patch.object(cm, "CONFIG_DIR", config_dir), patch.object(cm, "CONFIG_FILE", config_dir / "api_keys.json"):
            for voice_name in ("Puck", "Charon", "Kore", "Fenrir", "Aoede", "Leda", "Orus", "Zephyr"):
                selected = cm.switch_voice_from_command(f"switch voice to {voice_name}")
                self.assertEqual(selected, voice_name)
                self.assertEqual(cm.get_voice(), voice_name)
            self.assertIsNone(cm.switch_voice_from_command("switch voice to unknown"))


if __name__ == "__main__":
    unittest.main()
