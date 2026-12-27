import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent
PLUGIN_ID = "io.github.moorgv.protonvpn"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def extract_qml_blocks(source, type_name):
    blocks = []
    pattern = re.compile(rf"\b{re.escape(type_name)}\s*\{{")
    for match in pattern.finditer(source):
        start = match.end()
        depth = 1
        index = start
        while index < len(source) and depth > 0:
            char = source[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            index += 1
        blocks.append(source[start:index - 1])
    return blocks


bridge = load("proton_bridge", ROOT / "bridge.py")
installer = load("proton_installer", ROOT / "install.py")
dns_setup = load("proton_dns_setup", ROOT / "configure_split_dns.py")


class ManifestAndMarketplaceTests(unittest.TestCase):
    def test_manifest_and_root_files_meet_marketplace_requirements(self):
        manifest_path = ROOT / "manifest.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schemaVersion"], 1)
        self.assertEqual(manifest["id"], PLUGIN_ID)
        self.assertEqual(manifest["license"], "MIT")
        self.assertEqual(manifest["barWidget"]["defaultSection"], "right")
        self.assertTrue(manifest.get("repository"))
        self.assertTrue(manifest.get("homepage"))
        entry = manifest["entryPoints"]["barWidget"]
        self.assertTrue((ROOT / entry).is_file())
        for required in ("LICENSE", "README.md", "preview.png"):
            self.assertTrue((ROOT / required).is_file(), f"Missing root file: {required}")

    def test_no_symlinks_in_repository(self):
        symlinks = []
        for path in ROOT.rglob("*"):
            if ".git" in path.parts:
                continue
            if path.is_symlink():
                symlinks.append(str(path))
        self.assertEqual(symlinks, [])

    def test_panel_qml_safety_and_compatibility_guards(self):
        panel_source = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        self.assertIn(f'moduleName: "{PLUGIN_ID}"', panel_source)
        self.assertIn(f'ipcTarget: "{PLUGIN_ID}"', panel_source)
        self.assertIn("anchorItem: barButton", panel_source)
        self.assertNotIn("cornerAnchor", panel_source)
        self.assertNotIn("100000", panel_source)
        self.assertIn("function plainText(", panel_source)
        self.assertIn("root.plainText(root.connection.server)", panel_source)
        self.assertIn("Style.duration(", panel_source)
        self.assertIsNone(re.search(r"duration:\s*\d+", panel_source))

        text_blocks = extract_qml_blocks(panel_source, "Text")
        self.assertGreater(len(text_blocks), 20)
        for index, block in enumerate(text_blocks):
            self.assertIn("textFormat: Text.PlainText", block, f"Panel.qml Text block #{index} lacks PlainText")

    def test_proton_button_qml_uses_theme_font_and_motion(self):
        button_source = (ROOT / "ProtonButton.qml").read_text(encoding="utf-8")
        self.assertNotIn("JetBrainsMono Nerd Font", button_source)
        self.assertIn("Style.duration(", button_source)
        self.assertIsNone(re.search(r"duration:\s*\d+", button_source))

        text_blocks = extract_qml_blocks(button_source, "Text")
        self.assertEqual(len(text_blocks), 2)
        for index, block in enumerate(text_blocks):
            self.assertIn("textFormat: Text.PlainText", block, f"ProtonButton.qml Text block #{index} lacks PlainText")


