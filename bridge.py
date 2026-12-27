#!/usr/bin/env python3

import asyncio
from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

CLI = "/usr/bin/protonvpn"
KEYRING_OVERRIDE = "keyring=json"
PROTON_CONFIG_DIR = Path.home() / ".config" / "Proton"
FALLBACK_LOCK_DIR = Path.home() / ".cache" / "omarchy-protonvpn"
LOCK_NAME = "omarchy-protonvpn.lock"
LOCK_TIMEOUT = 30.0
LOCK_POLL_INTERVAL = 0.05
SERVER_NAME = re.compile(r"[A-Za-z0-9#-]{1,64}\Z")
COUNTRY = re.compile(r"[A-Za-z]{2}\Z")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
MAX_SERVERS = 25000


def clean_text(value, max_len=128):
    cleaned = CONTROL_CHARS.sub(" ", str(value or ""))
    return " ".join(cleaned.split())[:max_len]


def resolve_cli():
    candidate = Path(CLI)
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return CLI
    return shutil.which("protonvpn") or CLI


def ensure_proton_config_dir():
    if PROTON_CONFIG_DIR.is_symlink():
        raise RuntimeError("Proton config directory must not be a symlink.")
    PROTON_CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if PROTON_CONFIG_DIR.stat().st_uid == os.geteuid():
        os.chmod(PROTON_CONFIG_DIR, 0o700)


def proton_env(base=None):
    env = dict(os.environ if base is None else base)
    raw = env.get("PROTON_LOADER_OVERRIDES", "")
    items = [entry.strip() for entry in raw.split(",") if entry.strip() and not entry.strip().startswith("keyring=")]
    items.append(KEYRING_OVERRIDE)
    env["PROTON_LOADER_OVERRIDES"] = ",".join(items)
    return env


def _open_private_dir(path, create=False):
    path = Path(path)
    if create:
        if path.is_symlink():
            raise RuntimeError("Lock directory must not be a symlink.")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    dir_fd = os.open(path, flags)
    try:
        dir_stat = os.fstat(dir_fd)
        if not stat.S_ISDIR(dir_stat.st_mode) or dir_stat.st_uid != os.geteuid():
            raise RuntimeError("Lock directory must be owned by the current user.")
        if dir_stat.st_mode & 0o077:
            if not create:
                raise RuntimeError("Lock directory must not be accessible to other users.")
            os.fchmod(dir_fd, 0o700)
            dir_stat = os.fstat(dir_fd)
            if dir_stat.st_mode & 0o077:
                raise RuntimeError("Lock directory permissions could not be secured.")
        return dir_fd
    except BaseException:
        os.close(dir_fd)
        raise


def open_lock_dir():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        runtime_dir = Path(runtime)
        if runtime_dir.is_absolute():
            try:
                return _open_private_dir(runtime_dir, create=False)
            except (OSError, RuntimeError):
                pass
    return _open_private_dir(FALLBACK_LOCK_DIR, create=True)


def lock_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        runtime_dir = Path(runtime)
        if runtime_dir.is_absolute():
            try:
                dir_fd = _open_private_dir(runtime_dir, create=False)
                os.close(dir_fd)
                return runtime_dir / LOCK_NAME
            except (OSError, RuntimeError):
                pass
    return FALLBACK_LOCK_DIR / LOCK_NAME


