#!/usr/bin/env python3

import ipaddress
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


GLOBAL_DNS = Path("/etc/NetworkManager/conf.d/20-omarchy-dns.conf")
RESOLVED = Path("/etc/systemd/resolved.conf")
BACKUP_ROOT = Path("/var/lib/omarchy-protonvpn-dns")
VPN_INTERFACE = Path("/sys/class/net/proton0")
ALLOWED_DOT_DISABLED = {"no", "false", "0", "off", "n", "f"}
NMCLI = "/usr/bin/nmcli"
SYSTEMCTL = "/usr/bin/systemctl"


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, check=False,
                            timeout=20)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr.strip()[:180]}")
    return result.stdout


def active_physical_profiles():
    profiles = []
    for line in command(NMCLI, "-t", "-f", "UUID,TYPE", "connection", "show", "--active").splitlines():
        uuid, _, kind = line.partition(":")
        if kind in {"802-11-wireless", "802-3-ethernet", "wifi", "ethernet"}:
            profiles.append(uuid)
    return profiles


def active_physical_devices():
    devices = []
    for line in command(NMCLI, "-t", "-f", "DEVICE,TYPE,STATE", "device", "status").splitlines():
        device, _, rest = line.partition(":")
        kind, _, state = rest.partition(":")
        if kind in {"wifi", "ethernet"} and state == "connected":
            devices.append(device)
    return devices


def configured_servers(path):
    contents = path.read_text(encoding="utf-8")
    if not contents.startswith("# Managed by omarchy-dns."):
        raise RuntimeError("The global DNS file is not managed by Omarchy.")
    match = re.search(r"^servers=(.+)$", contents, re.M)
    if not match:
        raise RuntimeError("Omarchy's global DNS file has no DNS servers.")
    return {str(ipaddress.ip_address(value.strip())) for value in match.group(1).split(",")}


def validate_resolved(path):
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.lstrip().startswith(("#", ";"))]
    if not lines or lines[0] != "[Resolve]":
        raise RuntimeError("systemd-resolved does not contain Omarchy's expected DNS settings.")
    has_dns = False
    dns_over_tls = None
    seen_dot = False
    for line in lines[1:]:
        if "=" not in line:
            raise RuntimeError("systemd-resolved has custom settings; refusing to replace them.")
        key, value = (part.strip() for part in line.split("=", 1))
        if key not in {"DNS", "FallbackDNS", "DNSOverTLS"}:
            raise RuntimeError("systemd-resolved has custom settings; refusing to replace them.")
        if key == "DNS":
            has_dns = bool(value)
        elif key == "DNSOverTLS":
            if seen_dot:
                raise RuntimeError("systemd-resolved has duplicate DNSOverTLS settings; refusing to replace them.")
            seen_dot = True
            if value == "opportunistic":
                dns_over_tls = "opportunistic"
            elif value.lower() in ALLOWED_DOT_DISABLED:
                dns_over_tls = "no"
            else:
                raise RuntimeError(
                    "systemd-resolved has strict or custom DNSOverTLS enabled; refusing to weaken or replace it."
                )
    if not has_dns:
        raise RuntimeError("systemd-resolved does not contain Omarchy's expected DNS settings.")
    return dns_over_tls


def managed_resolved_content(dns_over_tls):
    if dns_over_tls is None:
        return "[Resolve]\n"
    return f"[Resolve]\nDNSOverTLS={dns_over_tls}\n"


def profile_servers(uuid):
    raw = command(NMCLI, "-g", "ipv4.dns,ipv6.dns", "connection", "show", uuid)
    result = set()
    for value in re.split(r"[\s,;]+", raw):
        if value:
            try:
                result.add(str(ipaddress.ip_address(value)))
            except ValueError:
                pass
    return result


def atomic_write(path, contents, mode):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".omarchy-protonvpn-dns-", delete=False) as output:
        temporary = Path(output.name)
        output.write(contents)
    try:
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def reload_dns(devices):
    command(NMCLI, "general", "reload", "conf")
    for device in devices:
        command(NMCLI, "device", "reapply", device)
    command(SYSTEMCTL, "reload", "systemd-resolved.service")
    command(NMCLI, "general", "reload", "dns-full")


def apply():
    if VPN_INTERFACE.exists():
        raise RuntimeError("Disconnect Proton VPN before changing system DNS.")
    if GLOBAL_DNS.is_symlink() or RESOLVED.is_symlink() or BACKUP_ROOT.is_symlink():
        raise RuntimeError("Refusing to replace a symlinked DNS configuration.")
    if not GLOBAL_DNS.is_file() or not RESOLVED.is_file():
        raise RuntimeError("Select a DNS provider in Omarchy first; its configuration is missing.")
    servers = configured_servers(GLOBAL_DNS)
    dns_over_tls = validate_resolved(RESOLVED)
    resolved_contents = managed_resolved_content(dns_over_tls)
    profiles = active_physical_profiles()
    devices = active_physical_devices()
    if not profiles or not devices:
        raise RuntimeError("No active Wi-Fi or Ethernet connection was found.")
    for uuid in profiles:
        if not (servers & profile_servers(uuid)):
            raise RuntimeError("The active network profile does not contain Omarchy's DNS servers.")

    BACKUP_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_stat = BACKUP_ROOT.stat()
    if backup_stat.st_uid != os.geteuid() or backup_stat.st_mode & 0o022:
        raise RuntimeError("The DNS backup directory must be owned by the caller and not writable by others.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = BACKUP_ROOT / stamp
    backup.mkdir(mode=0o700)
    shutil.copy2(GLOBAL_DNS, backup / "20-omarchy-dns.conf")
    shutil.copy2(RESOLVED, backup / "resolved.conf")
    original_mode = RESOLVED.stat().st_mode & 0o777
    try:
        GLOBAL_DNS.unlink()
        atomic_write(RESOLVED, resolved_contents, original_mode)
        reload_dns(devices)
    except Exception:
        shutil.copy2(backup / "20-omarchy-dns.conf", GLOBAL_DNS)
        shutil.copy2(backup / "resolved.conf", RESOLVED)
        try:
            reload_dns(devices)
        except Exception:
            pass
        raise
    print(f"Split DNS enabled. Backup: {backup}")
    if dns_over_tls == "opportunistic":
        print("Preserved DNSOverTLS=opportunistic in /etc/systemd/resolved.conf.")
    print("Reconnect Proton VPN. Omarchy's chosen DNS stays on the physical network profile.")


def main():
    if os.geteuid() != 0:
        raise RuntimeError("Run with sudo, after selecting your DNS provider in Omarchy.")
    apply()


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"DNS setup failed: {exc}", file=sys.stderr)
        sys.exit(1)