class BridgeTests(unittest.TestCase):
    def test_connected_status_and_settings(self):
        def fake(*args, **_kwargs):
            return {
                ("status",): "Status: Connected\nServer: CH-US#1 in Zürich, via Switzerland\nLoad: 21%\nProtocol: wireguard\n",
                ("config", "list"): "Setting            Value\n-----------------  --------------------\nkill-switch        standard\nnetshield          malware-ads-trackers\n",
            }[args]
        with patch.object(bridge, "run_cli", side_effect=fake):
            state = bridge.status()
        self.assertEqual(state["serverName"], "CH-US#1")
        self.assertEqual(state["load"], 21)
        self.assertEqual(state["killSwitch"], "standard")
        self.assertEqual(state["netshield"], "malware-ads-trackers")

    def test_connection_state_cleans_control_chars_and_bounds_length(self):
        long_server = "SE#12\x1b\t in " + ("Stockholm " * 25)
        raw = f"Status: Connected\nServer: {long_server}\nLoad: 15%\nProtocol: wire\x07guard\n"
        with patch.object(bridge, "run_cli", return_value=raw):
            state = bridge.connection_state()
        self.assertNotRegex(state["server"], r"[\x00-\x1f\x7f]")
        self.assertLessEqual(len(state["server"]), 128)
        self.assertEqual(state["serverName"], "SE#12")
        self.assertEqual(state["protocol"], "wire guard")

    def test_resolve_cli_falls_back_to_path_lookup(self):
        with patch.object(bridge.Path, "is_file", return_value=False), \
             patch.object(bridge.shutil, "which", return_value="/usr/local/bin/protonvpn") as which_call:
            self.assertEqual(bridge.resolve_cli(), "/usr/local/bin/protonvpn")
            which_call.assert_called_once_with("protonvpn")

    def test_unknown_status_is_not_reported_as_disconnected(self):
        with patch.object(bridge, "run_cli", return_value="unexpected"):
            with self.assertRaisesRegex(RuntimeError, "Unexpected status format"):
                bridge.status()

    def test_connection_state_surfaces_cli_error(self):
        with patch.object(bridge, "run_cli", return_value="Error: Not signed in.\n"):
            with self.assertRaisesRegex(RuntimeError, "Error: Not signed in"):
                bridge.connection_state()

    def test_lightweight_state_does_not_read_settings(self):
        with patch.object(bridge, "run_cli", return_value="Status: Disconnected\n") as call:
            state = bridge.connection_state()
        self.assertFalse(state["connected"])
        self.assertEqual(state["serverName"], "")
        call.assert_called_once_with("status", timeout=15, accept_nonzero=True)

    def test_disconnect_uses_verified_state_after_cli_exit_error(self):
        with patch.object(bridge, "run_cli", side_effect=RuntimeError("CLI exited with an error")), \
             patch.object(bridge, "connection_state", return_value={"connected": False}):
            self.assertEqual(bridge.action(["disconnect"])["state"], {"connected": False})
        with patch.object(bridge, "run_cli", side_effect=RuntimeError("CLI exited with an error")), \
             patch.object(bridge, "connection_state", return_value={"connected": True}):
            with self.assertRaisesRegex(RuntimeError, "CLI exited"):
                bridge.action(["disconnect"])

    def test_action_allowlist_and_kill_switch_guard(self):
        with patch.object(bridge, "run_cli") as call:
            with self.assertRaises(ValueError):
                bridge.action(["server", "US#1;touch /tmp/unsafe"])
            call.assert_not_called()
            bridge.action(["country", "se"])
            call.assert_called_once_with("connect", "--country", "SE", timeout=95)
        with patch.object(bridge, "connection_state", return_value={"connected": True}) as state_call, \
             patch.object(bridge, "run_cli") as call:
            with self.assertRaisesRegex(RuntimeError, "Disconnect the VPN"):
                bridge.action(["kill-switch", "off"])
            state_call.assert_called_once_with()
            call.assert_not_called()

    def test_proton_env_forces_json_keyring(self):
        self.assertEqual(bridge.proton_env({})["PROTON_LOADER_OVERRIDES"], "keyring=json")
        self.assertEqual(
            bridge.proton_env({"PROTON_LOADER_OVERRIDES": "foo=bar"})["PROTON_LOADER_OVERRIDES"],
            "foo=bar,keyring=json",
        )
        self.assertEqual(
            bridge.proton_env({"PROTON_LOADER_OVERRIDES": "keyring=secretservice,foo=bar"})["PROTON_LOADER_OVERRIDES"],
            "foo=bar,keyring=json",
        )

    def test_run_cli_passes_json_keyring_env_and_handles_missing_binary(self):
        with tempfile.TemporaryDirectory() as folder:
            proton_dir = Path(folder) / "Proton"
            completed = subprocess.CompletedProcess([bridge.CLI, "status"], 0, stdout="ok", stderr="")
            with patch.object(bridge, "PROTON_CONFIG_DIR", proton_dir), \
                 patch.object(bridge, "resolve_cli", return_value=bridge.CLI), \
                 patch.object(bridge.subprocess, "run", return_value=completed) as run:
                output = bridge.run_cli("status")
            self.assertEqual(output, "ok")
            self.assertEqual(run.call_args.kwargs["env"]["PROTON_LOADER_OVERRIDES"], "keyring=json")
            self.assertEqual(proton_dir.stat().st_mode & 0o777, 0o700)
            with patch.object(bridge, "PROTON_CONFIG_DIR", proton_dir), \
                 patch.object(bridge, "resolve_cli", return_value=bridge.CLI), \
                 patch.object(bridge.subprocess, "run", side_effect=FileNotFoundError):
                with self.assertRaisesRegex(RuntimeError, "not installed"):
                    bridge.run_cli("status")

    def test_bridge_lock_uses_valid_runtime_dir_and_falls_back_to_private_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime_dir = root / "runtime"
            runtime_dir.mkdir(mode=0o700)
            os.chmod(runtime_dir, 0o700)
            fallback_dir = root / "fallback"

            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime_dir)}, clear=False), \
                 patch.object(bridge, "FALLBACK_LOCK_DIR", fallback_dir):
                self.assertEqual(bridge.lock_path(), runtime_dir / bridge.LOCK_NAME)
                with bridge.bridge_lock(timeout=1.0):
                    lock_file = runtime_dir / bridge.LOCK_NAME
                    self.assertTrue(lock_file.is_file())
                    self.assertEqual(lock_file.stat().st_mode & 0o777, 0o600)

            # Group/world-accessible runtime dir must be rejected in favor of private fallback
            insecure_runtime = root / "insecure-runtime"
            insecure_runtime.mkdir(mode=0o755)
            os.chmod(insecure_runtime, 0o755)
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(insecure_runtime)}, clear=False), \
                 patch.object(bridge, "FALLBACK_LOCK_DIR", fallback_dir):
                self.assertEqual(bridge.lock_path(), fallback_dir / bridge.LOCK_NAME)
                self.assertNotIn(tempfile.gettempdir(), str(bridge.lock_path()).replace(str(root), ""))
                with bridge.bridge_lock(timeout=1.0):
                    self.assertEqual(fallback_dir.stat().st_mode & 0o777, 0o700)
                    self.assertTrue((fallback_dir / bridge.LOCK_NAME).is_file())

            # Missing XDG_RUNTIME_DIR also uses private fallback, never /tmp
            env_without_runtime = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
            with patch.dict(os.environ, env_without_runtime, clear=True), \
                 patch.object(bridge, "FALLBACK_LOCK_DIR", fallback_dir):
                self.assertEqual(bridge.lock_path(), fallback_dir / bridge.LOCK_NAME)

            # Permissive lock file mode is tightened to 0600, and symlinked fallback dir is rejected
            lock_file = runtime_dir / bridge.LOCK_NAME
            os.chmod(lock_file, 0o644)
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime_dir)}, clear=False):
                with bridge.bridge_lock(timeout=1.0):
                    self.assertEqual(lock_file.stat().st_mode & 0o777, 0o600)

            symlink_fallback = root / "fallback-link"
            os.symlink(fallback_dir, symlink_fallback)
            with patch.dict(os.environ, env_without_runtime, clear=True), \
                 patch.object(bridge, "FALLBACK_LOCK_DIR", symlink_fallback):
                with self.assertRaisesRegex(RuntimeError, "symlink"):
                    with bridge.bridge_lock(timeout=1.0):
                        pass

    def test_bridge_lock_rejects_symlink_fifo_hardlink_and_foreign_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runtime_dir = root / "runtime"
            runtime_dir.mkdir(mode=0o700)
            os.chmod(runtime_dir, 0o700)
            lock_file = runtime_dir / bridge.LOCK_NAME

            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime_dir)}, clear=False):
                # Symlink
                target = root / "real"
                target.write_text("x", encoding="utf-8")
                os.symlink(target, lock_file)
                with self.assertRaisesRegex(RuntimeError, "symlink"):
                    with bridge.bridge_lock(timeout=0.5):
                        pass
                lock_file.unlink()

                # FIFO (non-regular file)
                os.mkfifo(lock_file, 0o600)
                with self.assertRaisesRegex(RuntimeError, "regular file"):
                    with bridge.bridge_lock(timeout=0.5):
                        pass
                lock_file.unlink()

                # Hardlink (multiple links)
                os.link(target, lock_file)
                with self.assertRaisesRegex(RuntimeError, "multiple links"):
                    with bridge.bridge_lock(timeout=0.5):
                        pass
                lock_file.unlink()

                # Foreign owner simulated via fstat
                lock_file.touch(mode=0o600)
                real_fstat = os.fstat
                call_count = {"n": 0}

                def fake_fstat(fd):
                    st = real_fstat(fd)
                    call_count["n"] += 1
                    if call_count["n"] == 2:
                        # 1st call is directory fstat, 2nd is lock file fstat
                        return os.stat_result((
                            st.st_mode, st.st_ino, st.st_dev, st.st_nlink,
                            st.st_uid + 1, st.st_gid, st.st_size,
                            st.st_atime, st.st_mtime, st.st_ctime,
                        ))
                    return st

                with patch.object(bridge.os, "fstat", side_effect=fake_fstat):
                    with self.assertRaisesRegex(RuntimeError, "owned by the current user"):
                        with bridge.bridge_lock(timeout=0.5):
                            pass

    def test_bridge_lock_times_out_when_held(self):
        with tempfile.TemporaryDirectory() as folder:
            runtime_dir = Path(folder) / "runtime"
            runtime_dir.mkdir(mode=0o700)
            os.chmod(runtime_dir, 0o700)
            lock_file = runtime_dir / bridge.LOCK_NAME
            held_fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                started = time.monotonic()
                with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime_dir)}, clear=False):
                    with self.assertRaisesRegex(RuntimeError, "Timed out"):
                        with bridge.bridge_lock(timeout=0.15):
                            pass
                elapsed = time.monotonic() - started
                self.assertGreaterEqual(elapsed, 0.1)
                self.assertLess(elapsed, 2.0)
            finally:
                fcntl.flock(held_fd, fcntl.LOCK_UN)
                os.close(held_fd)


