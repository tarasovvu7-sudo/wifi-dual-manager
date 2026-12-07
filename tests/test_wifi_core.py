#!/usr/bin/env python3
"""Unit tests for wifi_core and wifi_mgr CLI (all system/network calls mocked)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import wifi_core  # noqa: E402
import wifi_mgr  # noqa: E402

TEST_INTERNAL_MAC = "02:00:00:00:00:01"
TEST_EXTERNAL_MAC = "02:00:00:00:00:02"


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent host /etc or ~/.config files from leaking into unit tests."""
    monkeypatch.setenv("WIFI_MGR_CONFIG", str(tmp_path / "nonexistent-config.json"))
    monkeypatch.setenv("WIFI_MGR_LANG", "ru")
    monkeypatch.delenv("WIFI_MGR_STATE_DIR", raising=False)


def _create_mock_iface(
    sys_net: Path,
    name: str,
    perm_mac: str,
    bus: str,
    iface_type: str = "1",
    active_mac: str | None = None,
    phy_name: str = "phy0",
    driver: str = "mt7921e",
) -> Path:
    dev = sys_net / name
    (dev / "wireless").mkdir(parents=True)
    (dev / "type").write_text(f"{iface_type}\n", encoding="utf-8")
    (dev / "address").write_text(f"{active_mac or perm_mac}\n", encoding="utf-8")

    phy_dir = dev / "phy80211"
    phy_dir.mkdir(parents=True)
    (phy_dir / "macaddress").write_text(f"{perm_mac}\n", encoding="utf-8")
    (phy_dir / "name").write_text(f"{phy_name}\n", encoding="utf-8")

    bus_target = sys_net.parent / "buses" / bus
    bus_target.mkdir(parents=True, exist_ok=True)
    drv_target = sys_net.parent / "drivers" / driver
    drv_target.mkdir(parents=True, exist_ok=True)

    (dev / "device").mkdir(parents=True)
    os.symlink(bus_target, dev / "device" / "subsystem")
    os.symlink(drv_target, dev / "device" / "driver")
    return dev


def _create_mock_proc(proc_root: Path, pid: int, comm: str, argv: list[str] | None = None) -> None:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "comm").write_text(f"{comm}\n", encoding="utf-8")
    if argv is not None:
        (pdir / "cmdline").write_bytes(b"\x00".join(a.encode("utf-8") for a in argv) + b"\x00")


def test_discover_adapters_by_perm_mac_and_skips_monitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps({"internal_mac": TEST_INTERNAL_MAC, "external_mac": TEST_EXTERNAL_MAC}),
        encoding="utf-8",
    )
    monkeypatch.setenv("WIFI_MGR_CONFIG", str(cfg_file))

    sys_net = tmp_path / "sys_net"
    _create_mock_iface(
        sys_net,
        "wlan0",
        perm_mac=TEST_INTERNAL_MAC,
        bus="pci",
        active_mac="aa:bb:cc:dd:ee:ff",  # randomized MAC
        phy_name="phy0",
        driver="mt7921e",
    )
    _create_mock_iface(
        sys_net,
        "wlan1",
        perm_mac=TEST_EXTERNAL_MAC,
        bus="usb",
        phy_name="phy1",
        driver="usb_wifi_drv",
    )
    _create_mock_iface(
        sys_net,
        "wlan1mon",
        perm_mac=TEST_EXTERNAL_MAC,
        bus="usb",
        iface_type="803",
        phy_name="phy1",
        driver="usb_wifi_drv",
    )

    def fake_run(args: list[str], timeout: int = 10):
        if args[:3] == ["nmcli", "-t", "-f"]:
            return (
                0,
                "wlan0:wifi:connected:uuid-1:MyHome\\:5G\n"
                "wlan1:wifi:unmanaged:--:--\n",
                "",
            )
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, f"Interface {args[2]}\n\ttype managed\n", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        adapters = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)

    assert [a.name for a in adapters] == ["wlan0", "wlan1"]
    assert adapters[0].role == "internal"
    assert adapters[0].perm_mac == TEST_INTERNAL_MAC
    assert adapters[0].managed is True
    assert adapters[0].connection == "MyHome:5G"
    assert adapters[0].con_uuid == "uuid-1"
    assert adapters[1].role == "external"
    assert adapters[1].managed is False


