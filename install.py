#!/usr/bin/env python3

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

PLUGIN_ID = "io.github.moorgv.protonvpn"
LEGACY_PLUGIN_ID = "local.protonvpn"
SOURCE = Path(__file__).resolve().parent
TARGET_CONFIG = Path.home() / ".config/omarchy"
TARGET = TARGET_CONFIG / "plugins" / PLUGIN_ID
BAR_SECTIONS = ("left", "centerBegin", "center", "centerEnd", "tray", "right")
FILES = ("Panel.qml", "ProtonButton.qml", "manifest.json", "bridge.py", "icon.svg")
DNS_GLOBAL = Path("/etc/NetworkManager/conf.d/20-omarchy-dns.conf")
DNS_HELPER = Path(__file__).resolve().parent / "configure_split_dns.py"
VPN_INTERFACE = Path("/sys/class/net/proton0")
ENV_DIR = Path.home() / ".config/environment.d"
ENV_FILE = ENV_DIR / "50-omarchy-protonvpn.conf"
ENV_CONTENT = "PROTON_LOADER_OVERRIDES=keyring=json\n"
PROTON_CONFIG_DIR = Path.home() / ".config/Proton"
SYSTEMCTL = "/usr/bin/systemctl"
MAX_BACKUPS = 3


def validate_icon(icon):
    if len(icon) > 65536 or len(icon) < 100:
        raise RuntimeError("The bundled Proton icon has an unexpected size.")
    lowered = icon.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered or b"@import" in lowered:
        raise RuntimeError("The icon contains disallowed XML or external styles.")
    root = ET.fromstring(icon)
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise RuntimeError("The icon is not SVG.")
    forbidden = {"script", "foreignObject", "image", "iframe", "audio", "video"}
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1]
        if name in forbidden:
            raise RuntimeError("The icon contains disallowed SVG content.")
        if name == "path" and element.attrib.get("fill", "").lower() == "white":
            raise RuntimeError("The icon still contains an opaque white background.")
        for key, value in element.attrib.items():
            if key.rsplit("}", 1)[-1] == "href" and not value.startswith("#"):
                raise RuntimeError("The icon references an external resource.")
            if "url(" in value.lower() and "url(#" not in value.lower():
                raise RuntimeError("The icon references an external resource.")


def stage_plugin():
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".protonvpn-staging-", dir=TARGET_CONFIG))
    try:
        for name in FILES:
            shutil.copy2(SOURCE / name, staging / name)
        validate_icon((staging / "icon.svg").read_bytes())
        os.chmod(staging / "bridge.py", 0o700)
        return staging
    except Exception:
        shutil.rmtree(staging)
        raise


