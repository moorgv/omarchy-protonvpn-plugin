<div align="center">
  <h1>Omarchy Proton VPN</h1>
  <p>A clean, lightweight Omarchy bar widget for the official Proton VPN CLI — with a searchable server browser, protection controls, split DNS setup, and zero GNOME Keyring popups.</p>

  <p>
    <img src="https://img.shields.io/badge/Omarchy-Bar%20Widget-7341FF?style=flat-square" alt="Omarchy Bar Widget" />
    <img src="https://img.shields.io/badge/Version-1.0.0-69E6CA?style=flat-square" alt="Version 1.0.0" />
    <img src="https://img.shields.io/badge/License-MIT-242237?style=flat-square" alt="MIT License" />
    <img src="https://img.shields.io/badge/Dependencies-Zero%20Extra-191B27?style=flat-square" alt="Zero Extra Dependencies" />
  </p>

  <br />

  <img src="preview.png" alt="Omarchy Proton VPN Preview" width="100%" />
</div>

<br />

## Features

- **Live bar indicator** — Transparent Proton VPN logo with a real-time status dot (connected, disconnected, or unknown).
- **Compact dashboard** — Quick connect, disconnect, Secure Core shortcut, active server, protocol, load bar, and protection summary at a glance.
- **Searchable server browser** — Filter by country, city, server ID, Secure Core, P2P, or Tor with one-click connect and expandable country lists.
- **Protection controls** — Manage Kill Switch (`Off` / `Standard`, guarded while connected) and NetShield (`Off` / `Malware` / `Malware, ads + trackers`).
- **No GNOME Keyring popups** — Uses Proton's local JSON keyring backend (`PROTON_LOADER_OVERRIDES=keyring=json`) via the bridge and optional setup helper.
- **Omarchy split DNS** — Preserves your selected Omarchy DNS on physical Wi-Fi/Ethernet profiles while letting Proton own DNS inside the VPN tunnel.
- **Marketplace & theme ready** — Follows Omarchy's configured font and animation settings, anchors cleanly in any bar section, pauses background refreshes while locked, and keeps all rendered text plain and sanitized.
- **Safe & minimal** — Zero extra packages, no shell interpolation or `sudo` inside the bridge, serialized CLI calls via file locking, and allowlisted `protonvpn` commands only.

## Requirements

