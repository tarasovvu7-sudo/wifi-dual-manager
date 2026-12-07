**English** | [Русский](README.ru.md)

# wifi-dual-manager (`wifi`)

A minimalist, zero-dependency Python TUI and CLI manager for exclusively switching the primary Wi-Fi adapter via NetworkManager on Linux — for example, between a built-in PCI/SDIO Wi-Fi card and an external USB adapter.

## Features

- **Interactive TUI (`wifi`)** built on `curses`: inspect adapter status, signal strength, frequency, IPv4/gateway/route metric, scan nearby networks, and connect to saved or new SSIDs.
- **Exclusive primary adapter switching**: puts the chosen adapter under NetworkManager control (`managed yes`) and sets all other Wi-Fi adapters to `unmanaged` to avoid routing or dual-DHCP conflicts.
- **Seamless connection handoff**: automatically unpins `connection.interface-name` on the active profile and brings up the same network on the newly selected adapter.
- **Boot & USB hotplug auto-switching (`systemd` + `udev`)**: persists the preferred primary role in `main.json` and automatically falls back to the built-in adapter when the USB dongle is physically unplugged.
- **Monitor/AP & audit-tool safety**: leaves adapters in `monitor` or `AP` mode untouched and blocks accidental switches while wireless tools are active (override with `--force`).
- **Scriptable output & shell completion**: supports `wifi status --json` and dynamic Fish shell completions.
- **Bilingual UI (EN / RU)**: auto-detects `LC_ALL`/`LC_MESSAGES`/`LANG` or accepts `--lang en|ru` and `"lang"` in config.

## Automatic Host & Tool Detection

No manual code edits are required for different hardware or Linux setups:

- **Wi-Fi adapters**: discovered dynamically from `/sys/class/net/*/{wireless,phy80211}` and classified by bus (`pci`/`sdio`/`platform`/`acpi` → `internal`, `usb` → `external`). Optional permanent MAC overrides can be set in config if needed.
- **NetworkManager & `iw`**: manages links and profiles via `nmcli` and reads radio/mode telemetry (`managed`/`monitor`/`AP`, frequency, signal, `phy`) via `iw`. Prints a clear error if `nmcli` is missing.
- **Desktop notifications**: automatically uses `caelestia shell toaster` when installed with an active `quickshell` socket, otherwise falls back to standard `notify-send` (`libnotify`), or stays silent if neither is present.
- **Wireless tools in `/proc`**: detects running `hostapd`, `create_ap`, `wihotspot`, `wifi-repeater-tui`, `kismet`, `wifite`, `airgeddon`, `airodump-ng`, `aireplay-ng`, `hcxdumptool`, `bettercap`, `wifiphisher`, `mdk4`, `reaver`, and `bully` (plus custom processes via config). Keeps internet working on the internal adapter while an external USB adapter is in `monitor` mode (e.g. inside `airgeddon`).
- **System locale**: selects Russian automatically on `ru_*` locales and English on all others (`--lang en|ru` or `WIFI_MGR_LANG` overrides).
- **Fish completions**: `install.sh` detects Fish automatically and installs [completions/wifi.fish](completions/wifi.fish), which dynamically completes live interface names from `/sys/class/net/*/wireless`.
- **USB `VID:PID` & optional `wifi0`/`wifi1` names**: `install-autohook.sh` inspects connected adapters to read permanent MACs and USB `idVendor`/`idProduct` for a targeted `udev` rule (or installs a generic USB WLAN rule if unplugged).

## Requirements

- `python3` (3.10+, standard library only)
- `NetworkManager` (`nmcli`)
- `iw` (for `monitor`/`AP` mode detection and link telemetry)
- Optional: `libnotify` (`notify-send`) or `caelestia` for desktop notifications; `systemd` + `udev` for boot/hotplug hooks; `fish` for shell completions.

## Installation

### 1. User install (TUI + CLI)

```bash
git clone https://github.com/tarasovvu7-sudo/wifi-dual-manager.git
cd wifi-dual-manager
./install.sh
```