def test_discover_adapters_bus_fallback(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys_net"
    _create_mock_iface(sys_net, "wlp3s0", perm_mac="11:22:33:44:55:66", bus="pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wlx99", perm_mac="77:88:99:aa:bb:cc", bus="usb", phy_name="phy1")

    with patch.object(wifi_core, "run_cmd", return_value=(0, "", "")):
        adapters = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)

    assert [(a.name, a.role) for a in adapters] == [("wlp3s0", "internal"), ("wlx99", "external")]


def test_discover_adapters_config_mac_override_and_sdio_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys_net = tmp_path / "sys_net"
    _create_mock_iface(sys_net, "wlan_sdio", perm_mac="02:aa:bb:cc:dd:01", bus="sdio", phy_name="phy0")
    _create_mock_iface(sys_net, "wlan_custom", perm_mac="02:aa:bb:cc:dd:02", bus="usb", phy_name="phy1")

    with patch.object(wifi_core, "run_cmd", return_value=(0, "", "")):
        adapters = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)
    assert [(a.name, a.role) for a in adapters] == [
        ("wlan_sdio", "internal"),
        ("wlan_custom", "external"),
    ]

    cfg_file = tmp_path / "override.json"
    cfg_file.write_text(
        json.dumps({"internal_mac": "02:AA:BB:CC:DD:02", "external_mac": "02:AA:BB:CC:DD:01"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("WIFI_MGR_CONFIG", str(cfg_file))
    with patch.object(wifi_core, "run_cmd", return_value=(0, "", "")):
        overridden = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)
    assert [(a.name, a.role) for a in overridden] == [
        ("wlan_custom", "internal"),
        ("wlan_sdio", "external"),
    ]


def test_cli_parsing() -> None:
    assert wifi_mgr.parse_cli_args([]).action == "tui"
    assert wifi_mgr.parse_cli_args(["--help"]).action == "help"

    p1 = wifi_mgr.parse_cli_args(["main", "wlan1"])
    assert (p1.action, p1.target, p1.force) == ("main", "wlan1", False)

    p2 = wifi_mgr.parse_cli_args(["wlan1", "main"])
    assert (p2.action, p2.target, p2.force) == ("main", "wlan1", False)

    p3 = wifi_mgr.parse_cli_args(["main", "external", "--force"])
    assert (p3.action, p3.target, p3.force) == ("main", "external", True)

    p4 = wifi_mgr.parse_cli_args(["toggle"])
    assert (p4.action, p4.notify) == ("toggle", True)

    p5 = wifi_mgr.parse_cli_args(["status", "--json"])
    assert (p5.action, p5.json_output) == ("status", True)

    p6 = wifi_mgr.parse_cli_args(["on", "wlan1"])
    assert (p6.action, p6.target) == ("on", "wlan1")

    p7 = wifi_mgr.parse_cli_args(["off", "wlan0"])
    assert (p7.action, p7.target) == ("off", "wlan0")

    p8 = wifi_mgr.parse_cli_args(["apply-saved", "--event", "add"])
    assert (p8.action, p8.event) == ("apply-saved", "add")

    with pytest.raises(ValueError):
        wifi_mgr.parse_cli_args(["unknown"])


def test_switch_main_happy_path_and_handoff(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys_net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")

    calls: list[list[str]] = []
    nm_phase = {"switched": False}

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:3] == ["nmcli", "-t", "-f"]:
            if not nm_phase["switched"]:
                return 0, "wlan0:wifi:connected:uuid-home:HomeNet\nwlan1:wifi:unmanaged:--:--\n", ""
            return 0, "wlan0:wifi:unmanaged:--:--\nwlan1:wifi:disconnected:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, f"Interface {args[2]}\n\ttype managed\n", ""
        if args == ["nmcli", "device", "set", "wlan1", "managed", "yes"]:
            nm_phase["switched"] = True
            return 0, "", ""
        if args[:4] == ["nmcli", "-g", "connection.interface-name", "connection"]:
            return 0, "wlan0\n", ""
        return 0, "", ""

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core.time, "sleep"),
    ):
        res = wifi_core.switch_main(
            "wlan1",
            persist=True,
            notify=True,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )

    assert res.ok is True
    assert res.active_iface == "wlan1"
    assert res.active_role == "external"
    assert res.reconnected_to == "HomeNet"
    assert res.warning == ""
    assert wifi_core.load_preferred_role(state_dir) == "external"

    assert ["nmcli", "device", "disconnect", "wlan0"] in calls
    assert ["nmcli", "device", "set", "wlan0", "managed", "no"] in calls
    assert ["nmcli", "device", "set", "wlan1", "managed", "yes"] in calls
    assert ["nmcli", "device", "set", "wlan1", "autoconnect", "yes"] in calls
    assert ["nmcli", "connection", "modify", "uuid", "uuid-home", "connection.interface-name", ""] in calls
    assert ["nmcli", "connection", "up", "uuid", "uuid-home", "ifname", "wlan1"] in calls