class InstallerTests(unittest.TestCase):
    def test_installs_into_config_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            config_dir = Path(folder) / ".config" / "omarchy"
            config_dir.mkdir(parents=True)
            config = config_dir / "shell.json"
            original = {"version": 1, "bar": {"layout": {"right": [{"id": "omarchy.network"}]}}}
            config.write_text(json.dumps(original), encoding="utf-8")
            target = config_dir / "plugins" / PLUGIN_ID
            with patch.object(installer, "TARGET_CONFIG", config_dir), \
                 patch.object(installer, "TARGET", target), \
                 patch.object(installer, "DNS_GLOBAL", Path(folder) / "omarchy-dns.conf"), \
                 patch.object(installer, "configure_keyring") as keyring_call, \
                 patch.object(installer, "reload_plugin"):
                installer.main([])
            installed = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(installed["bar"]["layout"]["right"][0]["id"], PLUGIN_ID)
            self.assertTrue((target / "Panel.qml").is_file())
            backups = list(config_dir.glob("shell.json.protonvpn-backup-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text()), original)
            keyring_call.assert_called_once_with()

    def test_update_replaces_plugin_without_editing_shell_config(self):
        with tempfile.TemporaryDirectory() as folder:
            config_dir = Path(folder) / ".config" / "omarchy"
            target = config_dir / "plugins" / PLUGIN_ID
            target.mkdir(parents=True)
            (target / "old-file").write_text("previous version")
            config = config_dir / "shell.json"
            original = {"bar": {"layout": {"right": [{"id": PLUGIN_ID}]}}}
            config.write_text(json.dumps(original))
            before = config.read_bytes()
            with patch.object(installer, "TARGET_CONFIG", config_dir), \
                 patch.object(installer, "TARGET", target), \
                 patch.object(installer, "DNS_GLOBAL", Path(folder) / "omarchy-dns.conf"), \
                 patch.object(installer, "configure_keyring") as keyring_call, \
                 patch.object(installer, "reload_plugin"):
                installer.main([])
            self.assertEqual(config.read_bytes(), before)
            self.assertTrue((target / "ProtonButton.qml").is_file())
            backups = list((config_dir / "plugin-backups").glob(PLUGIN_ID + ".backup-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "old-file").read_text(), "previous version")
            keyring_call.assert_called_once_with()

    def test_update_works_in_all_bar_sections(self):
        for section in ("left", "centerBegin", "center", "centerEnd", "tray", "right"):
            with self.subTest(section=section), tempfile.TemporaryDirectory() as folder:
                config_dir = Path(folder) / ".config" / "omarchy"
                target = config_dir / "plugins" / PLUGIN_ID
                target.mkdir(parents=True)
                layout = {section: [{"id": PLUGIN_ID}]}
                if section != "right":
                    layout["right"] = []
                (config_dir / "shell.json").write_text(json.dumps({"bar": {"layout": layout}}))
                with patch.object(installer, "TARGET_CONFIG", config_dir), \
                     patch.object(installer, "TARGET", target), \
                     patch.object(installer, "DNS_GLOBAL", Path(folder) / "omarchy-dns.conf"), \
                     patch.object(installer, "configure_keyring"), \
                     patch.object(installer, "reload_plugin"):
                    installer.main([])
                self.assertTrue((target / "Panel.qml").is_file())

    def test_setup_only_runs_dns_and_keyring_without_touching_shell_config(self):
        with tempfile.TemporaryDirectory() as folder:
            config_dir = Path(folder) / ".config" / "omarchy"
            target = config_dir / "plugins" / PLUGIN_ID
            with patch.object(installer, "TARGET_CONFIG", config_dir), \
                 patch.object(installer, "TARGET", target), \
                 patch.object(installer, "configure_dns_if_needed") as dns_call, \
                 patch.object(installer, "configure_keyring") as keyring_call, \
                 patch.object(installer, "reload_plugin") as reload_call:
                installer.main(["--setup-only"])
            dns_call.assert_called_once_with()
            keyring_call.assert_called_once_with()
            reload_call.assert_not_called()
            self.assertFalse(config_dir.exists())
            self.assertFalse(target.exists())

    def test_update_prunes_old_plugin_backups(self):
        with tempfile.TemporaryDirectory() as folder:
            config_dir = Path(folder) / ".config" / "omarchy"
            target = config_dir / "plugins" / PLUGIN_ID
            target.mkdir(parents=True)
            backup_root = config_dir / "plugin-backups"
            backup_root.mkdir(parents=True)
            for index in range(4):
                (backup_root / f"{PLUGIN_ID}.backup-2026010{index}T000000000000Z").mkdir()
            (config_dir / "shell.json").write_text(
                json.dumps({"bar": {"layout": {"right": [{"id": PLUGIN_ID}]}}}))
            with patch.object(installer, "TARGET_CONFIG", config_dir), \
                 patch.object(installer, "TARGET", target), \
                 patch.object(installer, "DNS_GLOBAL", Path(folder) / "omarchy-dns.conf"), \
                 patch.object(installer, "configure_keyring"), \
                 patch.object(installer, "reload_plugin"):
                installer.main([])
            remaining = sorted(path.name for path in backup_root.glob(PLUGIN_ID + ".backup-*"))
            self.assertEqual(len(remaining), installer.MAX_BACKUPS)
            self.assertNotIn(f"{PLUGIN_ID}.backup-20260100T000000000000Z", remaining)
            self.assertNotIn(f"{PLUGIN_ID}.backup-20260101T000000000000Z", remaining)

    def test_configure_keyring_writes_env_and_secures_proton_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            env_dir = Path(folder) / "environment.d"
            env_file = env_dir / "50-omarchy-protonvpn.conf"
            proton_dir = Path(folder) / "Proton"
            with patch.object(installer, "ENV_DIR", env_dir), \
                 patch.object(installer, "ENV_FILE", env_file), \
                 patch.object(installer, "PROTON_CONFIG_DIR", proton_dir), \
                 patch.object(installer.subprocess, "run") as run:
                installer.configure_keyring()
            self.assertEqual(env_file.read_text(encoding="utf-8"), "PROTON_LOADER_OVERRIDES=keyring=json\n")
            self.assertEqual(proton_dir.stat().st_mode & 0o777, 0o700)
            run.assert_called_once_with(
                [installer.SYSTEMCTL, "--user", "set-environment", "PROTON_LOADER_OVERRIDES=keyring=json"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False,
            )
            symlink_env = Path(folder) / "env-link"
            os.symlink(env_file, symlink_env)
            with patch.object(installer, "ENV_DIR", env_dir), \
                 patch.object(installer, "ENV_FILE", symlink_env), \
                 patch.object(installer, "PROTON_CONFIG_DIR", proton_dir):
                with self.assertRaisesRegex(RuntimeError, "symlink"):
                    installer.configure_keyring()

    def test_bundled_icon_has_no_opaque_background(self):
        installer.validate_icon((ROOT / "icon.svg").read_bytes())
        bad = b'<svg xmlns="http://www.w3.org/2000/svg"><path fill="white" d="M 0 0"/></svg>' + b' ' * 100
        with self.assertRaisesRegex(RuntimeError, "white background"):
            installer.validate_icon(bad)

    def test_installer_runs_one_time_dns_setup_before_plugin_update(self):
        with tempfile.TemporaryDirectory() as folder:
            config_dir = Path(folder) / ".config" / "omarchy"
            target = config_dir / "plugins" / PLUGIN_ID
            target.mkdir(parents=True)
            (target / "old-file").write_text("previous version")
            (config_dir / "shell.json").write_text(
                json.dumps({"bar": {"layout": {"right": [{"id": PLUGIN_ID}]}}}))
            dns_global = Path(folder) / "omarchy-dns.conf"
            dns_global.write_text("selected DNS")
            with patch.object(installer, "TARGET_CONFIG", config_dir), \
                 patch.object(installer, "TARGET", target), \
                 patch.object(installer, "DNS_GLOBAL", dns_global), \
                 patch.object(installer, "VPN_INTERFACE", Path(folder) / "proton0"), \
                 patch.object(installer.sys.stdin, "isatty", return_value=True), \
                 patch.object(installer.subprocess, "run") as run, \
                 patch.object(installer, "configure_keyring"), \
                 patch.object(installer, "reload_plugin"):
                run.return_value.returncode = 0
                run.side_effect = lambda *_args, **_kwargs: (dns_global.unlink(), run.return_value)[1]
                installer.main([])
            self.assertFalse(dns_global.exists())
            self.assertTrue((target / "Panel.qml").is_file())
            run.assert_called_once_with(
                ["/usr/bin/sudo", "/usr/bin/python3", str(installer.DNS_HELPER)],
                timeout=120, check=False)

    def test_dns_failure_leaves_installed_plugin_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            config_dir = Path(folder) / ".config" / "omarchy"
            target = config_dir / "plugins" / PLUGIN_ID
            target.mkdir(parents=True)
            (target / "old-file").write_text("previous version")
            (config_dir / "shell.json").write_text(
                json.dumps({"bar": {"layout": {"right": [{"id": PLUGIN_ID}]}}}))
            dns_global = Path(folder) / "omarchy-dns.conf"
            dns_global.write_text("selected DNS")
            with patch.object(installer, "TARGET_CONFIG", config_dir), \
                 patch.object(installer, "TARGET", target), \
                 patch.object(installer, "DNS_GLOBAL", dns_global), \
                 patch.object(installer, "VPN_INTERFACE", Path(folder) / "proton0"), \
                 patch.object(installer.sys.stdin, "isatty", return_value=True), \
                 patch.object(installer, "configure_keyring") as keyring_call, \
                 patch.object(installer.subprocess, "run") as run:
                run.return_value.returncode = 1
                with self.assertRaisesRegex(RuntimeError, "DNS setup did not complete"):
                    installer.main([])
            self.assertEqual((target / "old-file").read_text(), "previous version")
            self.assertEqual(list(config_dir.glob(".protonvpn-staging-*")), [])
            keyring_call.assert_not_called()

    def test_installer_does_not_request_privilege_while_vpn_is_connected(self):
        with tempfile.TemporaryDirectory() as folder:
            dns_global = Path(folder) / "omarchy-dns.conf"
            dns_global.touch()
            vpn_interface = Path(folder) / "proton0"
            vpn_interface.touch()
            with patch.object(installer, "DNS_GLOBAL", dns_global), \
                 patch.object(installer, "VPN_INTERFACE", vpn_interface), \
                 patch.object(installer.subprocess, "run") as run:
                with self.assertRaisesRegex(RuntimeError, "Disconnect Proton VPN"):
                    installer.configure_dns_if_needed()
            run.assert_not_called()


class SplitDnsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.global_dns = root / "20-omarchy-dns.conf"
        self.resolved = root / "resolved.conf"
        self.backups = root / "backups"
        self.vpn_interface = root / "proton0"
        self.global_dns.write_text(
            "# Managed by omarchy-dns.\n[global-dns]\n[global-dns-domain-*]\n"
            "servers=1.1.1.1,1.0.0.1\n")
        self.resolved.write_text("[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=opportunistic\n")
        for name, value in (("GLOBAL_DNS", self.global_dns), ("RESOLVED", self.resolved),
                            ("BACKUP_ROOT", self.backups), ("VPN_INTERFACE", self.vpn_interface)):
            patcher = patch.object(dns_setup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_preserves_physical_profile_dns_and_removes_global_override(self):
        with patch.object(dns_setup, "active_physical_profiles", return_value=["wifi-uuid"]), \
             patch.object(dns_setup, "active_physical_devices", return_value=["wlan0"]), \
             patch.object(dns_setup, "profile_servers", return_value={"1.1.1.1", "1.0.0.1"}), \
             patch.object(dns_setup, "reload_dns") as reload_call:
            dns_setup.apply()
        self.assertFalse(self.global_dns.exists())
        self.assertEqual(self.resolved.read_text(), "[Resolve]\nDNSOverTLS=opportunistic\n")
        self.assertEqual(len(list(self.backups.iterdir())), 1)
        reload_call.assert_called_once_with(["wlan0"])

    def test_preserves_disabled_and_omitted_dns_over_tls(self):
        cases = (
            ("[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=no\n", "[Resolve]\nDNSOverTLS=no\n"),
            ("[Resolve]\nDNS=1.1.1.1\nFallbackDNS=9.9.9.9\n", "[Resolve]\n"),
        )
        for initial, expected in cases:
            with self.subTest(initial=initial):
                self.global_dns.write_text(
                    "# Managed by omarchy-dns.\n[global-dns]\n[global-dns-domain-*]\n"
                    "servers=1.1.1.1,1.0.0.1\n")
                self.resolved.write_text(initial)
                with patch.object(dns_setup, "active_physical_profiles", return_value=["wifi-uuid"]), \
                     patch.object(dns_setup, "active_physical_devices", return_value=["wlan0"]), \
                     patch.object(dns_setup, "profile_servers", return_value={"1.1.1.1"}), \
                     patch.object(dns_setup, "reload_dns"):
                    dns_setup.apply()
                self.assertFalse(self.global_dns.exists())
                self.assertEqual(self.resolved.read_text(), expected)

    def test_refuses_to_weaken_strict_or_duplicate_dns_over_tls(self):
        cases = (
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=yes\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=true\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=1\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=on\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=YES\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=opportunistic\nDNSOverTLS=yes\n",
            "[Resolve]\nDNS=1.1.1.1\nDNSOverTLS=no\nDNSOverTLS=no\n",
        )
        for content in cases:
            with self.subTest(content=content):
                self.resolved.write_text(content)
                with self.assertRaisesRegex(RuntimeError, "DNSOverTLS"):
                    dns_setup.apply()
                self.assertTrue(self.global_dns.exists())
                self.assertEqual(self.resolved.read_text(), content)

    def test_refuses_when_physical_profile_would_lose_selected_dns(self):
        original = self.resolved.read_text()
        with patch.object(dns_setup, "active_physical_profiles", return_value=["wifi-uuid"]), \
             patch.object(dns_setup, "active_physical_devices", return_value=["wlan0"]), \
             patch.object(dns_setup, "profile_servers", return_value={"8.8.8.8"}):
            with self.assertRaisesRegex(RuntimeError, "does not contain"):
                dns_setup.apply()
        self.assertTrue(self.global_dns.exists())
        self.assertEqual(self.resolved.read_text(), original)

    def test_refuses_while_proton_tunnel_is_present(self):
        self.vpn_interface.touch()
        with self.assertRaisesRegex(RuntimeError, "Disconnect Proton VPN"):
            dns_setup.apply()
        self.assertTrue(self.global_dns.exists())

    def test_refuses_to_replace_unrelated_resolver_settings(self):
        self.resolved.write_text("[Resolve]\nDNS=1.1.1.1\nDNSSEC=yes\n")
        with self.assertRaisesRegex(RuntimeError, "custom settings"):
            dns_setup.apply()
        self.assertTrue(self.global_dns.exists())

    def test_restores_config_if_reload_fails(self):
        original_global = self.global_dns.read_text()
        original_resolved = self.resolved.read_text()
        with patch.object(dns_setup, "active_physical_profiles", return_value=["wifi-uuid"]), \
             patch.object(dns_setup, "active_physical_devices", return_value=["wlan0"]), \
             patch.object(dns_setup, "profile_servers", return_value={"1.1.1.1"}), \
             patch.object(dns_setup, "reload_dns", side_effect=[RuntimeError("reload failed"), None]):
            with self.assertRaisesRegex(RuntimeError, "reload failed"):
                dns_setup.apply()
        self.assertEqual(self.global_dns.read_text(), original_global)
        self.assertEqual(self.resolved.read_text(), original_resolved)


if __name__ == "__main__":
    unittest.main()
