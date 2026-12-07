#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="/usr/local/lib/wifi-dual-manager"
BIN_LINK="/usr/local/bin/wifi"
SYSTEMD_DIR="/etc/systemd/system"
UDEV_DIR="/etc/udev/rules.d"
NETWORK_DIR="/etc/systemd/network"
CONFIG_DIR="/etc/wifi-dual-manager"
CONFIG_FILE="$CONFIG_DIR/config.json"
FISH_VENDOR_DIR="/usr/share/fish/vendor_completions.d"

WITH_LINK_NAMES=0
OVERWRITE_CONFIG=0
UNINSTALL=0
USB_VID=""
USB_PID=""

usage() {
    cat <<'EOF'
Использование:
  sudo ./install-autohook.sh [опции]

Опции:
  --with-link-names   Создать /etc/systemd/network/10-wifi-{internal,external}.link
                      для закрепления имён wifi0 / wifi1 по найденным MAC
  --usb-vid <vid>     Явно задать USB idVendor (4 hex-символа) для udev-правила
  --usb-pid <pid>     Явно задать USB idProduct (4 hex-символа) для udev-правила
  --overwrite-config  Перезаписать /etc/wifi-dual-manager/config.json
  --uninstall         Удалить systemd-юниты, udev-правило, библиотеку и .link-файлы
  -h, --help          Показать эту справку
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --uninstall)
            UNINSTALL=1
            ;;
        --with-link-names)
            WITH_LINK_NAMES=1
            ;;
        --overwrite-config)
            OVERWRITE_CONFIG=1
            ;;
        --usb-vid)
            shift
            USB_VID="${1:-}"
            ;;
        --usb-pid)
            shift
            USB_PID="${1:-}"
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Неизвестная опция: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
    shift
done

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
    echo "Запустите от root: sudo $0 ${*:-}" >&2
    exit 1
fi

if [ "$UNINSTALL" -eq 1 ]; then
    systemctl disable --now wifi-main-restore.service >/dev/null 2>&1 || true
    rm -f "$SYSTEMD_DIR/wifi-main-restore.service" \
          "$SYSTEMD_DIR/wifi-main-hotplug@.service" \
          "$UDEV_DIR/99-wifi-main-hotplug.rules" \
          "$NETWORK_DIR/10-wifi-internal.link" \
          "$NETWORK_DIR/10-wifi-external.link" \
          "$FISH_VENDOR_DIR/wifi.fish"
    if [ -L "$BIN_LINK" ] && [ "$(readlink -f "$BIN_LINK" || true)" = "$LIB_DIR/wifi_mgr.py" ]; then
        rm -f "$BIN_LINK"
    fi
    rm -rf "$LIB_DIR"
    systemctl daemon-reload
    udevadm control --reload-rules
    echo "Автопереключение wifi-dual-manager удалено."
    echo "Конфигурация ($CONFIG_FILE) и состояние пользователя сохранены."
    exit 0
fi

TARGET_USER="${SUDO_USER:-root}"
if [ "$TARGET_USER" != "root" ] && getent passwd "$TARGET_USER" >/dev/null 2>&1; then
    TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
    TARGET_GROUP="$(id -gn "$TARGET_USER")"
    STATE_DIR="$TARGET_HOME/.local/state/wifi-dual-manager"
else
    TARGET_USER="root"
    TARGET_GROUP="root"
    STATE_DIR="/var/lib/wifi-dual-manager"
fi

read_perm_mac() {
    local dev="$1"
    local mac=""
    if [ -r "$dev/phy80211/macaddress" ]; then
        mac="$(tr -d '[:space:]' < "$dev/phy80211/macaddress" | tr '[:upper:]' '[:lower:]')"
    elif [ -r "$dev/address" ]; then
        mac="$(tr -d '[:space:]' < "$dev/address" | tr '[:upper:]' '[:lower:]')"
    fi
    printf '%s' "$mac"
}