def test_switch_main_handoff_failure_keeps_new_main(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys_net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")

    calls: list[list[str]] = []
    nm_phase = {"switched": False}

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:3] == ["nmcli", "-t", "-f"]:
            if not nm_phase["switched"]:
                return 0, "wlan0:wifi:connected:uuid-pixel:Pixel_7\nwlan1:wifi:unmanaged:--:--\n", ""
            return 0, "wlan0:wifi:unmanaged:--:--\nwlan1:wifi:disconnected:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, f"Interface {args[2]}\n\ttype managed\n", ""
        if args == ["nmcli", "device", "set", "wlan1", "managed", "yes"]:
            nm_phase["switched"] = True
            return 0, "", ""
        if args[:4] == ["nmcli", "-g", "connection.interface-name", "connection"]:
            return 0, "", ""
        if args[:3] == ["nmcli", "connection", "up"]:
            return 4, "", "Connection activation failed"
        return 0, "", ""

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core.time, "sleep"),
    ):
        res = wifi_core.switch_main(
            "wlan1",
            persist=True,
            notify=False,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )

    assert res.ok is True
    assert res.active_iface == "wlan1"
    assert res.reconnected_to == ""
    assert "Pixel_7" in res.warning
    assert wifi_core.load_preferred_role(state_dir) == "external"
    # Must NOT roll back wlan0 to managed yes
    assert ["nmcli", "device", "set", "wlan0", "managed", "yes"] not in calls
    assert ["nmcli", "device", "wifi", "rescan", "ifname", "wlan1"] in calls


def test_switch_main_missing_usb_does_not_touch_wlan0(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys_net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")

    calls: list[list[str]] = []

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:3] == ["nmcli", "-t", "-f"]:
            return 0, "wlan0:wifi:connected:uuid-1:Net\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, "Interface wlan0\n\ttype managed\n", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        res = wifi_core.switch_main(
            "wlan1",
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )

    assert res.ok is False
    assert not any(c[:3] == ["nmcli", "device", "disconnect"] for c in calls)
    assert not any(c[:3] == ["nmcli", "device", "set"] for c in calls)


def test_conflict_guards_block_and_force_overrides(tmp_path: Path) -> None:
    sys_net = tmp_path / "sys_net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")
    _create_mock_iface(
        sys_net, "wlan1mon", TEST_EXTERNAL_MAC, "usb", iface_type="803", phy_name="phy1"
    )
    _create_mock_proc(proc_root, 999999, "wifi-repeater-tui", ["/usr/bin/wifi-repeater-tui"])

    def fake_run(args: list[str], timeout: int = 10):
        if args[:3] == ["nmcli", "-t", "-f"]:
            return 0, "wlan0:wifi:connected:uuid-1:Net\nwlan1:wifi:unmanaged:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, f"Interface {args[2]}\n\ttype managed\n", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        blocked = wifi_core.switch_main(
            "wlan1",
            force=False,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )
        assert blocked.ok is False
        assert "wifi-repeater-tui" in blocked.message
        assert "wlan1mon" in blocked.message

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core.time, "sleep"),
    ):
        forced = wifi_core.switch_main(
            "wlan1",
            force=True,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )
        assert forced.ok is True
        assert forced.active_iface == "wlan1"


