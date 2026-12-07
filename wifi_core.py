#!/usr/bin/env python3
"""Core logic for managing and switching the primary Wi-Fi adapter."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import tempfile
import time
from typing import Iterator


VALID_ROLES = ("internal", "external")
SYSTEM_CONFIG_PATH = Path("/etc/wifi-dual-manager/config.json")
GLOBAL_CONFLICTING_PROCESSES = (
    "hostapd",
    "create_ap",
    "wihotspot",
    "wifi-repeater-tui",
)
MONITOR_TOOL_PROCESSES = (
    "kismet",
    "wifite",
    "airgeddon",
    "airgeddon.sh",
    "airodump-ng",
    "aireplay-ng",
    "hcxdumptool",
    "bettercap",
    "wifiphisher",
    "mdk4",
    "reaver",
    "bully",
)
CONFLICTING_PROCESSES = GLOBAL_CONFLICTING_PROCESSES + MONITOR_TOOL_PROCESSES

POLL_INTERVAL_SEC = 0.3
TARGET_READY_TIMEOUT_SEC = 8.0
RESCAN_SETTLE_SEC = 1.5
REMOVE_SETTLE_SEC = 0.5
ADD_WAIT_TIMEOUT_SEC = 6.0


@dataclass
class AdapterInfo:
    """Represents a physical Wi-Fi adapter and its NetworkManager/kernel state."""

    name: str
    role: str  # "internal" | "external" | "other"
    bus: str = ""
    perm_mac: str = ""
    active_mac: str = ""
    driver: str = ""
    product: str = ""
    nm_state: str = ""
    managed: bool = False
    connection: str = ""
    con_uuid: str = ""
    ssid: str = ""
    signal_dbm: str = ""
    bitrate: str = ""
    freq: str = ""
    ip4: str = ""
    gateway: str = ""
    metric: str = ""
    connectivity: str = ""
    iw_type: str = ""
    phy: str = ""


@dataclass
class WifiNetwork:
    """Represents a scanned Wi-Fi access point."""

    in_use: bool
    ssid: str
    signal: int
    security: str
    freq: str
    bars: str


@dataclass
class SwitchResult:
    """Outcome of a main-adapter switch or management command."""

    ok: bool
    message: str
    warning: str = ""
    active_iface: str = ""
    active_role: str = ""
    reconnected_to: str = ""


def _read_json_dict(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config(config_path: Path | None = None) -> dict[str, object]:
    """Load optional configuration from explicit/env path or system+user JSON files."""
    if config_path is not None:
        return _read_json_dict(config_path)

    env_cfg = os.environ.get("WIFI_MGR_CONFIG", "").strip()
    if env_cfg:
        return _read_json_dict(Path(env_cfg))

    merged: dict[str, object] = {}
    if SYSTEM_CONFIG_PATH.is_file():
        merged.update(_read_json_dict(SYSTEM_CONFIG_PATH))

    if os.geteuid() != 0:
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        cfg_base = Path(xdg_cfg) if xdg_cfg else (Path.home() / ".config")
        user_cfg = cfg_base / "wifi-dual-manager" / "config.json"
        if user_cfg.is_file():
            merged.update(_read_json_dict(user_cfg))

    return merged


def get_lang(config: dict[str, object] | None = None) -> str:
    """Return UI language code ('ru' or 'en') from env, config, or system locale."""
    env_lang = os.environ.get("WIFI_MGR_LANG", "").strip().lower()
    if env_lang in ("ru", "en"):
        return env_lang

    cfg = config if config is not None else load_config()
    cfg_lang = str(cfg.get("lang", "")).strip().lower()
    if cfg_lang in ("ru", "en"):
        return cfg_lang

    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = os.environ.get(var, "").strip()
        if val:
            return "ru" if val.lower().startswith("ru") else "en"
    return "en"


def tr(ru: str, en: str) -> str:
    """Return Russian or English string based on active UI language."""
    return ru if get_lang() == "ru" else en


def _get_conflict_lists(
    config: dict[str, object] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (global_conflicts, monitor_conflicts) merged with optional config extras."""
    cfg = config if config is not None else load_config()
    extra_global_raw = cfg.get("extra_global_conflicts")
    extra_monitor_raw = cfg.get("extra_monitor_conflicts")

    extra_global = (
        [str(x).strip() for x in extra_global_raw if isinstance(x, str) and x.strip()]
        if isinstance(extra_global_raw, list)
        else []
    )
    extra_monitor = (
        [str(x).strip() for x in extra_monitor_raw if isinstance(x, str) and x.strip()]
        if isinstance(extra_monitor_raw, list)
        else []
    )

    global_procs = tuple(dict.fromkeys([*GLOBAL_CONFLICTING_PROCESSES, *extra_global]))
    monitor_procs = tuple(dict.fromkeys([*MONITOR_TOOL_PROCESSES, *extra_monitor]))
    return global_procs, monitor_procs


def get_state_dir(config: dict[str, object] | None = None) -> Path:
    """Return directory used for persisting preferred main adapter and lock."""
    override = os.environ.get("WIFI_MGR_STATE_DIR", "").strip()
    if override:
        return Path(override)

    cfg = config if config is not None else load_config()
    cfg_state = cfg.get("state_dir")
    if isinstance(cfg_state, str) and cfg_state.strip():
        return Path(cfg_state.strip())

    if os.geteuid() != 0:
        xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
        base = Path(xdg_state) if xdg_state else (Path.home() / ".local" / "state")
        return base / "wifi-dual-manager"

    sudo_user = os.environ.get("SUDO_USER", "").strip()
    target_user = sudo_user if (sudo_user and sudo_user != "root") else ""
    if not target_user:
        cfg_user = cfg.get("user")
        if isinstance(cfg_user, str) and cfg_user.strip() and cfg_user.strip() != "root":
            target_user = cfg_user.strip()

    if target_user:
        try:
            pw = pwd.getpwnam(target_user)
            return Path(pw.pw_dir) / ".local" / "state" / "wifi-dual-manager"
        except KeyError:
            pass

    return Path("/var/lib/wifi-dual-manager")


def run_cmd(args: list[str], timeout: int = 10) -> tuple[int, str, str]:
    """Run a subprocess command safely without shell=True in a C.UTF-8 locale."""
    env = os.environ.copy()
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 1, "", str(exc)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_phy_name(dev_path: Path) -> str:
    phy_path = dev_path / "phy80211"
    name_file = phy_path / "name"
    if name_file.is_file():
        text = _read_text(name_file)
        if text:
            return text
    if phy_path.exists():
        return os.path.basename(os.path.realpath(phy_path))
    return ""