@contextmanager
def bridge_lock(timeout=LOCK_TIMEOUT):
    dir_fd = open_lock_dir()
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(LOCK_NAME, flags, 0o600, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError("Lock file must not be a symlink.") from exc
        raise
    finally:
        os.close(dir_fd)
    locked = False
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise RuntimeError("Lock file must be a regular file.")
        if file_stat.st_uid != os.geteuid():
            raise RuntimeError("Lock file must be owned by the current user.")
        if file_stat.st_nlink != 1:
            raise RuntimeError("Lock file must not have multiple links.")
        if file_stat.st_mode & 0o077:
            os.fchmod(fd, 0o600)
            if os.fstat(fd).st_mode & 0o077:
                raise RuntimeError("Lock file permissions could not be secured.")

        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Timed out waiting for another Proton VPN operation to finish.") from exc
                time.sleep(min(LOCK_POLL_INTERVAL, remaining))
        yield
    finally:
        try:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def run_cli(*args, timeout=20, accept_nonzero=False):
    ensure_proton_config_dir()
    binary = resolve_cli()
    try:
        result = subprocess.run(
            [binary, *args], capture_output=True, text=True, timeout=timeout,
            check=False, env=proton_env(),
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Proton VPN CLI is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Proton VPN timed out.") from exc
    if result.returncode and not accept_nonzero:
        lines = [line.strip() for line in (result.stdout + "\n" + result.stderr).splitlines()]
        error = next((line for line in lines if line.startswith("Error:")), "")
        raise RuntimeError(error[:240] or "Command failed. Check Proton VPN CLI.")
    return result.stdout


def connection_state():
    raw = run_cli("status", timeout=15, accept_nonzero=True)
    match = re.search(r"^Status: (Connected|Disconnected)\s*$", raw, re.M)
    if not match:
        lines = [line.strip() for line in raw.splitlines()]
        error = next((line for line in lines if line.startswith("Error:")), "")
        if error:
            raise RuntimeError(error[:240])
        raise RuntimeError("Unexpected status format from Proton VPN CLI.")
    result = {"connected": match.group(1) == "Connected", "server": "",
              "serverName": "", "load": None, "protocol": ""}
    if result["connected"]:
        server = re.search(r"^Server: (.+)$", raw, re.M)
        load = re.search(r"^Load: (\d+)%$", raw, re.M)
        protocol = re.search(r"^Protocol: (.+)$", raw, re.M)
        server_text = clean_text(server.group(1)) if server else ""
        result.update(server=server_text,
                      serverName=clean_text(server_text.split(" in ", 1)[0], 64) if server_text else "",
                      load=int(load.group(1)) if load else None,
                      protocol=clean_text(protocol.group(1), 64) if protocol else "")
    return result


def status():
    result = connection_state()
    settings = run_cli("config", "list")
    for key, field in (("kill-switch", "killSwitch"), ("netshield", "netshield")):
        match = re.search(r"^" + re.escape(key) + r"\s+(off|standard|malware-only|malware-ads-trackers|Upgrade to enable)\s*$", settings, re.M)
        result[field] = match.group(1) if match else "unknown"
    return result


async def catalog():
    ensure_proton_config_dir()
    os.environ.update(proton_env())
    try:
        from proton.vpn.core.api import ProtonVPNAPI
        from proton.vpn.core.session_holder import ClientTypeMetadata
        from proton.vpn.session.servers.types import ServerFeatureEnum
    except ImportError as exc:
        raise RuntimeError("Proton VPN Python libraries are not installed.") from exc

    api = ProtonVPNAPI(ClientTypeMetadata(type="cli"))
    if not api.is_user_logged_in():
        raise RuntimeError("Sign in from a terminal: protonvpn signin <username>")
    server_list = await api.refresher.get_up_to_date_server_list()
    servers = []
    for server in server_list.logicals:
        if len(servers) >= MAX_SERVERS:
            break
        name = server.name or ""
        code = server.exit_country or ""
        if not SERVER_NAME.fullmatch(name) or not COUNTRY.fullmatch(code):
            continue
        features = server.features
        servers.append({
            "name": name,
            "country": code.upper(),
            "countryName": clean_text(server.exit_country_name or code.upper(), 80),
            "city": clean_text(server.city or "", 80),
            "entryCountry": clean_text(server.entry_country_name or "", 80),
            "secureCore": ServerFeatureEnum.SECURE_CORE in features,
            "p2p": ServerFeatureEnum.P2P in features,
            "tor": ServerFeatureEnum.TOR in features,
            "enabled": bool(server.enabled),
            "available": bool(server.enabled and int(api.user_tier) > 0
                              and int(server.tier) <= int(api.user_tier)),
            "load": server.load if isinstance(server.load, int) else None,
        })
    servers.sort(key=lambda item: (item["countryName"].casefold(), item["city"].casefold(), item["name"]))
    return {"servers": servers, "freePlan": int(api.user_tier) == 0}


def action(args):
    if not args:
        raise ValueError("Missing action.")
    operation = args[0]
    if operation == "fastest" and len(args) == 1:
        command = ("connect",)
    elif operation == "secure-core" and len(args) == 1:
        command = ("connect", "--securecore")
    elif operation == "disconnect" and len(args) == 1:
        command = ("disconnect",)
    elif operation == "country" and len(args) == 2 and COUNTRY.fullmatch(args[1]):
        command = ("connect", "--country", args[1].upper())
    elif operation == "server" and len(args) == 2 and SERVER_NAME.fullmatch(args[1]):
        command = ("connect", args[1])
    elif operation == "kill-switch" and len(args) == 2 and args[1] in ("off", "standard"):
        if connection_state()["connected"]:
            raise RuntimeError("Disconnect the VPN before changing Kill Switch.")
        command = ("config", "set", "kill-switch", args[1])
    elif operation == "netshield" and len(args) == 2 and args[1] in (
            "off", "malware-only", "malware-ads-trackers"):
        command = ("config", "set", "netshield", args[1])
    else:
        raise ValueError("Invalid action or parameter.")
    disconnect_error = None
    try:
        run_cli(*command, timeout=95 if command[0] == "connect" else 30)
    except RuntimeError as exc:
        if operation != "disconnect":
            raise
        disconnect_error = exc
    if operation == "disconnect":
        try:
            observed = connection_state()
        except RuntimeError as exc:
            raise RuntimeError("Could not verify VPN state after disconnect. Refresh status before retrying.") from exc
        if observed["connected"]:
            if disconnect_error:
                raise disconnect_error
            raise RuntimeError("The VPN still appears connected after the disconnect command.")
        return {"message": "", "state": observed}
    return {"message": ""}


def main():
    try:
        if len(sys.argv) < 2:
            raise ValueError("Missing command.")
        with bridge_lock():
            if sys.argv[1] == "status" and len(sys.argv) == 2:
                value = status()
            elif sys.argv[1] == "state" and len(sys.argv) == 2:
                value = connection_state()
            elif sys.argv[1] == "catalog" and len(sys.argv) == 2:
                try:
                    value = asyncio.run(asyncio.wait_for(catalog(), timeout=45))
                except TimeoutError as exc:
                    raise RuntimeError("Server list timed out after 45 seconds.") from exc
            elif sys.argv[1] == "action":
                value = action(sys.argv[2:])
            else:
                raise ValueError("Unknown command.")
        print(json.dumps({"ok": True, "result": value}, ensure_ascii=False))
    except (RuntimeError, ValueError, OSError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)[:240]}, ensure_ascii=False))
        return 1
    except Exception:
        print(json.dumps({"ok": False, "error": "Could not reach Proton VPN. Check your sign-in, network and system log."}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