def test_apply_saved_remove_add_and_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "quickshell").mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    sys_net = tmp_path / "sys_net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    wifi_core.save_preferred_role("external", state_dir=state_dir)

    calls: list[list[str]] = []

    def fake_run_remove(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:3] == ["nmcli", "-t", "-f"]:
            return 0, "wlan0:wifi:unmanaged:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, "Interface wlan0\n\ttype managed\n", ""
        return 0, "", ""

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run_remove),
        patch.object(wifi_core.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "caelestia" else None),
        patch.object(wifi_core.time, "sleep"),
    ):
        res_rm = wifi_core.apply_saved("remove", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)

    assert res_rm.ok is True
    assert ["nmcli", "device", "set", "wlan0", "managed", "yes"] in calls
    assert ["nmcli", "device", "set", "wlan0", "autoconnect", "yes"] in calls
    assert wifi_core.load_preferred_role(state_dir) == "external"
    assert any(c[:4] == ["caelestia", "shell", "toaster", "warn"] for c in calls)

    # Boot when preferred=external and USB missing -> ensures wlan0 managed
    calls.clear()
    with patch.object(wifi_core, "run_cmd", side_effect=fake_run_remove):
        res_boot = wifi_core.apply_saved("boot", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)
    assert res_boot.ok is True
    assert ["nmcli", "device", "set", "wlan0", "managed", "yes"] in calls

    # Add event when preferred=external and wlan1 appears -> switches to wlan1
    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")
    calls.clear()
    nm_phase = {"switched": False}

    def fake_run_add(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:3] == ["nmcli", "-t", "-f"]:
            if not nm_phase["switched"]:
                return 0, "wlan0:wifi:connected:uuid-1:Net\nwlan1:wifi:unmanaged:--:--\n", ""
            return 0, "wlan0:wifi:unmanaged:--:--\nwlan1:wifi:disconnected:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, f"Interface {args[2]}\n\ttype managed\n", ""
        if args == ["nmcli", "device", "set", "wlan1", "managed", "yes"]:
            nm_phase["switched"] = True
            return 0, "", ""
        return 0, "", ""

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run_add),
        patch.object(wifi_core.time, "sleep"),
    ):
        res_add = wifi_core.apply_saved("add", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)
    assert res_add.ok is True
    assert res_add.active_iface == "wlan1"

    # Add event when kismet is running -> skipped without touching interfaces
    _create_mock_proc(proc_root, 999998, "kismet", ["/usr/bin/kismet"])
    calls.clear()
    with patch.object(wifi_core, "run_cmd", side_effect=fake_run_add):
        res_busy = wifi_core.apply_saved("add", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)
    assert res_busy.ok is True
    assert "kismet" in res_busy.message
    assert not any(c[:3] == ["nmcli", "device", "set"] for c in calls)

    # Add event when preferred=internal -> ignores wlan1
    (proc_root / "999998").rename(tmp_path / "gone_proc")
    wifi_core.save_preferred_role("internal", state_dir=state_dir)
    calls.clear()
    with patch.object(wifi_core, "run_cmd", side_effect=fake_run_add):
        res_int = wifi_core.apply_saved("add", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)
    assert res_int.ok is True
    assert not any(c[:3] == ["nmcli", "device", "set"] for c in calls)