def _read_nm_device_states() -> dict[str, tuple[str, str, str]]:
    """Return map of iface -> (state, con_uuid, connection) from nmcli."""
    rc, out, _ = run_cmd(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CON-UUID,CONNECTION", "device", "status"]
    )
    if rc != 0:
        return {}

    states: dict[str, tuple[str, str, str]] = {}
    for line in out.splitlines():
        if not line:
            continue
        parts = re.split(r"(?<!\\):", line, maxsplit=4)
        if len(parts) < 5:
            continue
        device = parts[0].replace("\\:", ":").strip()
        dev_type = parts[1].strip()
        state = parts[2].strip()
        con_uuid = parts[3].strip()
        connection = parts[4].replace("\\:", ":").strip()
        if con_uuid == "--":
            con_uuid = ""
        if connection == "--":
            connection = ""
        if dev_type == "wifi" and device:
            states[device] = (state, con_uuid, connection)
    return states


def _read_iw_info(iface: str) -> tuple[str, str]:
    """Return (iw_type, phy_name) from `iw dev <iface> info`."""
    rc, out, _ = run_cmd(["iw", "dev", iface, "info"], timeout=5)
    if rc != 0:
        return "", ""
    iw_type = ""
    phy = ""
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("type "):
            iw_type = s.split(None, 1)[1].strip()
        elif s.startswith("wiphy "):
            val = s.split(None, 1)[1].strip()
            phy = f"phy{val}" if val.isdigit() else val
    return iw_type, phy


def _parse_nmcli_kv(output: str) -> dict[str, str]:
    """Parse `nmcli device show` key-value lines."""
    data: dict[str, str] = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        data[key.strip()] = val.strip()
    return data


def _populate_details(info: AdapterInfo) -> None:
    """Populate extended IPv4 and wireless link telemetry on AdapterInfo."""
    rc, out, _ = run_cmd(["nmcli", "-f", "GENERAL,IP4", "device", "show", info.name])
    if rc == 0:
        kv = _parse_nmcli_kv(out)
        info.product = kv.get("GENERAL.PRODUCT", "")
        if not info.driver:
            info.driver = kv.get("GENERAL.DRIVER", "")
        if not info.nm_state:
            info.nm_state = kv.get("GENERAL.STATE", "")
        if not info.connection:
            conn = kv.get("GENERAL.CONNECTION", "")
            info.connection = "" if conn == "--" else conn
        if not info.active_mac:
            info.active_mac = kv.get("GENERAL.HWADDR", "").lower()
        info.connectivity = kv.get("GENERAL.IP4-CONNECTIVITY", "")
        info.ip4 = kv.get("IP4.ADDRESS[1]", "")
        info.gateway = kv.get("IP4.GATEWAY", "")
        if info.gateway == "--":
            info.gateway = ""

        for k, v in kv.items():
            if k.startswith("IP4.ROUTE[") and "dst = 0.0.0.0/0" in v:
                m = re.search(r"mt\s*=\s*(\d+)", v)
                if m:
                    info.metric = m.group(1)
                    break

    rc, iw_out, _ = run_cmd(["iw", "dev", info.name, "link"], timeout=5)
    if rc == 0 and "Not connected." not in iw_out:
        for line in iw_out.splitlines():
            s = line.strip()
            if s.startswith("SSID:"):
                info.ssid = s.split(":", 1)[1].strip()
            elif s.startswith("freq:"):
                info.freq = s.split(":", 1)[1].strip() + " MHz"
            elif s.startswith("signal:"):
                info.signal_dbm = s.split(":", 1)[1].strip()
            elif s.startswith("tx bitrate:"):
                info.bitrate = s.split(":", 1)[1].strip()


def _classify_role(
    perm_mac: str,
    bus: str,
    config: dict[str, object] | None = None,
) -> str:
    mac = perm_mac.lower().strip()
    cfg = config if config is not None else {}

    internal_mac = cfg.get("internal_mac")
    if isinstance(internal_mac, str) and internal_mac.strip() and mac == internal_mac.strip().lower():
        return "internal"

    external_mac = cfg.get("external_mac")
    if isinstance(external_mac, str) and external_mac.strip() and mac == external_mac.strip().lower():
        return "external"

    if bus in ("pci", "sdio", "platform", "acpi"):
        return "internal"
    if bus == "usb":
        return "external"
    return "other"


def _is_monitor_sysfs(dev_path: Path) -> bool:
    return _read_text(dev_path / "type") == "803"


def _is_monitor_adapter(adapter: AdapterInfo, sys_net: Path) -> bool:
    return _is_monitor_sysfs(sys_net / adapter.name) or (
        bool(adapter.iw_type) and adapter.iw_type.lower() == "monitor"
    )


def _is_secondary_monitor_dev(
    dev: Path,
    iface_type: str,
    phy: str,
    candidates: list[tuple[Path, str, str]],
    non_monitor_phys: set[str],
) -> bool:
    """Skip virtual secondary monitor VIFs (e.g. wlan1mon) while keeping in-place monitor adapters."""
    if iface_type != "803":
        return False
    if phy and phy in non_monitor_phys:
        return True
    if not phy and dev.name.endswith("mon"):
        return any(t != "803" and dev.name.startswith(d.name) for d, t, _ in candidates)
    return False


