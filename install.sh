#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
BIN_LINK="$BIN_DIR/wifi"
FISH_COMP_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/fish/completions"
FISH_COMP_LINK="$FISH_COMP_DIR/wifi.fish"

if [ "${1:-}" = "--uninstall" ]; then
    if [ -L "$BIN_LINK" ]; then
        rm -f "$BIN_LINK"
        echo "Удалена ссылка: $BIN_LINK"
    fi
    if [ -L "$FISH_COMP_LINK" ]; then
        rm -f "$FISH_COMP_LINK"
        echo "Удалено автодополнение Fish: $FISH_COMP_LINK"
    fi
    echo "Готово."
    exit 0
fi

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    cat <<'EOF'
Использование:
  ./install.sh              Установить команду `wifi` в ~/.local/bin и автодополнение Fish
  ./install.sh --uninstall  Удалить установленные симлинки
EOF
    exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "Ошибка: не найден python3. Установите Python 3.10+." >&2
    exit 1
fi

if ! command -v nmcli >/dev/null 2>&1; then
    echo "Ошибка: не найден nmcli. Установите и включите NetworkManager." >&2
    exit 1
fi

if ! command -v iw >/dev/null 2>&1; then
    echo "Предупреждение: не найден iw — определение режима monitor/AP и параметров сигнала будет ограничено." >&2
fi

mkdir -p "$BIN_DIR"
chmod +x "$SCRIPT_DIR/wifi_mgr.py"
ln -sfn "$SCRIPT_DIR/wifi_mgr.py" "$BIN_LINK"
echo "Установлено: $BIN_LINK -> $SCRIPT_DIR/wifi_mgr.py"

if command -v fish >/dev/null 2>&1 || [ -d "${XDG_CONFIG_HOME:-$HOME/.config}/fish" ]; then
    mkdir -p "$FISH_COMP_DIR"
    ln -sfn "$SCRIPT_DIR/completions/wifi.fish" "$FISH_COMP_LINK"
    echo "Установлено автодополнение Fish: $FISH_COMP_LINK"
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
        echo "Подсказка: добавьте $BIN_DIR в PATH, чтобы запускать команду \`wifi\` из любого каталога."
        ;;
esac