def test_state_validation_and_on_off_preserves_preferred(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    main_file = state_dir / "main.json"

    main_file.write_text("{corrupt json", encoding="utf-8")
    assert wifi_core.load_preferred_role(state_dir) == "internal"

    main_file.write_text(json.dumps({"preferred": "rm -rf /"}), encoding="utf-8")
    assert wifi_core.load_preferred_role(state_dir) == "internal"

    wifi_core.save_preferred_role("external", state_dir=state_dir)
    assert wifi_core.load_preferred_role(state_dir) == "external"

    sys_net = tmp_path / "sys_net"
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")

    def fake_run(args: list[str], timeout: int = 10):
        if args[:3] == ["nmcli", "-t", "-f"]:
            return 0, "wlan0:wifi:connected:uuid-1:Net\nwlan1:wifi:unmanaged:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, f"Interface {args[2]}\n\ttype managed\n", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        res_on = wifi_core.set_adapter_managed("wlan1", True, sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)
        assert res_on.ok is True
        assert wifi_core.load_preferred_role(state_dir) == "external"

        res_off = wifi_core.set_adapter_managed("wlan0", False, sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)
        assert res_off.ok is True
        assert wifi_core.load_preferred_role(state_dir) == "external"


def test_connect_network_no_passwordless_profile_created() -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        if args == ["nmcli", "-t", "-f", "UUID,TYPE,TIMESTAMP,NAME", "connection", "show"]:
            return 0, "", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        ok, msg = wifi_core.connect_network("wlan1", "HiddenSec", password=None, security="WPA2")

    assert ok is False
    assert msg == "NEEDS_PASSWORD"
    assert not any("add" in c or "connect" in c for c in calls)


def test_discover_adapters_keeps_in_place_monitor_and_skips_secondary_vif(tmp_path: Path) -> None:
    sys_net = tmp_path / "net"
    _create_mock_iface(sys_net, "wifi0", TEST_INTERNAL_MAC, "pci", iface_type="1", phy_name="phy0")
    _create_mock_iface(sys_net, "wifi0mon", TEST_INTERNAL_MAC, "pci", iface_type="803", phy_name="phy0")
    _create_mock_iface(sys_net, "wifi1", TEST_EXTERNAL_MAC, "usb", iface_type="803", phy_name="phy1")

    def fake_run(args: list[str], timeout: int = 10):
        if args[:2] == ["nmcli", "-t"]:
            return 0, "wifi0:wifi:connected:uuid-1:Net\n", ""
        if args == ["iw", "dev", "wifi0", "info"]:
            return 0, "Interface wifi0\n\ttype managed\n\twiphy 0\n", ""
        if args == ["iw", "dev", "wifi1", "info"]:
            return 0, "Interface wifi1\n\ttype monitor\n\twiphy 1\n", ""
        return 1, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        adapters = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)

    assert [(a.name, a.role, a.iw_type) for a in adapters] == [
        ("wifi0", "internal", "managed"),
        ("wifi1", "external", "monitor"),
    ]


def test_resolve_target_wifi0_wifi1_aliases(tmp_path: Path) -> None:
    sys_net = tmp_path / "net"
    _create_mock_iface(sys_net, "wifi0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wifi1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")

    with patch.object(wifi_core, "run_cmd", return_value=(1, "", "")):
        adapters = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)

    assert wifi_core.resolve_target("wifi0", adapters)[1].name == "wifi0"
    assert wifi_core.resolve_target("wifi1", adapters)[1].name == "wifi1"
    assert wifi_core.resolve_target("wlan0", adapters)[1].name == "wifi0"
    assert wifi_core.resolve_target("wlan1", adapters)[1].name == "wifi1"

    sys_swapped = tmp_path / "swapped"
    _create_mock_iface(sys_swapped, "wlan0", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")
    _create_mock_iface(sys_swapped, "wlan1", TEST_INTERNAL_MAC, "pci", phy_name="phy0")

    with patch.object(wifi_core, "run_cmd", return_value=(1, "", "")):
        swapped = wifi_core.discover_adapters(sys_net=sys_swapped, detailed=False)

    assert wifi_core.resolve_target("wlan0", swapped)[1].role == "external"
    assert wifi_core.resolve_target("wifi0", swapped)[1].name == "wlan1"
    assert wifi_core.resolve_target("wifi1", swapped)[1].name == "wlan0"


def test_switch_main_internal_allowed_while_external_monitor_and_airgeddon_running(tmp_path: Path) -> None:
    sys_net = tmp_path / "net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    _create_mock_iface(sys_net, "wifi0", TEST_INTERNAL_MAC, "pci", iface_type="1", phy_name="phy0")
    _create_mock_iface(sys_net, "wifi1", TEST_EXTERNAL_MAC, "usb", iface_type="803", phy_name="phy1")
    _create_mock_proc(proc_root, 15668, "airgeddon.sh", ["bash", "/opt/airgeddon/airgeddon.sh"])

    wifi0_managed = False
    calls: list[list[str]] = []

    def fake_run(args: list[str], timeout: int = 10):
        nonlocal wifi0_managed
        calls.append(args)
        if args[:2] == ["nmcli", "-t"]:
            state = "wifi0:wifi:disconnected:--:--\n" if wifi0_managed else "wifi0:wifi:unmanaged:--:--\n"
            return 0, state, ""
        if args == ["iw", "dev", "wifi0", "info"]:
            return 0, "Interface wifi0\n\ttype managed\n\twiphy 0\n", ""
        if args == ["iw", "dev", "wifi1", "info"]:
            return 0, "Interface wifi1\n\ttype monitor\n\twiphy 1\n", ""
        if args == ["nmcli", "device", "set", "wifi0", "managed", "yes"]:
            wifi0_managed = True
            return 0, "", ""
        if args == ["nmcli", "device", "set", "wifi1", "managed", "yes"]:
            return 1, "", "Error: Device 'wifi1' cannot be managed in monitor mode."
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run), patch.object(wifi_core, "send_toast"):
        res_internal = wifi_core.switch_main(
            "wifi0",
            force=False,
            persist=True,
            notify=False,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )
        res_blocked_ext = wifi_core.switch_main(
            "wifi1",
            force=False,
            persist=False,
            notify=False,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )
        res_forced_ext = wifi_core.switch_main(
            "wifi1",
            force=True,
            persist=False,
            notify=False,
            sys_net=sys_net,
            proc_root=proc_root,
            state_dir=state_dir,
        )

    assert res_internal.ok is True
    assert res_internal.active_iface == "wifi0"
    assert ["nmcli", "device", "set", "wifi0", "managed", "yes"] in calls
    assert ["nmcli", "device", "set", "wifi1", "managed", "no"] not in calls
    assert res_blocked_ext.ok is False
    assert "monitor" in res_blocked_ext.message
    assert res_forced_ext.ok is False
    assert "sudo iw dev wifi1 set type managed" in res_forced_ext.message