- [Omarchy](https://omarchy.org) desktop
- Official Proton VPN CLI (`protonvpn`)
- Python 3

Install the Proton VPN CLI package if it is not already installed:

```bash
sudo pacman -S proton-vpn-cli
```

> **Note:** Proton's CLI cannot run at the same time as the Proton VPN GUI app. On the free plan, Quick Connect works out of the box; country, individual server, Secure Core, and NetShield selection require a paid plan.

## Installation

Install directly from GitHub with Omarchy's plugin manager:

```bash
omarchy plugin add https://github.com/moorgv/omarchy-protonvpn-plugin --enable
```

### Optional Setup Helper (Keyring & Split DNS)

The widget already forces Proton's JSON keyring backend inside `bridge.py`. If you also want to apply the override to your terminal/desktop session and configure Omarchy split DNS, run:

```bash
python3 ~/.config/omarchy/plugins/io.github.moorgv.protonvpn/install.py --setup-only
```

This configures `PROTON_LOADER_OVERRIDES=keyring=json` in `~/.config/environment.d/50-omarchy-protonvpn.conf`, secures `~/.config/Proton` (`0700`), updates your active `systemd --user` environment, and runs the split DNS helper if `/etc/NetworkManager/conf.d/20-omarchy-dns.conf` is detected.

<details>
<summary><strong>Manual local install</strong></summary>

```bash
git clone https://github.com/moorgv/omarchy-protonvpn-plugin.git
cd omarchy-protonvpn-plugin
python3 install.py
```

The installer validates the bundled SVG icon, runs the optional split DNS step if needed (before touching widget files), configures the JSON keyring backend, backs up `shell.json` (or keeps up to 3 recent plugin backups on updates), and restarts the Omarchy shell.

</details>

## Usage

### Sign In

If you are not signed in to the Proton VPN CLI yet:

```bash
protonvpn signin <username>
```

If you are signing in from the same terminal right after running `install.py` (before starting a new login session), pass the keyring override explicitly so your session is saved directly to Proton's JSON store:

```bash
PROTON_LOADER_OVERRIDES=keyring=json protonvpn signin <username>
```

### Controls & IPC

- **Left-click** — Toggle the Proton VPN panel.
- **Middle-click** — Force a full status refresh.
- **`Esc`** — Clear the search query, or close the panel when search is empty.
- **IPC toggle** — Bind or trigger from scripts/keybindings:

```bash
omarchy-shell io.github.moorgv.protonvpn toggle
```

### Background Refresh & Configuration

By default, the widget polls `protonvpn status` every **45 seconds** and automatically pauses polling while your session is locked. You can adjust or disable polling (`0` to disable) in your widget entry inside `~/.config/omarchy/shell.json`:

```json
{
  "id": "io.github.moorgv.protonvpn",
  "refreshIntervalSec": 45
}
```

Valid range: `0`–`3600` seconds (step `5`).

## No GNOME Keyring Popups

Omarchy does not rely on GNOME Keyring popups for desktop login flows. To stop `gnome-keyring` from prompting whenever Proton VPN runs:

- `bridge.py` always enforces `keyring=json` in its subprocess and API environment, so the bar widget never triggers a keyring dialog.
- Running `install.py` (or `install.py --setup-only`) also writes `PROTON_LOADER_OVERRIDES=keyring=json` to `~/.config/environment.d/50-omarchy-protonvpn.conf`, sets `~/.config/Proton` to `0700`, and exports the variable to your active `systemd --user` session.

## Omarchy Split DNS

Omarchy's Cloudflare, Google, and Custom DNS presets configure DNS both on your physical Wi-Fi/Ethernet profiles and via a system-wide NetworkManager override. While connected to Proton VPN, that global override takes precedence over Proton's DNS and can break resolution or NetShield.

When `install.py` detects `/etc/NetworkManager/conf.d/20-omarchy-dns.conf`:

1. Disconnect Proton VPN and select your desired DNS provider in Omarchy's Network panel.
2. Run `python3 ~/.config/omarchy/plugins/io.github.moorgv.protonvpn/install.py --setup-only` and authorize the DNS step when prompted.
3. Reconnect Proton VPN and verify resolution with `resolvectl query example.com`.

The helper verifies your active Wi-Fi/Ethernet profile keeps the chosen DNS servers, backs up both system files to `/var/lib/omarchy-protonvpn-dns/`, removes the global NetworkManager override, clears the global `systemd-resolved` `DNS=`/`FallbackDNS=` entries while preserving Omarchy's `DNSOverTLS` setting (`opportunistic` or `no`), and reloads DNS services. If strict encrypted DNS (`DNSOverTLS=yes`) or other custom `systemd-resolved` settings are present, the helper refuses to modify `/etc/systemd/resolved.conf`. Your chosen provider resumes automatically whenever the VPN disconnects.

If you change DNS providers in Omarchy later, rerun the setup helper. To revert split DNS, re-select your provider in Omarchy's Network panel or run `omarchy dns Cloudflare`.

## Updating & Removal

Update the plugin with:

```bash
omarchy plugin update io.github.moorgv.protonvpn
```

Disable or remove it:

```bash
omarchy plugin disable io.github.moorgv.protonvpn
omarchy plugin remove io.github.moorgv.protonvpn
```

If you used the optional setup helper and want to remove the session keyring override as well:

```bash
rm -f ~/.config/environment.d/50-omarchy-protonvpn.conf
```

To revert Omarchy split DNS, re-select your DNS provider in Omarchy's Network panel or run `omarchy dns Cloudflare`, and optionally delete the backup directory:

```bash
sudo rm -rf /var/lib/omarchy-protonvpn-dns
```

## Verification

Run the unit tests and validate the plugin manifest locally:

```bash
python3 -B -m unittest -v test_widget.py
omarchy plugin validate .
```

## License & Credits

- Licensed under the [MIT License](LICENSE).
- Bundled icon derived from [Proton's Linux SVG logo](https://github.com/ProtonVPN/proton-vpn-gtk-app/blob/stable/rpmbuild/SOURCES/proton-vpn-logo.svg), with the opaque white background removed and the view box cropped. No assets are fetched over the network at runtime.
- Maintained by [moorgv](https://github.com/moorgv).