def discover_adapters(
    sys_net: Path = Path("/sys/class/net"),
    detailed: bool = True,
) -> list[AdapterInfo]:
    """Discover physical Wi-Fi adapters from sysfs, NetworkManager, and iw."""
    config = load_config()
    nm_states = _read_nm_device_states()
    adapters: list[AdapterInfo] = []

    try:
        entries = sorted(sys_net.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []

    candidates: list[tuple[Path, str, str]] = []
    for dev in entries:
        if not (dev / "wireless").is_dir() and not (dev / "phy80211").exists():
            continue
        iface_type = _read_text(dev / "type")
        phy = _read_phy_name(dev)
        candidates.append((dev, iface_type, phy))

    non_monitor_phys = {phy for _, iface_type, phy in candidates if iface_type != "803" and phy}

    for dev, iface_type, phy in candidates:
        if _is_secondary_monitor_dev(dev, iface_type, phy, candidates, non_monitor_phys):
            continue

        active_mac = _read_text(dev / "address").lower()
        perm_mac = _read_text(dev / "phy80211" / "macaddress").lower() or active_mac
        subsystem_path = dev / "device" / "subsystem"
        bus = os.path.basename(os.path.realpath(subsystem_path)) if subsystem_path.exists() else ""
        driver_path = dev / "device" / "driver"
        driver = os.path.basename(os.path.realpath(driver_path)) if driver_path.exists() else ""
        role = _classify_role(perm_mac, bus, config=config)

        nm_state, con_uuid, connection = nm_states.get(dev.name, ("", "", ""))
        managed = bool(nm_state) and nm_state != "unmanaged"
        iw_type, iw_phy = _read_iw_info(dev.name)
        if not iw_type and iface_type == "803":
            iw_type = "monitor"
        if not phy and iw_phy:
            phy = iw_phy

        info = AdapterInfo(
            name=dev.name,
            role=role,
            bus=bus,
            perm_mac=perm_mac,
            active_mac=active_mac,
            driver=driver,
            nm_state=nm_state,
            managed=managed,
            connection=connection,
            con_uuid=con_uuid,
            iw_type=iw_type,
            phy=phy,
        )
        if detailed:
            _populate_details(info)
        adapters.append(info)

    role_order = {"internal": 0, "external": 1, "other": 2}
    adapters.sort(key=lambda a: (role_order.get(a.role, 2), a.name))
    return adapters


def resolve_target(
    spec: str,
    adapters: list[AdapterInfo],
) -> tuple[str, AdapterInfo | None]:
    """Resolve an interface name or role alias to (role, AdapterInfo | None)."""
    norm = spec.strip().lower()
    if not norm:
        return "", None

    for adapter in adapters:
        if adapter.name.lower() == norm:
            return adapter.role, adapter

    internal_aliases = {"internal", "int", "builtin", "wifi0", "wlan0"}
    external_aliases = {"external", "ext", "usb", "wifi1", "wlan1"}

    role = ""
    if norm in internal_aliases:
        role = "internal"
    elif norm in external_aliases:
        role = "external"

    if role:
        for adapter in adapters:
            if adapter.role == role:
                return role, adapter
        return role, None

    return "", None


def _scan_conflicting_processes(
    proc_root: Path = Path("/proc"),
    process_names: tuple[str, ...] = CONFLICTING_PROCESSES,
) -> list[str]:
    """Return human-readable descriptions of running conflicting Wi-Fi tools."""
    reasons: list[str] = []
    my_pid = os.getpid()
    seen: set[str] = set()

    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return reasons

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue

        comm = _read_text(entry / "comm")
        matched = comm if comm in process_names else ""

        if not matched:
            try:
                raw_cmd = (entry / "cmdline").read_bytes()
            except OSError:
                raw_cmd = b""
            if raw_cmd:
                argv = [
                    part.decode("utf-8", errors="ignore")
                    for part in raw_cmd.split(b"\x00")
                    if part
                ]
                if argv:
                    arg0 = os.path.basename(argv[0])
                    if arg0 in process_names:
                        matched = arg0
                    elif len(argv) > 1 and arg0 in ("python", "python3", "bash", "sh", "sudo"):
                        arg1 = os.path.basename(argv[1])
                        if arg1 in process_names:
                            matched = arg1

        if matched and matched not in seen:
            seen.add(matched)
            reasons.append(tr(f"запущен процесс {matched} (PID {pid})", f"process {matched} is running (PID {pid})"))

    return reasons


def _scan_phy_monitor_vifs(
    target: AdapterInfo,
    all_adapters: list[AdapterInfo],
    sys_net: Path,
) -> list[str]:
    """Return reasons for monitor-mode devs on target's phy (or unknown phy)."""
    reasons: list[str] = []
    other_phy_names = {
        a.name
        for a in all_adapters
        if a.name != target.name and a.phy and target.phy and a.phy != target.phy
    }
    try:
        for dev in sorted(sys_net.iterdir(), key=lambda p: p.name):
            if dev.name == target.name or not _is_monitor_sysfs(dev):
                continue
            mon_phy = _read_phy_name(dev)
            if target.phy and mon_phy:
                if mon_phy == target.phy:
                    reasons.append(
                        tr(
                            f"на {target.phy} активен monitor-интерфейс {dev.name}",
                            f"monitor interface {dev.name} is active on {target.phy}",
                        )
                    )
            elif dev.name not in other_phy_names:
                reasons.append(
                    tr(
                        f"активен monitor-интерфейс {dev.name}",
                        f"monitor interface {dev.name} is active",
                    )
                )
    except OSError:
        pass
    return reasons


def _has_other_phy_monitor(
    target: AdapterInfo,
    all_adapters: list[AdapterInfo],
    sys_net: Path,
) -> bool:
    """Return True if a monitor interface is active on a different radio than target."""
    for adapter in all_adapters:
        if adapter.name == target.name:
            continue
        if _is_monitor_adapter(adapter, sys_net):
            if not target.phy or not adapter.phy or adapter.phy != target.phy:
                return True
    try:
        for dev in sys_net.iterdir():
            if dev.name == target.name or not _is_monitor_sysfs(dev):
                continue
            mon_phy = _read_phy_name(dev)
            if target.phy and mon_phy and mon_phy != target.phy:
                return True
    except OSError:
        pass
    return False


def _check_internal_fallback_conflicts(
    intl: AdapterInfo,
    all_adapters: list[AdapterInfo],
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
) -> list[str]:
    """Check only conflicts that affect safely restoring internal adapter connectivity."""
    global_procs, _ = _get_conflict_lists()
    reasons = _scan_conflicting_processes(proc_root, process_names=global_procs)

    if _is_monitor_sysfs(sys_net / intl.name):
        reasons.append(
            tr(
                f"интерфейс {intl.name} находится в режиме monitor (type 803)",
                f"interface {intl.name} is in monitor mode (type 803)",
            )
        )
    elif intl.iw_type and intl.iw_type.lower() in ("monitor", "ap"):
        reasons.append(
            tr(
                f"интерфейс {intl.name} находится в режиме {intl.iw_type}",
                f"interface {intl.name} is in {intl.iw_type} mode",
            )
        )

    reasons.extend(_scan_phy_monitor_vifs(intl, all_adapters, sys_net))
    return reasons


def check_global_conflicts(
    all_adapters: list[AdapterInfo],
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
) -> list[str]:
    """Detect active monitor/AP modes or conflicting wireless tools on the host."""
    global_procs, monitor_procs = _get_conflict_lists()
    reasons = _scan_conflicting_processes(proc_root, process_names=global_procs + monitor_procs)

    for adapter in all_adapters:
        if adapter.iw_type and adapter.iw_type.lower() in ("monitor", "ap"):
            reasons.append(
                tr(
                    f"интерфейс {adapter.name} находится в режиме {adapter.iw_type}",
                    f"interface {adapter.name} is in {adapter.iw_type} mode",
                )
            )

    try:
        for dev in sorted(sys_net.iterdir(), key=lambda p: p.name):
            if _is_monitor_sysfs(dev):
                reasons.append(
                    tr(
                        f"активен monitor-интерфейс {dev.name}",
                        f"monitor interface {dev.name} is active",
                    )
                )
    except OSError:
        pass

    return reasons


def check_conflicts(
    target: AdapterInfo,
    all_adapters: list[AdapterInfo],
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
) -> list[str]:
    """Detect conflicts that should block switching onto target unless --force."""
    global_procs, monitor_procs = _get_conflict_lists()
    reasons = _scan_conflicting_processes(proc_root, process_names=global_procs)

    if _is_monitor_sysfs(sys_net / target.name):
        reasons.append(
            tr(
                f"интерфейс {target.name} находится в режиме monitor (type 803)",
                f"interface {target.name} is in monitor mode (type 803)",
            )
        )
    elif target.iw_type and target.iw_type.lower() in ("monitor", "ap"):
        reasons.append(
            tr(
                f"интерфейс {target.name} находится в режиме {target.iw_type}",
                f"interface {target.name} is in {target.iw_type} mode",
            )
        )

    for adapter in all_adapters:
        if adapter.name == target.name:
            continue
        if adapter.iw_type and adapter.iw_type.lower() == "ap":
            reasons.append(
                tr(
                    f"интерфейс {adapter.name} раздаёт точку доступа (AP)",
                    f"interface {adapter.name} is running an Access Point (AP)",
                )
            )
        elif target.phy and adapter.phy == target.phy and _is_monitor_adapter(adapter, sys_net):
            reasons.append(
                tr(
                    f"на том же радио ({target.phy}) активен monitor-интерфейс {adapter.name}",
                    f"monitor interface {adapter.name} is active on the same radio ({target.phy})",
                )
            )

    reasons.extend(_scan_phy_monitor_vifs(target, all_adapters, sys_net))

    # Block on monitor-only tools (kismet/wifite/airgeddon/airodump-ng/...) unless another radio
    # already owns the active monitor interface.
    if not _has_other_phy_monitor(target, all_adapters, sys_net):
        reasons.extend(_scan_conflicting_processes(proc_root, process_names=monitor_procs))

    return reasons


def load_preferred_role(state_dir: Path | None = None) -> str:
    """Load saved preferred adapter role from main.json, defaulting to 'internal'."""
    sdir = state_dir or get_state_dir()
    main_file = sdir / "main.json"
    try:
        data = json.loads(main_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return "internal"

    if not isinstance(data, dict):
        return "internal"
    preferred = data.get("preferred")
    if preferred in VALID_ROLES:
        return str(preferred)
    return "internal"


def save_preferred_role(role: str, state_dir: Path | None = None) -> None:
    """Atomically save preferred adapter role to main.json."""
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role: {role!r}")

    sdir = state_dir or get_state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    main_file = sdir / "main.json"
    payload = json.dumps(
        {
            "preferred": role,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        indent=2,
    ) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".main-", suffix=".tmp", dir=str(sdir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, main_file)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    if os.geteuid() == 0:
        owner_ids: tuple[int, int] | None = None
        try:
            st = sdir.stat()
            if st.st_uid != 0:
                owner_ids = (st.st_uid, st.st_gid)
        except OSError:
            pass

        if owner_ids is None:
            cfg = load_config()
            sudo_user = os.environ.get("SUDO_USER", "").strip()
            candidate = sudo_user if (sudo_user and sudo_user != "root") else ""
            if not candidate:
                cfg_user = cfg.get("user")
                if isinstance(cfg_user, str) and cfg_user.strip() and cfg_user.strip() != "root":
                    candidate = cfg_user.strip()
            if candidate:
                try:
                    pw = pwd.getpwnam(candidate)
                    if str(sdir).startswith(pw.pw_dir):
                        owner_ids = (pw.pw_uid, pw.pw_gid)
                except KeyError:
                    pass

        if owner_ids is not None:
            for path in (sdir, main_file):
                try:
                    os.chown(path, owner_ids[0], owner_ids[1])
                except OSError:
                    pass


@contextmanager
def acquire_lock(state_dir: Path | None = None) -> Iterator[None]:
    """Acquire an exclusive flock coordinating CLI and systemd/udev hooks."""
    sdir = state_dir or get_state_dir()
    lock_path = sdir / "lock"
    fd: int | None = None

    if os.geteuid() == 0:
        if lock_path.exists():
            try:
                fd = os.open(str(lock_path), os.O_RDONLY)
            except OSError:
                fd = None
        if fd is None:
            fd = os.open("/run/wifi-dual-manager.lock", os.O_CREAT | os.O_RDWR, 0o644)
    else:
        sdir.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)

    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _resolve_desktop_session(config: dict[str, object]) -> tuple[str, int, Path] | None:
    """Resolve (username, uid, XDG_RUNTIME_DIR) for desktop notifications."""
    if os.geteuid() != 0:
        uid = os.geteuid()
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = os.environ.get("USER", "")
        runtime_str = os.environ.get("XDG_RUNTIME_DIR", "").strip() or f"/run/user/{uid}"
        return user, uid, Path(runtime_str)

    candidates: list[str] = []
    cfg_user = config.get("user")
    if isinstance(cfg_user, str) and cfg_user.strip() and cfg_user.strip() != "root":
        candidates.append(cfg_user.strip())
    sudo_user = os.environ.get("SUDO_USER", "").strip()
    if sudo_user and sudo_user != "root" and sudo_user not in candidates:
        candidates.append(sudo_user)

    for username in candidates:
        try:
            pw = pwd.getpwnam(username)
        except KeyError:
            continue
        rdir = Path(f"/run/user/{pw.pw_uid}")
        if rdir.is_dir():
            return pw.pw_name, pw.pw_uid, rdir

    run_user = Path("/run/user")
    if run_user.is_dir():
        numeric_dirs: list[tuple[int, Path]] = []
        try:
            for entry in run_user.iterdir():
                if entry.name.isdigit() and entry.is_dir():
                    uid = int(entry.name)
                    if uid >= 1000:
                        numeric_dirs.append((uid, entry))
        except OSError:
            numeric_dirs = []

        for uid, rdir in sorted(numeric_dirs, key=lambda item: item[0]):
            if (rdir / "quickshell").exists() or (rdir / "bus").exists():
                try:
                    pw = pwd.getpwuid(uid)
                    return pw.pw_name, uid, rdir
                except KeyError:
                    continue

    return None


def send_toast(
    level: str,
    title: str,
    message: str,
    icon: str = "wifi",
    config: dict[str, object] | None = None,
) -> None:
    """Send a desktop notification via Caelestia or notify-send without raising on failure."""
    if level not in ("info", "warn", "error", "success"):
        level = "info"

    cfg = config if config is not None else load_config()
    backend = str(cfg.get("notify_backend", "auto")).strip().lower() or "auto"
    if backend == "none":
        return

    session = _resolve_desktop_session(cfg)
    if session is None:
        return
    user, _, runtime_dir = session
    is_root = os.geteuid() == 0

    if backend in ("auto", "caelestia"):
        if shutil.which("caelestia") and (runtime_dir / "quickshell").exists():
            if is_root:
                cmd = [
                    "runuser",
                    "-u",
                    user,
                    "--",
                    "env",
                    f"XDG_RUNTIME_DIR={runtime_dir}",
                    "caelestia",
                    "shell",
                    "toaster",
                    level,
                    title,
                    message,
                    icon,
                ]
            else:
                cmd = ["caelestia", "shell", "toaster", level, title, message, icon]
            run_cmd(cmd, timeout=3)
            return

    if backend in ("auto", "notify-send"):
        if shutil.which("notify-send") and (not is_root or (runtime_dir / "bus").exists()):
            urgency_map = {
                "error": "critical",
                "warn": "normal",
                "info": "low",
                "success": "low",
            }
            urgency = urgency_map.get(level, "normal")
            icon_name = "network-wireless" if icon == "wifi" else icon
            base_cmd = [
                "notify-send",
                "-a",
                "Wi-Fi Manager",
                "-u",
                urgency,
                "-i",
                icon_name,
                title,
                message,
            ]
            if is_root:
                cmd = [
                    "runuser",
                    "-u",
                    user,
                    "--",
                    "env",
                    f"XDG_RUNTIME_DIR={runtime_dir}",
                    f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime_dir}/bus",
                    *base_cmd,
                ]
            else:
                cmd = base_cmd
            run_cmd(cmd, timeout=3)


def _wait_for_target_ready(iface: str) -> tuple[str, str, str]:
    """Poll NetworkManager until iface exits unmanaged/unavailable state."""
    deadline = time.monotonic() + TARGET_READY_TIMEOUT_SEC
    last: tuple[str, str, str] = ("", "", "")
    while True:
        states = _read_nm_device_states()
        last = states.get(iface, ("", "", ""))
        nm_state = last[0]
        if nm_state and nm_state != "unmanaged" and nm_state != "unavailable":
            return last
        if time.monotonic() >= deadline:
            return last
        time.sleep(POLL_INTERVAL_SEC)


def _ensure_profile_unpinned(con_uuid: str, target_iface: str) -> None:
    rc, out, _ = run_cmd(
        ["nmcli", "-g", "connection.interface-name", "connection", "show", "uuid", con_uuid]
    )
    if rc == 0:
        pinned = out.strip()
        if pinned and pinned != "--" and pinned != target_iface:
            run_cmd(
                ["nmcli", "connection", "modify", "uuid", con_uuid, "connection.interface-name", ""]
            )


def _handoff_connection(
    target_name: str,
    handoff_uuid: str,
    handoff_name: str,
    current_state: tuple[str, str, str],
) -> tuple[str, str]:
    """Reconnect target_name to handoff_uuid; return (reconnected_to, warning)."""
    nm_state, cur_uuid, cur_conn = current_state
    if cur_uuid == handoff_uuid and nm_state == "connected":
        return cur_conn or handoff_name, ""

    _ensure_profile_unpinned(handoff_uuid, target_name)

    rc, _, _ = run_cmd(
        ["nmcli", "connection", "up", "uuid", handoff_uuid, "ifname", target_name],
        timeout=20,
    )
    if rc == 0:
        return handoff_name, ""

    run_cmd(["nmcli", "device", "wifi", "rescan", "ifname", target_name], timeout=10)
    time.sleep(RESCAN_SETTLE_SEC)

    rc2, _, _ = run_cmd(
        ["nmcli", "connection", "up", "uuid", handoff_uuid, "ifname", target_name],
        timeout=20,
    )
    if rc2 == 0:
        return handoff_name, ""

    warning = tr(
        f"Не удалось автоматически подключить {target_name} к «{handoff_name}» — "
        "выберите сеть вручную в NetworkManager или в TUI (wifi)",
        f"Could not automatically connect {target_name} to \"{handoff_name}\" — "
        "select a network manually in NetworkManager or TUI (wifi)",
    )
    return "", warning


def _switch_main_unlocked(
    target_spec: str,
    force: bool = False,
    persist: bool = True,
    notify: bool = False,
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
    state_dir: Path | None = None,
) -> SwitchResult:
    adapters = discover_adapters(sys_net=sys_net, detailed=False)
    role, target = resolve_target(target_spec, adapters)

    if target is None:
        return SwitchResult(
            ok=False,
            message=tr(
                f"Адаптер «{target_spec}» не найден (проверьте подключение USB-адаптера)",
                f"Adapter \"{target_spec}\" not found (check if the USB adapter is plugged in)",
            ),
        )

    if not force:
        conflicts = check_conflicts(target, adapters, sys_net=sys_net, proc_root=proc_root)
        if conflicts:
            return SwitchResult(
                ok=False,
                message=tr(
                    f"Переключение на {target.name} заблокировано: "
                    f"{'; '.join(conflicts)}. Используйте --force для принудительного переключения.",
                    f"Switch to {target.name} blocked: "
                    f"{'; '.join(conflicts)}. Use --force to override.",
                ),
            )

    others = [a for a in adapters if a.name != target.name]
    if target.managed and all(not o.managed for o in others):
        if persist and role in VALID_ROLES:
            save_preferred_role(role, state_dir=state_dir)
        return SwitchResult(
            ok=True,
            message=tr(
                f"{target.name} ({role}) уже является основным адаптером",
                f"{target.name} ({role}) is already the primary adapter",
            ),
            active_iface=target.name,
            active_role=role,
        )

    handoff_uuid = ""
    handoff_name = ""
    for other in others:
        if other.con_uuid and (
            other.nm_state == "connected" or other.nm_state.startswith("connecting")
        ):
            handoff_uuid = other.con_uuid
            handoff_name = other.connection or other.con_uuid
            break

    for other in others:
        if not other.managed or _is_monitor_adapter(other, sys_net):
            continue
        if other.nm_state not in ("disconnected", "unavailable", "unmanaged", ""):
            run_cmd(["nmcli", "device", "disconnect", other.name], timeout=10)
        rc_off, _, err_off = run_cmd(
            ["nmcli", "device", "set", other.name, "managed", "no"], timeout=10
        )
        if rc_off != 0:
            return SwitchResult(
                ok=False,
                message=tr(
                    f"Не удалось перевести {other.name} в unmanaged: {err_off.strip()}",
                    f"Failed to set {other.name} to unmanaged: {err_off.strip()}",
                ),
            )

    rc_on, _, err_on = run_cmd(
        ["nmcli", "device", "set", target.name, "managed", "yes"], timeout=10
    )
    if rc_on != 0:
        hint = ""
        if _is_monitor_adapter(target, sys_net):
            hint = tr(
                f" (адаптер {target.name} в режиме monitor — выведите его: "
                f"`sudo iw dev {target.name} set type managed`)",
                f" ({target.name} is in monitor mode — restore it with: "
                f"`sudo iw dev {target.name} set type managed`)",
            )
        return SwitchResult(
            ok=False,
            message=tr(
                f"Не удалось включить управление для {target.name}: {err_on.strip()}{hint}",
                f"Failed to enable NetworkManager control on {target.name}: {err_on.strip()}{hint}",
            ),
        )
    run_cmd(["nmcli", "device", "set", target.name, "autoconnect", "yes"], timeout=10)

    if persist and role in VALID_ROLES:
        save_preferred_role(role, state_dir=state_dir)

    ready_state = _wait_for_target_ready(target.name)

    reconnected_to = ""
    warning = ""
    if handoff_uuid:
        reconnected_to, warning = _handoff_connection(
            target.name, handoff_uuid, handoff_name, ready_state
        )

    role_label = role or target.role
    if reconnected_to:
        msg = tr(
            f"Основной адаптер: {target.name} ({role_label}), подключён к «{reconnected_to}»",
            f"Primary adapter: {target.name} ({role_label}), connected to \"{reconnected_to}\"",
        )
    else:
        msg = tr(
            f"Основной адаптер: {target.name} ({role_label})",
            f"Primary adapter: {target.name} ({role_label})",
        )

    if notify:
        if warning:
            send_toast("warn", "Wi-Fi", f"{msg}. {warning}", "wifi")
        else:
            send_toast("success", "Wi-Fi", msg, "wifi")

    return SwitchResult(
        ok=True,
        message=msg,
        warning=warning,
        active_iface=target.name,
        active_role=role_label,
        reconnected_to=reconnected_to,
    )


def switch_main(
    target_spec: str,
    force: bool = False,
    persist: bool = True,
    notify: bool = False,
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
    state_dir: Path | None = None,
) -> SwitchResult:
    """Switch the exclusive main Wi-Fi adapter to target_spec."""
    with acquire_lock(state_dir=state_dir):
        return _switch_main_unlocked(
            target_spec=target_spec,
            force=force,
            persist=persist,
            notify=notify,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )


def toggle_main(
    force: bool = False,
    notify: bool = True,
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
    state_dir: Path | None = None,
) -> SwitchResult:
    """Toggle between internal and external Wi-Fi adapters."""
    with acquire_lock(state_dir=state_dir):
        adapters = discover_adapters(sys_net=sys_net, detailed=False)
        ext = next((a for a in adapters if a.role == "external"), None)
        intl = next((a for a in adapters if a.role == "internal"), None)

        if ext and ext.managed and (intl is None or not intl.managed):
            next_role = "internal"
        else:
            next_role = "external"

        return _switch_main_unlocked(
            target_spec=next_role,
            force=force,
            persist=True,
            notify=notify,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )


def set_adapter_managed(
    target_spec: str,
    managed: bool,
    force: bool = False,
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
    state_dir: Path | None = None,
) -> SwitchResult:
    """Enable or disable NetworkManager control on a single adapter without changing main.json."""
    with acquire_lock(state_dir=state_dir):
        adapters = discover_adapters(sys_net=sys_net, detailed=False)
        role, target = resolve_target(target_spec, adapters)
        if target is None:
            return SwitchResult(
                ok=False,
                message=tr(f"Адаптер «{target_spec}» не найден", f"Adapter \"{target_spec}\" not found"),
            )

        if managed:
            if not force:
                conflicts = check_conflicts(target, adapters, sys_net=sys_net, proc_root=proc_root)
                if conflicts:
                    return SwitchResult(
                        ok=False,
                        message=tr(
                            f"Включение {target.name} заблокировано: "
                            f"{'; '.join(conflicts)}. Используйте --force.",
                            f"Enabling {target.name} blocked: "
                            f"{'; '.join(conflicts)}. Use --force.",
                        ),
                    )
            rc, _, err = run_cmd(
                ["nmcli", "device", "set", target.name, "managed", "yes"], timeout=10
            )
            if rc != 0:
                return SwitchResult(ok=False, message=tr(f"Ошибка: {err.strip()}", f"Error: {err.strip()}"))
            run_cmd(["nmcli", "device", "set", target.name, "autoconnect", "yes"], timeout=10)
            return SwitchResult(
                ok=True,
                message=tr(
                    f"Управление NetworkManager включено на {target.name}",
                    f"NetworkManager control enabled on {target.name}",
                ),
                active_iface=target.name,
                active_role=role or target.role,
            )

        if target.managed and target.nm_state not in ("disconnected", "unavailable", "unmanaged", ""):
            run_cmd(["nmcli", "device", "disconnect", target.name], timeout=10)
        rc, _, err = run_cmd(
            ["nmcli", "device", "set", target.name, "managed", "no"], timeout=10
        )
        if rc != 0:
            return SwitchResult(ok=False, message=tr(f"Ошибка: {err.strip()}", f"Error: {err.strip()}"))
        return SwitchResult(
            ok=True,
            message=tr(
                f"Адаптер {target.name} переведён в режим unmanaged",
                f"Adapter {target.name} set to unmanaged",
            ),
            active_iface=target.name,
            active_role=role or target.role,
        )


def _ensure_internal_managed(intl: AdapterInfo) -> None:
    if not intl.managed:
        run_cmd(["nmcli", "device", "set", intl.name, "managed", "yes"], timeout=10)
    run_cmd(["nmcli", "device", "set", intl.name, "autoconnect", "yes"], timeout=10)


def _try_internal_fallback(
    event: str,
    adapters: list[AdapterInfo],
    conflicts: list[str],
    sys_net: Path,
    proc_root: Path,
) -> SwitchResult | None:
    """Restore internal connectivity if conflicts block switching and no adapter is managed."""
    if any(a.managed for a in adapters):
        return None
    intl = next((a for a in adapters if a.role == "internal"), None)
    if intl is None:
        return None
    if _check_internal_fallback_conflicts(intl, adapters, sys_net=sys_net, proc_root=proc_root):
        return None
    _ensure_internal_managed(intl)
    send_toast(
        "warn",
        "Wi-Fi",
        tr(
            f"Включён {intl.name} для интернета ({'; '.join(conflicts)})",
            f"Enabled {intl.name} for internet ({'; '.join(conflicts)})",
        ),
        "wifi",
    )
    return SwitchResult(
        ok=True,
        message=tr(
            f"Частичное восстановление ({event}): включён {intl.name} ({'; '.join(conflicts)})",
            f"Partial fallback ({event}): enabled {intl.name} ({'; '.join(conflicts)})",
        ),
        active_iface=intl.name,
        active_role="internal",
    )


def apply_saved(
    event: str,
    sys_net: Path = Path("/sys/class/net"),
    proc_root: Path = Path("/proc"),
    state_dir: Path | None = None,
) -> SwitchResult:
    """Apply saved preferred adapter role on boot or USB add/remove udev event."""
    if event not in ("boot", "add", "remove"):
        return SwitchResult(ok=False, message=tr(f"Неизвестное событие: {event}", f"Unknown event: {event}"))

    with acquire_lock(state_dir=state_dir):
        preferred = load_preferred_role(state_dir=state_dir)

        if event == "remove":
            time.sleep(REMOVE_SETTLE_SEC)
            adapters = discover_adapters(sys_net=sys_net, detailed=False)
            ext = next((a for a in adapters if a.role == "external"), None)
            intl = next((a for a in adapters if a.role == "internal"), None)
            if ext is None and intl is not None:
                fallback_conflicts = _check_internal_fallback_conflicts(
                    intl, adapters, sys_net=sys_net, proc_root=proc_root
                )
                if fallback_conflicts:
                    return SwitchResult(
                        ok=True,
                        message=tr(
                            f"Пропущено ({event}): {'; '.join(fallback_conflicts)}",
                            f"Skipped ({event}): {'; '.join(fallback_conflicts)}",
                        ),
                    )
                was_unmanaged = not intl.managed
                _ensure_internal_managed(intl)
                if was_unmanaged:
                    send_toast(
                        "warn",
                        "Wi-Fi",
                        tr(
                            f"USB-адаптер отключён — возврат на {intl.name}",
                            f"USB adapter unplugged — switched back to {intl.name}",
                        ),
                        "wifi",
                    )
                return SwitchResult(
                    ok=True,
                    message=tr(
                        f"USB-адаптер отключён — активен {intl.name}",
                        f"USB adapter unplugged — {intl.name} active",
                    ),
                    active_iface=intl.name,
                    active_role="internal",
                )
            conflicts = check_global_conflicts(adapters, sys_net=sys_net, proc_root=proc_root)
            if conflicts:
                return SwitchResult(
                    ok=True,
                    message=tr(
                        f"Пропущено ({event}): {'; '.join(conflicts)}",
                        f"Skipped ({event}): {'; '.join(conflicts)}",
                    ),
                )
            return SwitchResult(
                ok=True,
                message=tr("Событие remove обработано", "Remove event processed"),
            )

        adapters = discover_adapters(sys_net=sys_net, detailed=False)
        conflicts = check_global_conflicts(adapters, sys_net=sys_net, proc_root=proc_root)
        if conflicts:
            fallback = _try_internal_fallback(event, adapters, conflicts, sys_net, proc_root)
            if fallback is not None:
                return fallback
            return SwitchResult(
                ok=True,
                message=tr(
                    f"Пропущено ({event}): {'; '.join(conflicts)}",
                    f"Skipped ({event}): {'; '.join(conflicts)}",
                ),
            )

        if event == "add":
            if preferred != "external":
                intl = next((a for a in adapters if a.role == "internal"), None)
                if (
                    intl is not None
                    and not any(a.managed for a in adapters)
                    and not _check_internal_fallback_conflicts(
                        intl, adapters, sys_net=sys_net, proc_root=proc_root
                    )
                ):
                    _ensure_internal_managed(intl)
                    return SwitchResult(
                        ok=True,
                        message=tr(
                            f"Сохранён internal — включён {intl.name}, внешний адаптер оставлен unmanaged",
                            f"Preferred internal — enabled {intl.name}, external adapter left unmanaged",
                        ),
                        active_iface=intl.name,
                        active_role="internal",
                    )
                return SwitchResult(
                    ok=True,
                    message=tr(
                        "Сохранён internal — внешний адаптер оставлен unmanaged",
                        "Preferred internal — external adapter left unmanaged",
                    ),
                )

            deadline = time.monotonic() + ADD_WAIT_TIMEOUT_SEC
            ext: AdapterInfo | None = None
            while True:
                adapters = discover_adapters(sys_net=sys_net, detailed=False)
                ext = next((a for a in adapters if a.role == "external"), None)
                if ext is not None and ext.nm_state:
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(POLL_INTERVAL_SEC)

            if ext is None or not ext.nm_state:
                return SwitchResult(
                    ok=False,
                    message=tr(
                        "Внешний адаптер не зарегистрирован в NetworkManager",
                        "External adapter is not registered in NetworkManager",
                    ),
                )

            conflicts = check_conflicts(ext, adapters, sys_net=sys_net, proc_root=proc_root)
            if conflicts:
                fallback = _try_internal_fallback(event, adapters, conflicts, sys_net, proc_root)
                if fallback is not None:
                    return fallback
                return SwitchResult(
                    ok=True,
                    message=tr(
                        f"Пропущено (add): {'; '.join(conflicts)}",
                        f"Skipped (add): {'; '.join(conflicts)}",
                    ),
                )

            return _switch_main_unlocked(
                target_spec="external",
                force=False,
                persist=False,
                notify=True,
                sys_net=sys_net,
                proc_root=proc_root,
                state_dir=state_dir,
            )

        # event == "boot"
        ext = next((a for a in adapters if a.role == "external"), None)
        intl = next((a for a in adapters if a.role == "internal"), None)
        if preferred == "external":
            if ext is not None and ext.nm_state:
                return _switch_main_unlocked(
                    target_spec="external",
                    force=False,
                    persist=False,
                    notify=True,
                    sys_net=sys_net,
                    proc_root=proc_root,
                    state_dir=state_dir,
                )
            if intl is not None:
                _ensure_internal_managed(intl)
                return SwitchResult(
                    ok=True,
                    message=tr(
                        f"USB-адаптер не подключён при загрузке — активен {intl.name}",
                        f"USB adapter not connected at boot — {intl.name} active",
                    ),
                    active_iface=intl.name,
                    active_role="internal",
                )
            return SwitchResult(
                ok=True,
                message=tr("Адаптеры не найдены при загрузке", "No adapters found at boot"),
            )

        # preferred == "internal"
        if intl is not None:
            if ext is not None and ext.managed:
                return _switch_main_unlocked(
                    target_spec="internal",
                    force=False,
                    persist=False,
                    notify=False,
                    sys_net=sys_net,
                    proc_root=proc_root,
                    state_dir=state_dir,
                )
            _ensure_internal_managed(intl)
        if ext is not None and ext.managed:
            run_cmd(["nmcli", "device", "set", ext.name, "managed", "no"], timeout=10)
        return SwitchResult(
            ok=True,
            message=tr(
                f"Восстановлен встроенный адаптер ({intl.name if intl else 'internal'})",
                f"Restored internal adapter ({intl.name if intl else 'internal'})",
            ),
            active_iface=intl.name if intl else "",
            active_role="internal",
        )


def scan_networks(iface: str, rescan: bool = False) -> list[WifiNetwork]:
    """Scan available Wi-Fi networks on a specific interface."""
    if rescan:
        run_cmd(["nmcli", "device", "wifi", "rescan", "ifname", iface], timeout=15)

    rc, out, _ = run_cmd(
        [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,SSID,SIGNAL,SECURITY,FREQ,BARS",
            "device",
            "wifi",
            "list",
            "ifname",
            iface,
        ]
    )
    if rc != 0:
        return []

    seen: dict[str, WifiNetwork] = {}
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if len(parts) < 6:
            continue
        in_use = parts[0].strip() == "*"
        ssid = parts[1].replace("\\:", ":").strip()
        if not ssid:
            continue
        try:
            signal = int(parts[2].strip() or "0")
        except ValueError:
            signal = 0
        security = parts[3].strip() or "OPEN"
        freq = parts[4].strip()
        bars = parts[5].strip()

        existing = seen.get(ssid)
        if existing is None or in_use or signal > existing.signal:
            seen[ssid] = WifiNetwork(
                in_use=in_use,
                ssid=ssid,
                signal=signal,
                security=security,
                freq=freq,
                bars=bars,
            )

    return sorted(seen.values(), key=lambda n: (not n.in_use, -n.signal))


def _find_saved_uuids_for_ssid(ssid: str) -> list[tuple[int, str]]:
    """Return [(timestamp, uuid)] for saved Wi-Fi profiles matching ssid."""
    rc, out, _ = run_cmd(["nmcli", "-t", "-f", "UUID,TYPE,TIMESTAMP,NAME", "connection", "show"])
    if rc != 0:
        return []

    target_lower = ssid.strip().lower()
    matches: list[tuple[int, str]] = []
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(parts) < 4:
            continue
        uuid = parts[0].strip()
        ctype = parts[1].strip()
        if ctype != "802-11-wireless" or not uuid:
            continue
        try:
            ts = int(parts[2].strip() or "0")
        except ValueError:
            ts = 0

        rc_s, out_s, _ = run_cmd(
            ["nmcli", "-t", "-f", "802-11-wireless.ssid", "connection", "show", "uuid", uuid]
        )
        if rc_s != 0:
            continue
        prof_ssid = ""
        for sline in out_s.splitlines():
            if sline.startswith("802-11-wireless.ssid:"):
                prof_ssid = sline.split(":", 1)[1].replace("\\:", ":").strip()
                break
        if prof_ssid.lower() == target_lower:
            matches.append((ts, uuid))

    matches.sort(key=lambda item: item[0], reverse=True)
    return matches


def _delete_saved_uuids(uuids: list[str]) -> None:
    if not uuids:
        return
    cmd = ["nmcli", "connection", "delete"]
    for u in uuids:
        cmd.extend(["uuid", u])
    run_cmd(cmd, timeout=10)


def connect_network(
    iface: str,
    ssid: str,
    password: str | None = None,
    security: str = "",
) -> tuple[bool, str]:
    """Connect iface to ssid cleanly without creating broken profiles or BSSID locks."""
    if password:
        existing = [u for _, u in _find_saved_uuids_for_ssid(ssid)]
        _delete_saved_uuids(existing)

        sec_upper = security.upper()
        key_mgmt = (
            "sae"
            if ("WPA3" in sec_upper and "WPA2" not in sec_upper and "WPA1" not in sec_upper)
            else "wpa-psk"
        )
        rc_add, out_add, err_add = run_cmd(
            [
                "nmcli",
                "connection",
                "add",
                "type",
                "wifi",
                "con-name",
                ssid,
                "ifname",
                "*",
                "ssid",
                ssid,
                "connection.autoconnect",
                "no",
                "802-11-wireless-security.key-mgmt",
                key_mgmt,
                "802-11-wireless-security.psk",
                password,
            ],
            timeout=10,
        )
        if rc_add != 0:
            msg = (err_add or out_add).strip().splitlines()[-1] if (err_add or out_add).strip() else ""
            return False, msg

        created = [u for _, u in _find_saved_uuids_for_ssid(ssid)]
        rc_up, out_up, err_up = run_cmd(
            ["nmcli", "connection", "up", ssid, "ifname", iface],
            timeout=25,
        )
        if rc_up == 0:
            run_cmd(["nmcli", "connection", "modify", ssid, "connection.autoconnect", "yes"])
            msg = out_up.strip().splitlines()[-1] if out_up.strip() else tr("Подключено", "Connected")
            return True, msg

        _delete_saved_uuids(created)
        msg = (err_up or out_up).strip().splitlines()[-1] if (err_up or out_up).strip() else ""
        return False, msg

    saved = _find_saved_uuids_for_ssid(ssid)
    if saved:
        best_uuid = saved[0][1]
        _ensure_profile_unpinned(best_uuid, iface)
        rc, out, err = run_cmd(
            ["nmcli", "connection", "up", "uuid", best_uuid, "ifname", iface],
            timeout=25,
        )
        combined = f"{out}\n{err}"
        if rc == 0:
            msg = out.strip().splitlines()[-1] if out.strip() else tr("Подключено", "Connected")
            return True, msg
        if "Secrets were required" in combined or "no secrets" in combined.lower():
            return False, "NEEDS_PASSWORD"
        msg = (err or out).strip().splitlines()[-1] if (err or out).strip() else ""
        return False, msg

    if security and security.upper() != "OPEN":
        return False, "NEEDS_PASSWORD"

    rc, out, err = run_cmd(
        ["nmcli", "device", "wifi", "connect", ssid, "ifname", iface],
        timeout=25,
    )
    msg = (out or err).strip().splitlines()[-1] if (out or err).strip() else ""
    return rc == 0, msg


def disconnect_interface(iface: str) -> tuple[bool, str]:
    """Disconnect the specified interface."""
    rc, out, err = run_cmd(["nmcli", "device", "disconnect", iface], timeout=10)
    msg = (out or err).strip().splitlines()[-1] if (out or err).strip() else ""
    return rc == 0, msg