def test_apply_saved_remove_with_airgeddon_vs_hostapd_and_internal_monitor(tmp_path: Path) -> None:
    sys_net = tmp_path / "net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    wifi_core.save_preferred_role("external", state_dir=state_dir)
    _create_mock_iface(sys_net, "wifi0", TEST_INTERNAL_MAC, "pci", iface_type="1", phy_name="phy0")
    _create_mock_proc(proc_root, 15668, "airgeddon.sh", ["bash", "/opt/airgeddon/airgeddon.sh"])

    calls: list[list[str]] = []

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:2] == ["nmcli", "-t"]:
            return 0, "wifi0:wifi:unmanaged:--:--\n", ""
        if args == ["iw", "dev", "wifi0", "info"]:
            return 0, "Interface wifi0\n\ttype managed\n\twiphy 0\n", ""
        return 0, "", ""

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core, "send_toast"),
        patch.object(wifi_core, "REMOVE_SETTLE_SEC", 0),
    ):
        res_airgeddon = wifi_core.apply_saved("remove", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)

    assert res_airgeddon.ok is True
    assert res_airgeddon.active_iface == "wifi0"
    assert ["nmcli", "device", "set", "wifi0", "managed", "yes"] in calls

    # Now hostapd is running -> remove fallback must pause
    calls.clear()
    _create_mock_proc(proc_root, 20001, "hostapd", ["hostapd", "/etc/hostapd.conf"])
    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core, "send_toast"),
        patch.object(wifi_core, "REMOVE_SETTLE_SEC", 0),
    ):
        res_hostapd = wifi_core.apply_saved("remove", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)

    assert res_hostapd.ok is True
    assert "hostapd" in res_hostapd.message
    assert not any(c[:3] == ["nmcli", "device", "set"] for c in calls)

    # Now no conflicting processes, but wifi0 itself is in monitor mode -> pause
    calls.clear()
    proc_clean = tmp_path / "proc_clean"
    proc_clean.mkdir()
    (sys_net / "wifi0" / "type").write_text("803\n", encoding="utf-8")
    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core, "send_toast"),
        patch.object(wifi_core, "REMOVE_SETTLE_SEC", 0),
    ):
        res_mon = wifi_core.apply_saved("remove", sys_net=sys_net, proc_root=proc_clean, state_dir=state_dir)

    assert res_mon.ok is True
    assert "Пропущено (remove)" in res_mon.message
    assert not any(c[:3] == ["nmcli", "device", "set"] for c in calls)