`install.sh` checks `python3`/`nmcli`, symlinks `~/.local/bin/wifi`, and links Fish completions if Fish is present. To uninstall: `./install.sh --uninstall`.

### 2. Boot & USB hotplug hooks (optional, requires root)

```bash
sudo ./install-autohook.sh
```

What `install-autohook.sh` sets up:
- installs scripts to `/usr/local/lib/wifi-dual-manager` and links `/usr/local/bin/wifi`;
- installs `systemd` units `wifi-main-restore.service` and `wifi-main-hotplug@.service`;
- generates `/etc/udev/rules.d/99-wifi-main-hotplug.rules` (scoped to detected USB `VID:PID`, or generic USB WLAN);
- creates `/etc/wifi-dual-manager/config.json` (if missing) and the user's state directory.

Useful flags for `install-autohook.sh`:
- `--with-link-names` — generate `/etc/systemd/network/10-wifi-internal.link` and `10-wifi-external.link` to pin interface names to `wifi0`/`wifi1` by detected permanent MACs;
- `--usb-vid <vid> --usb-pid <pid>` — explicitly specify USB IDs for the `udev` rule;
- `--uninstall` — remove installed `systemd` units, `udev` rule, `/usr/local/lib/wifi-dual-manager`, and generated `.link` files.

## Usage

### CLI commands

```bash
wifi                          # Launch interactive TUI
wifi --lang en                # Launch TUI in English (or --lang ru)
wifi status                   # Show adapter states and saved preference
wifi status --json            # Same output as JSON
wifi main external            # Set USB adapter as primary (internal -> unmanaged)
wifi main internal            # Set built-in adapter as primary
wifi wlp3s0 main              # Alias: set a specific interface as primary
wifi toggle                   # Toggle primary adapter back and forth
wifi on <adapter>             # Enable NetworkManager control on adapter
wifi off <adapter>            # Set adapter to unmanaged
wifi main wifi1 --force       # Force switch, overriding conflict locks
```

Supported target aliases:
- built-in: `internal`, `int`, `builtin`, `wifi0`, `wlan0`
- external USB: `external`, `ext`, `usb`, `wifi1`, `wlan1`
- or any exact system interface name (`wlp3s0`, `wlx...`, etc.).

### TUI keybindings

| Key | Action |
|---|---|
| `↑`/`↓` or `j`/`k` | Select adapter |
| `p` | Set selected adapter as primary (persisted) |
| `f` | Force set as primary (`--force`) |
| `o` | Toggle `managed` / `unmanaged` in NetworkManager |
| `c` | Scan and connect to a Wi-Fi network |
| `d` | Disconnect the selected adapter |
| `r` | Refresh adapter list & telemetry |
| `q` | Quit |

## Configuration (optional)

All settings are optional. Place a JSON config at `/etc/wifi-dual-manager/config.json` or `~/.config/wifi-dual-manager/config.json` (see [config.example.json](config.example.json)):

```json
{
  "internal_mac": "",
  "external_mac": "",
  "state_dir": "",
  "user": "",
  "lang": "auto",
  "notify_backend": "auto",
  "extra_global_conflicts": [],
  "extra_monitor_conflicts": []
}
```

- `internal_mac` / `external_mac` — optional permanent MAC overrides if bus-based detection (`pci`/`usb`) is not sufficient.
- `lang` — `"auto"` (default, uses system locale), `"en"`, or `"ru"`.
- `notify_backend` — `"auto"` (default), `"caelestia"`, `"notify-send"`, or `"none"`.
- `extra_global_conflicts` / `extra_monitor_conflicts` — additional process names that should pause auto-switching while running.

Environment variables `WIFI_MGR_CONFIG`, `WIFI_MGR_STATE_DIR`, and `WIFI_MGR_LANG` override config path, state directory, and UI language.

## Tests

Unit tests are fully mocked and never touch host network state:

```bash
pytest -v tests/
```

## License

[MIT](LICENSE)