detect_usb_vid_pid() {
    local dev="$1"
    local cur
    cur="$(readlink -f "$dev/device" 2>/dev/null || true)"
    for _ in 1 2 3 4; do
        [ -n "$cur" ] || break
        if [ -r "$cur/idVendor" ] && [ -r "$cur/idProduct" ]; then
            printf '%s:%s' \
                "$(tr -d '[:space:]' < "$cur/idVendor" | tr '[:upper:]' '[:lower:]')" \
                "$(tr -d '[:space:]' < "$cur/idProduct" | tr '[:upper:]' '[:lower:]')"
            return 0
        fi
        cur="$(dirname "$cur")"
    done
    return 1
}

INTERNAL_MAC=""
EXTERNAL_MAC=""
DETECTED_VID=""
DETECTED_PID=""

for dev in /sys/class/net/*; do
    [ -e "$dev" ] || continue
    if [ ! -d "$dev/wireless" ] && [ ! -e "$dev/phy80211" ]; then
        continue
    fi
    if [ -r "$dev/type" ] && [ "$(tr -d '[:space:]' < "$dev/type")" = "803" ]; then
        continue
    fi
    bus=""
    if [ -e "$dev/device/subsystem" ]; then
        bus="$(basename "$(readlink -f "$dev/device/subsystem")")"
    fi
    mac="$(read_perm_mac "$dev")"
    case "$bus" in
        pci|sdio|platform|acpi)
            if [ -z "$INTERNAL_MAC" ] && [ -n "$mac" ]; then
                INTERNAL_MAC="$mac"
            fi
            ;;
        usb)
            if [ -z "$EXTERNAL_MAC" ] && [ -n "$mac" ]; then
                EXTERNAL_MAC="$mac"
            fi
            if [ -z "$DETECTED_VID" ] && vidpid="$(detect_usb_vid_pid "$dev")"; then
                DETECTED_VID="${vidpid%%:*}"
                DETECTED_PID="${vidpid##*:}"
            fi
            ;;
    esac
done

FINAL_VID="${USB_VID:-$DETECTED_VID}"
FINAL_PID="${USB_PID:-$DETECTED_PID}"

install -d -m 0755 -o root -g root "$LIB_DIR"
install -m 0644 -o root -g root "$SCRIPT_DIR/wifi_core.py" "$LIB_DIR/wifi_core.py"
install -m 0755 -o root -g root "$SCRIPT_DIR/wifi_mgr.py" "$LIB_DIR/wifi_mgr.py"

if [ ! -e "$BIN_LINK" ] || [ -L "$BIN_LINK" ]; then
    ln -sfn "$LIB_DIR/wifi_mgr.py" "$BIN_LINK"
fi

install -m 0644 -o root -g root "$SCRIPT_DIR/systemd/wifi-main-restore.service" "$SYSTEMD_DIR/wifi-main-restore.service"
install -m 0644 -o root -g root "$SCRIPT_DIR/systemd/wifi-main-hotplug@.service" "$SYSTEMD_DIR/wifi-main-hotplug@.service"

UDEV_TMP="$(mktemp)"
trap 'rm -f "$UDEV_TMP"' EXIT
if [ -n "$FINAL_VID" ] && [ -n "$FINAL_PID" ]; then
    cat > "$UDEV_TMP" <<EOF
# Auto-apply saved main Wi-Fi adapter when external USB Wi-Fi ($FINAL_VID:$FINAL_PID) appears as normal Wi-Fi
ACTION=="add", SUBSYSTEM=="net", ENV{DEVTYPE}=="wlan", ENV{ID_VENDOR_ID}=="$FINAL_VID", ENV{ID_MODEL_ID}=="$FINAL_PID", ATTR{type}=="1", TAG+="systemd", ENV{SYSTEMD_WANTS}="wifi-main-hotplug@add.service"

# Auto-fallback to internal Wi-Fi ONLY on physical USB unplug of $FINAL_VID:$FINAL_PID, never on virtual monitor iface removal
ACTION=="remove", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_VENDOR_ID}=="$FINAL_VID", ENV{ID_MODEL_ID}=="$FINAL_PID", RUN+="/usr/bin/systemctl start --no-block wifi-main-hotplug@remove.service"
EOF
else
    cp "$SCRIPT_DIR/udev/99-wifi-main-hotplug.rules" "$UDEV_TMP"
fi
install -m 0644 -o root -g root "$UDEV_TMP" "$UDEV_DIR/99-wifi-main-hotplug.rules"

if [ "$WITH_LINK_NAMES" -eq 1 ]; then
    install -d -m 0755 -o root -g root "$NETWORK_DIR"
    if [ -n "$INTERNAL_MAC" ]; then
        cat > "$NETWORK_DIR/10-wifi-internal.link" <<EOF
[Match]
PermanentMACAddress=$INTERNAL_MAC
Type=wlan
OriginalName=wlan[0-9] wlan[0-9][0-9]

[Link]
Name=wifi0
EOF
        chmod 0644 "$NETWORK_DIR/10-wifi-internal.link"
    fi
    if [ -n "$EXTERNAL_MAC" ]; then
        cat > "$NETWORK_DIR/10-wifi-external.link" <<EOF
[Match]
PermanentMACAddress=$EXTERNAL_MAC
Type=wlan
OriginalName=wlan[0-9] wlan[0-9][0-9]

[Link]
Name=wifi1
EOF
        chmod 0644 "$NETWORK_DIR/10-wifi-external.link"
    fi
fi

install -d -m 0755 -o root -g root "$CONFIG_DIR"
if [ ! -e "$CONFIG_FILE" ] || [ "$OVERWRITE_CONFIG" -eq 1 ]; then
    python3 - "$CONFIG_FILE" "$INTERNAL_MAC" "$EXTERNAL_MAC" "$STATE_DIR" "$TARGET_USER" <<'PY'
import json
import sys
from pathlib import Path

cfg_path, int_mac, ext_mac, state_dir, user = sys.argv[1:6]
payload = {
    "internal_mac": int_mac,
    "external_mac": ext_mac,
    "state_dir": state_dir,
    "user": "" if user == "root" else user,
    "lang": "auto",
    "notify_backend": "auto",
    "extra_global_conflicts": [],
    "extra_monitor_conflicts": [],
}
Path(cfg_path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY
    chmod 0644 "$CONFIG_FILE"
fi

install -d -m 0755 -o "$TARGET_USER" -g "$TARGET_GROUP" "$STATE_DIR"
if [ ! -e "$STATE_DIR/lock" ]; then
    install -m 0644 -o "$TARGET_USER" -g "$TARGET_GROUP" /dev/null "$STATE_DIR/lock"
fi

if [ -d "$FISH_VENDOR_DIR" ]; then
    install -m 0644 -o root -g root "$SCRIPT_DIR/completions/wifi.fish" "$FISH_VENDOR_DIR/wifi.fish"
fi

systemctl daemon-reload
systemctl enable wifi-main-restore.service
udevadm control --reload-rules

echo "Установлено: $LIB_DIR, systemd-юниты, udev-правило ($UDEV_DIR/99-wifi-main-hotplug.rules)."
echo "Пользователь состояния: $TARGET_USER ($STATE_DIR)"
if [ -n "$FINAL_VID" ] && [ -n "$FINAL_PID" ]; then
    echo "udev-правило привязано к USB-адаптеру $FINAL_VID:$FINAL_PID."
else
    echo "USB Wi-Fi не обнаружен при установке — установлено универсальное udev-правило для USB WLAN."
fi
if [ "$WITH_LINK_NAMES" -eq 1 ]; then
    echo "Созданы .link-файлы в $NETWORK_DIR (internal=${INTERNAL_MAC:-не найден}, external=${EXTERNAL_MAC:-не найден})."
fi