def test_apply_saved_add_recovers_internal_when_all_unmanaged_and_conflict_active(tmp_path: Path) -> None:
    sys_net = tmp_path / "net"
    proc_root = tmp_path / "proc"
    state_dir = tmp_path / "state"
    wifi_core.save_preferred_role("external", state_dir=state_dir)
    _create_mock_iface(sys_net, "wifi0", TEST_INTERNAL_MAC, "pci", iface_type="1", phy_name="phy0")
    _create_mock_iface(sys_net, "wifi1", TEST_EXTERNAL_MAC, "usb", iface_type="803", phy_name="phy1")
    _create_mock_proc(proc_root, 15668, "airgeddon.sh", ["bash", "/opt/airgeddon/airgeddon.sh"])

    calls: list[list[str]] = []

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        if args[:2] == ["nmcli", "-t"]:
            return 0, "wifi0:wifi:unmanaged:--:--\nwifi1:wifi:unmanaged:--:--\n", ""
        if args == ["iw", "dev", "wifi0", "info"]:
            return 0, "Interface wifi0\n\ttype managed\n\twiphy 0\n", ""
        if args == ["iw", "dev", "wifi1", "info"]:
            return 0, "Interface wifi1\n\ttype monitor\n\twiphy 1\n", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run), patch.object(wifi_core, "send_toast"):
        res = wifi_core.apply_saved("add", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir)

    assert res.ok is True
    assert res.active_iface == "wifi0"
    assert ["nmcli", "device", "set", "wifi0", "managed", "yes"] in calls
    assert ["nmcli", "device", "set", "wifi0", "autoconnect", "yes"] in calls
    assert not any(c[:4] == ["nmcli", "device", "set", "wifi1"] for c in calls)


def test_send_toast_auto_detection_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_dir = tmp_path / "run_user"
    runtime_dir.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    calls: list[list[str]] = []

    def fake_run(args: list[str], timeout: int = 10):
        calls.append(args)
        return 0, "", ""

    # 1. Neither caelestia nor notify-send available -> silent no-op
    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core.shutil, "which", return_value=None),
        patch.object(wifi_core.os, "geteuid", return_value=1000),
    ):
        wifi_core.send_toast("info", "Wi-Fi", "Hello")
    assert calls == []

    # 2. notify-send only -> falls back to notify-send
    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(
            wifi_core.shutil,
            "which",
            side_effect=lambda name: "/usr/bin/notify-send" if name == "notify-send" else None,
        ),
        patch.object(wifi_core.os, "geteuid", return_value=1000),
    ):
        wifi_core.send_toast("warn", "Wi-Fi", "USB disconnected")
    assert len(calls) == 1
    assert calls[0][:7] == [
        "notify-send",
        "-a",
        "Wi-Fi Manager",
        "-u",
        "normal",
        "-i",
        "network-wireless",
    ]
    assert calls[0][7:] == ["Wi-Fi", "USB disconnected"]

    # 3. Caelestia available + quickshell socket dir -> prefers caelestia
    calls.clear()
    (runtime_dir / "quickshell").mkdir()
    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"),
        patch.object(wifi_core.os, "geteuid", return_value=1000),
    ):
        wifi_core.send_toast("success", "Wi-Fi", "Switched")
    assert calls == [["caelestia", "shell", "toaster", "success", "Wi-Fi", "Switched", "wifi"]]

    # 4. notify_backend="none" disables notifications even when tools exist
    calls.clear()
    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"),
        patch.object(wifi_core.os, "geteuid", return_value=1000),
    ):
        wifi_core.send_toast("info", "Wi-Fi", "Muted", config={"notify_backend": "none"})
    assert calls == []


def test_get_state_dir_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    xdg_state = tmp_path / "xdg_state"
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))

    with patch.object(wifi_core.os, "geteuid", return_value=1000):
        assert wifi_core.get_state_dir(config={}) == xdg_state / "wifi-dual-manager"
        assert wifi_core.get_state_dir(config={"state_dir": str(tmp_path / "custom")}) == (
            tmp_path / "custom"
        )

    monkeypatch.setenv("WIFI_MGR_STATE_DIR", str(tmp_path / "env_state"))
    assert wifi_core.get_state_dir(config={"state_dir": str(tmp_path / "custom")}) == (
        tmp_path / "env_state"
    )