def configure_keyring():
    if ENV_DIR.is_symlink() or ENV_FILE.is_symlink() or PROTON_CONFIG_DIR.is_symlink():
        raise RuntimeError("Keyring configuration path uses an unsupported symlink.")
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    temp_env = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=ENV_DIR,
                                         prefix=".50-omarchy-protonvpn-", delete=False) as output:
            temp_env = Path(output.name)
            output.write(ENV_CONTENT)
        os.chmod(temp_env, 0o644)
        os.replace(temp_env, ENV_FILE)
    finally:
        if temp_env is not None and temp_env.exists():
            temp_env.unlink()
    PROTON_CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if PROTON_CONFIG_DIR.stat().st_uid == os.geteuid():
        os.chmod(PROTON_CONFIG_DIR, 0o700)
    try:
        subprocess.run([SYSTEMCTL, "--user", "set-environment", "PROTON_LOADER_OVERRIDES=keyring=json"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def prune_backups(backup_root):
    backups = sorted(
        (path for path in backup_root.glob(PLUGIN_ID + ".backup-*") if path.is_dir()),
        key=lambda path: path.name,
    )
    for old in backups[:-MAX_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)


def reload_plugin():
    try:
        result = subprocess.run(["omarchy", "restart", "shell"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=100, check=False)
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result is None or result.returncode != 0:
        print("Plugin installed, but the shell did not restart. Run: omarchy restart shell")


def configure_dns_if_needed():
    if DNS_GLOBAL.is_symlink():
        raise RuntimeError("Omarchy's DNS configuration is a symlink; inspect it before installing.")
    if not DNS_GLOBAL.exists():
        return
    if VPN_INTERFACE.exists():
        raise RuntimeError("Disconnect Proton VPN, then run the installer again to configure DNS.")
    if not DNS_HELPER.is_file() or DNS_HELPER.is_symlink():
        raise RuntimeError("The bundled DNS helper is missing or uses an unsupported symlink.")
    privilege_tool = "/usr/bin/sudo" if sys.stdin.isatty() else "/usr/bin/pkexec"
    print("Configuring Omarchy DNS for Proton VPN; authorization may be requested.", flush=True)
    try:
        result = subprocess.run([privilege_tool, "/usr/bin/python3", str(DNS_HELPER)],
                                timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("DNS setup timed out. No widget files were installed.") from exc
    if result.returncode != 0 or DNS_GLOBAL.exists():
        raise RuntimeError("DNS setup did not complete. No widget files were installed.")


def print_keyring_notice():
    if "keyring=json" not in os.environ.get("PROTON_LOADER_OVERRIDES", ""):
        print("Configured Proton JSON keyring backend (no GNOME Keyring popups).")
        print("To sign in from this terminal before re-login: PROTON_LOADER_OVERRIDES=keyring=json protonvpn signin <username>")


def run_setup_only():
    configure_dns_if_needed()
    configure_keyring()
    print_keyring_notice()


def warn_if_legacy_installed():
    legacy = TARGET_CONFIG / "plugins" / LEGACY_PLUGIN_ID
    if legacy.exists() or legacy.is_symlink():
        print(
            f"Note: legacy plugin '{LEGACY_PLUGIN_ID}' is still present at {legacy}. "
            f"Remove it with: omarchy plugin remove {LEGACY_PLUGIN_ID}"
        )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Install or configure the Omarchy Proton VPN plugin.")
    parser.add_argument(
        "--setup-only",
        action="store_true",
        help="Configure Omarchy split DNS and Proton JSON keyring without copying plugin files.",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if os.geteuid() == 0:
        raise RuntimeError("Run this as your desktop user, not root.")
    if args.setup_only:
        run_setup_only()
        return
    if SOURCE.resolve() == TARGET.resolve():
        print("Plugin files are already installed at the target path; running setup only.")
        run_setup_only()
        return
    config = TARGET_CONFIG / "shell.json"
    if not config.is_file() or config.is_symlink() or TARGET.is_symlink():
        raise RuntimeError("The Omarchy configuration is missing or uses an unsupported symlink.")
    data = json.loads(config.read_text(encoding="utf-8"))
    layout = data.get("bar", {}).get("layout", {})
    right = layout.get("right")
    if not isinstance(right, list):
        raise RuntimeError("The bar's right section is missing from shell.json.")
    present = any(
        isinstance(item, dict) and item.get("id") == PLUGIN_ID
        for section in BAR_SECTIONS
        for item in (layout.get(section) if isinstance(layout.get(section), list) else ())
    )
    installed = TARGET.is_dir()
    if present != installed:
        raise RuntimeError("The widget directory and shell.json do not agree; inspect them before updating.")

    staging = stage_plugin()
    try:
        configure_dns_if_needed()
    except Exception:
        shutil.rmtree(staging)
        raise
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if installed:
        backup_root = TARGET_CONFIG / "plugin-backups"
        backup_root.mkdir(mode=0o700, exist_ok=True)
        backup = backup_root / (PLUGIN_ID + ".backup-" + stamp)
        try:
            TARGET.rename(backup)
            staging.rename(TARGET)
        except Exception:
            if not TARGET.exists() and backup.exists():
                backup.rename(TARGET)
            if staging.exists():
                shutil.rmtree(staging)
            raise
        prune_backups(backup_root)
        configure_keyring()
        print(f"Proton VPN widget updated. Previous plugin: {backup}")
        print_keyring_notice()
        warn_if_legacy_installed()
        reload_plugin()
        return

    temp_config = None
    backup = config.with_name("shell.json.protonvpn-backup-" + stamp)
    try:
        shutil.copy2(config, backup)
        right.insert(0, {"id": PLUGIN_ID})
        updated = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=TARGET_CONFIG,
                                         prefix=".shell.json.protonvpn-", delete=False) as output:
            temp_config = Path(output.name)
            output.write(updated)
        os.chmod(temp_config, config.stat().st_mode & 0o777)
        staging.rename(TARGET)
        os.replace(temp_config, config)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        if TARGET.exists():
            shutil.rmtree(TARGET)
        if temp_config is not None and temp_config.exists():
            temp_config.unlink()
        raise
    configure_keyring()
    print(f"Proton VPN widget installed. Previous shell config: {backup}")
    print_keyring_notice()
    warn_if_legacy_installed()
    reload_plugin()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Installation failed: {exc}", file=sys.stderr)
        sys.exit(1)