def test_detects_extra_and_builtin_wireless_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys_net = tmp_path / "net"
    proc_root = tmp_path / "proc"
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")
    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")
    _create_mock_proc(proc_root, 12345, "airodump-ng", ["airodump-ng", "wlan1mon"])

    with patch.object(wifi_core, "run_cmd", return_value=(1, "", "")):
        adapters = wifi_core.discover_adapters(sys_net=sys_net, detailed=False)

    reasons_builtin = wifi_core.check_conflicts(
        adapters[1], adapters, sys_net=sys_net, proc_root=proc_root
    )
    assert any("airodump-ng" in r for r in reasons_builtin)

    cfg_file = tmp_path / "tools.json"
    cfg_file.write_text(json.dumps({"extra_monitor_conflicts": ["my-custom-sniffer"]}), encoding="utf-8")
    monkeypatch.setenv("WIFI_MGR_CONFIG", str(cfg_file))

    proc_custom = tmp_path / "proc_custom"
    _create_mock_proc(proc_custom, 22222, "my-custom-sniffer", ["my-custom-sniffer"])
    reasons_extra = wifi_core.check_conflicts(
        adapters[1], adapters, sys_net=sys_net, proc_root=proc_custom
    )
    assert any("my-custom-sniffer" in r for r in reasons_extra)


def test_localization_precedence_cli_and_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WIFI_MGR_LANG", raising=False)
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert wifi_core.get_lang(config={}) == "en"

    monkeypatch.setenv("LANG", "ru_RU.UTF-8")
    assert wifi_core.get_lang(config={}) == "ru"

    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    assert wifi_core.get_lang(config={}) == "en"
    assert wifi_core.get_lang(config={"lang": "ru"}) == "ru"

    monkeypatch.setenv("WIFI_MGR_LANG", "en")
    assert wifi_core.get_lang(config={"lang": "ru"}) == "en"

    # CLI --lang flag handling
    p_tui = wifi_mgr.parse_cli_args(["--lang", "en"])
    assert (p_tui.action, p_tui.lang) == ("tui", "en")

    p_help = wifi_mgr.parse_cli_args(["--help", "--lang", "en"])
    assert (p_help.action, p_help.lang) == ("help", "en")

    p_status = wifi_mgr.parse_cli_args(["status", "--lang=en"])
    assert (p_status.action, p_status.lang) == ("status", "en")

    with pytest.raises(ValueError):
        wifi_mgr.parse_cli_args(["--lang", "fr"])

    # English messages in switch_main and apply_saved
    sys_net = tmp_path / "net_en"
    proc_root = tmp_path / "proc_en"
    state_dir = tmp_path / "state_en"
    proc_root.mkdir()
    _create_mock_iface(sys_net, "wlan0", TEST_INTERNAL_MAC, "pci", phy_name="phy0")

    def fake_run(args: list[str], timeout: int = 10):
        if args[:3] == ["nmcli", "-t", "-f"]:
            return 0, "wlan0:wifi:unmanaged:--:--\n", ""
        if args[:2] == ["iw", "dev"] and args[-1] == "info":
            return 0, "Interface wlan0\n\ttype managed\n", ""
        return 0, "", ""

    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        missing = wifi_core.switch_main(
            "wlan1", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir
        )
    assert missing.ok is False
    assert "not found" in missing.message

    _create_mock_iface(sys_net, "wlan1", TEST_EXTERNAL_MAC, "usb", phy_name="phy1")
    _create_mock_proc(proc_root, 77777, "hostapd", ["hostapd"])
    with patch.object(wifi_core, "run_cmd", side_effect=fake_run):
        blocked = wifi_core.switch_main(
            "wlan1", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir
        )
    assert blocked.ok is False
    assert "blocked" in blocked.message
    assert "Use --force" in blocked.message

    with (
        patch.object(wifi_core, "run_cmd", side_effect=fake_run),
        patch.object(wifi_core, "send_toast"),
        patch.object(wifi_core, "REMOVE_SETTLE_SEC", 0),
    ):
        rm_res = wifi_core.apply_saved(
            "remove", sys_net=sys_net, proc_root=proc_root, state_dir=state_dir
        )
    assert rm_res.ok is True
    assert "Skipped (remove)" in rm_res.message

