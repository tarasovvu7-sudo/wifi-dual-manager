#!/usr/bin/env python3
"""CLI and TUI manager for exclusive dual Wi-Fi adapter switching via NetworkManager."""

from __future__ import annotations

import curses
from dataclasses import asdict, dataclass
import json
import os
import shutil
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import wifi_core  # noqa: E402
from wifi_core import tr  # noqa: E402


@dataclass
class ParsedCommand:
    """Parsed CLI command and options."""

    action: str  # "tui" | "help" | "main" | "toggle" | "status" | "on" | "off" | "apply-saved"
    target: str = ""
    force: bool = False
    notify: bool = False
    json_output: bool = False
    event: str = ""
    lang: str = ""


HELP_TEXT_RU = """Использование:
  wifi [--lang ru|en]               Запустить интерактивный TUI
  wifi main <адаптер> [--force]     Сделать адаптер основным (второй -> unmanaged)
  wifi <адаптер> main [--force]     Алиас для `wifi main <адаптер>`
  wifi toggle [--force]             Переключить основной адаптер туда-обратно
  wifi status [--json]              Показать состояние адаптеров и сохранённый выбор
  wifi on <адаптер> [--force]       Включить управление NetworkManager на адаптере
  wifi off <адаптер>                Отключить адаптер и перевести в unmanaged
  wifi apply-saved --event <e>      Служебная команда (boot | add | remove)

Флаги:
  --lang <ru|en>                    Принудительно выбрать язык интерфейса
  -f, --force                       Игнорировать блокировки monitor/AP/утилит
  --notify / --no-notify            Включить или отключить системное уведомление
  --json                            Вывод `status` в формате JSON
  -h, --help                        Показать эту справку

Адаптеры:
  wifi0 | wlan0 | internal | builtin   Встроенный адаптер (PCI/SDIO)
  wifi1 | wlan1 | external | usb       Выносной USB-адаптер
  <имя_интерфейса>                     Любой интерфейс (например, wlp3s0, wlx...)

Примеры:
  wifi main wifi1
  wifi wifi1 main
  wifi wifi0 main
  wifi toggle
  wifi status
"""

HELP_TEXT_EN = """Usage:
  wifi [--lang en|ru]               Launch interactive TUI
  wifi main <adapter> [--force]     Set primary adapter (others -> unmanaged)
  wifi <adapter> main [--force]     Alias for `wifi main <adapter>`
  wifi toggle [--force]             Toggle primary adapter back and forth
  wifi status [--json]              Show adapter states and saved preference
  wifi on <adapter> [--force]       Enable NetworkManager control on adapter
  wifi off <adapter>                Disconnect adapter and set it to unmanaged
  wifi apply-saved --event <e>      Internal hook command (boot | add | remove)

Options:
  --lang <en|ru>                    Override UI language
  -f, --force                       Override monitor/AP/tool conflict locks
  --notify / --no-notify            Enable or disable desktop notifications
  --json                            Output `status` as JSON
  -h, --help                        Show this help message

Adapters:
  wifi0 | wlan0 | internal | builtin   Built-in adapter (PCI/SDIO)
  wifi1 | wlan1 | external | usb       External USB adapter
  <iface_name>                         Any interface name (e.g. wlp3s0, wlx...)

Examples:
  wifi main wifi1
  wifi wifi1 main
  wifi wifi0 main
  wifi toggle
  wifi status
"""


def get_help_text() -> str:
    """Return CLI help text in the active UI language."""
    return HELP_TEXT_RU if wifi_core.get_lang() == "ru" else HELP_TEXT_EN


def parse_cli_args(argv: list[str]) -> ParsedCommand:
    """Parse CLI arguments, supporting both `wifi main wlan1` and `wifi wlan1 main`."""
    if not argv:
        return ParsedCommand(action="tui")

    force = False
    notify: bool | None = None
    json_output = False
    show_help = False
    event = ""
    lang = ""
    positional: list[str] = []

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            show_help = True
        elif arg in ("-f", "--force"):
            force = True
        elif arg == "--notify":
            notify = True
        elif arg == "--no-notify":
            notify = False
        elif arg == "--json":
            json_output = True
        elif arg == "--event":
            if i + 1 >= len(argv):
                raise ValueError(
                    tr(
                        "Флаг --event требует значение (boot | add | remove)",
                        "Flag --event requires a value (boot | add | remove)",
                    )
                )
            event = argv[i + 1]
            i += 1
        elif arg.startswith("--event="):
            event = arg.split("=", 1)[1]
        elif arg == "--lang":
            if i + 1 >= len(argv):
                raise ValueError(
                    tr(
                        "Флаг --lang требует значение (en | ru)",
                        "Flag --lang requires a value (en | ru)",
                    )
                )
            lang = argv[i + 1].strip().lower()
            i += 1
        elif arg.startswith("--lang="):
            lang = arg.split("=", 1)[1].strip().lower()
        elif arg.startswith("-"):
            raise ValueError(tr(f"Неизвестный флаг: {arg}", f"Unknown flag: {arg}"))
        else:
            positional.append(arg)
        i += 1

    if lang and lang not in ("en", "ru"):
        raise ValueError(
            tr(
                f"Неподдерживаемый язык: {lang}. Доступны: en, ru.",
                f"Unsupported language: {lang}. Supported: en, ru.",
            )
        )

    if show_help:
        return ParsedCommand(action="help", lang=lang)

    if not positional:
        if lang and not force and not json_output and notify is None and not event:
            return ParsedCommand(action="tui", lang=lang)
        raise ValueError(
            tr(
                "Не указана команда. Используйте `wifi --help`.",
                "No command specified. Use `wifi --help`.",
            )
        )

    cmd = positional[0].lower()

    if len(positional) == 2 and positional[1].lower() == "main":
        return ParsedCommand(
            action="main",
            target=positional[0],
            force=force,
            notify=bool(notify) if notify is not None else False,
            lang=lang,
        )

    if cmd == "main":
        if len(positional) != 2:
            raise ValueError(
                tr(
                    "Использование: wifi main <wifi0|wifi1|internal|external>",
                    "Usage: wifi main <wifi0|wifi1|internal|external>",
                )
            )
        return ParsedCommand(
            action="main",
            target=positional[1],
            force=force,
            notify=bool(notify) if notify is not None else False,
            lang=lang,
        )

    if cmd == "toggle":
        if len(positional) != 1:
            raise ValueError(
                tr(
                    "Команда `wifi toggle` не принимает позиционных аргументов",
                    "`wifi toggle` does not take positional arguments",
                )
            )
        return ParsedCommand(
            action="toggle",
            force=force,
            notify=True if notify is None else notify,
            lang=lang,
        )

    if cmd == "status":
        if len(positional) != 1:
            raise ValueError(
                tr(
                    "Команда `wifi status` не принимает позиционных аргументов",
                    "`wifi status` does not take positional arguments",
                )
            )
        return ParsedCommand(action="status", json_output=json_output, lang=lang)

    if cmd in ("on", "off"):
        if len(positional) != 2:
            raise ValueError(
                tr(
                    f"Использование: wifi {cmd} <wifi0|wifi1|internal|external>",
                    f"Usage: wifi {cmd} <wifi0|wifi1|internal|external>",
                )
            )
        return ParsedCommand(action=cmd, target=positional[1], force=force, lang=lang)

    if cmd == "apply-saved":
        if event not in ("boot", "add", "remove"):
            raise ValueError(
                tr(
                    "Использование: wifi apply-saved --event <boot|add|remove>",
                    "Usage: wifi apply-saved --event <boot|add|remove>",
                )
            )
        return ParsedCommand(action="apply-saved", event=event, lang=lang)

    raise ValueError(
        tr(
            f"Неизвестная команда: {' '.join(positional)}. Используйте `wifi --help`.",
            f"Unknown command: {' '.join(positional)}. Use `wifi --help`.",
        )
    )


def _active_main_name(adapters: list[wifi_core.AdapterInfo]) -> str:
    managed = [a for a in adapters if a.managed]
    if len(managed) == 1:
        return managed[0].name
    if managed:
        best = min(
            managed,
            key=lambda a: int(a.metric) if a.metric.isdigit() else 10**9,
        )
        return best.name
    return ""


def print_status(json_output: bool = False) -> int:
    """Print detailed adapter status as human-readable text or JSON."""
    adapters = wifi_core.discover_adapters(detailed=True)
    preferred = wifi_core.load_preferred_role()
    active_main = _active_main_name(adapters)

    if json_output:
        payload = {
            "preferred_role": preferred,
            "active_main": active_main,
            "adapters": [asdict(a) for a in adapters],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    pref_label = (
        tr("внешний (external)", "external")
        if preferred == "external"
        else tr("встроенный (internal)", "internal")
    )
    print(tr(f"Сохранённый основной выбор: {pref_label}", f"Saved primary preference: {pref_label}"))
    if not adapters:
        print(tr("Wi-Fi адаптеры не обнаружены.", "No Wi-Fi adapters detected."))
        return 0

    for a in adapters:
        badges: list[str] = []
        if a.name == active_main:
            badges.append(tr("ОСНОВНОЙ", "PRIMARY"))
        elif a.managed:
            badges.append("MANAGED")
        if a.role == preferred:
            badges.append(tr("СОХРАНЁН", "SAVED"))
        if not a.managed:
            badges.append("UNMANAGED")
        if a.iw_type and a.iw_type.lower() in ("monitor", "ap"):
            badges.append(a.iw_type.upper())

        badge_str = f" [{' | '.join(badges)}]" if badges else ""
        desc = a.product or a.driver or a.bus or "Wi-Fi"
        print(f"\n{a.name} ({a.role}){badge_str} — {desc}")
        print(
            tr(
                f"  Драйвер : {a.driver or '—'} | Шина: {a.bus or '—'} | Постоянный MAC: {a.perm_mac or '—'}",
                f"  Driver  : {a.driver or '—'} | Bus: {a.bus or '—'} | Permanent MAC: {a.perm_mac or '—'}",
            )
        )
        print(
            tr(
                f"  Режим   : iw={a.iw_type or '—'} | NM={a.nm_state or '—'}",
                f"  Mode    : iw={a.iw_type or '—'} | NM={a.nm_state or '—'}",
            )
        )
        net_str = a.ssid or a.connection or "—"
        print(
            tr(
                f"  Сеть    : {net_str} | Сигнал: {a.signal_dbm or '—'} | Частота: {a.freq or '—'}",
                f"  Network : {net_str} | Signal: {a.signal_dbm or '—'} | Freq: {a.freq or '—'}",
            )
        )
        print(
            tr(
                f"  IPv4    : {a.ip4 or '—'} | Шлюз: {a.gateway or '—'} | Метрика: {a.metric or '—'}",
                f"  IPv4    : {a.ip4 or '—'} | Gateway: {a.gateway or '—'} | Metric: {a.metric or '—'}",
            )
        )

    return 0


def prompt_input(stdscr: curses.window, prompt: str, secret: bool = False) -> str | None:
    """Prompt for a single line of text at the bottom of the screen."""
    h, w = stdscr.getmaxyx()
    stdscr.move(h - 2, 0)
    stdscr.clrtoeol()
    stdscr.addnstr(h - 2, 0, prompt, w - 1, curses.A_BOLD)
    stdscr.refresh()

    if not secret:
        curses.echo()
    curses.curs_set(1)
    buf: list[str] = []
    try:
        while True:
            ch = stdscr.get_wch()
            if ch in ("\n", "\r", curses.KEY_ENTER):
                break
            if ch == "\x1b":
                return None
            if ch in ("\b", "\x7f", curses.KEY_BACKSPACE):
                if buf:
                    buf.pop()
            elif isinstance(ch, str) and ch.isprintable():
                buf.append(ch)
            display = ("*" * len(buf)) if secret else "".join(buf)
            stdscr.move(h - 2, len(prompt))
            stdscr.clrtoeol()
            stdscr.addnstr(h - 2, len(prompt), display, max(1, w - len(prompt) - 1))
            stdscr.refresh()
    finally:
        curses.noecho()
        curses.curs_set(0)
    return "".join(buf)


def choose_network_tui(stdscr: curses.window, iface: str) -> str:
    """Interactive network picker for the selected interface; returns status summary."""
    h, w = stdscr.getmaxyx()
    stdscr.erase()
    stdscr.addnstr(
        0,
        0,
        tr(f"Сканирование сетей на {iface}...", f"Scanning networks on {iface}..."),
        w - 1,
        curses.A_BOLD,
    )
    stdscr.refresh()

    networks = wifi_core.scan_networks(iface, rescan=True)
    if not networks:
        stdscr.addnstr(
            2,
            0,
            tr(
                "Сети не найдены. Нажмите любую клавишу...",
                "No networks found. Press any key...",
            ),
            w - 1,
        )
        stdscr.getch()
        return tr(f"Сети не найдены ({iface})", f"No networks found ({iface})")

    idx = 0
    offset = 0
    status_msg = tr(
        "Enter: подключиться | r: пересканировать | Esc/q: назад",
        "Enter: connect | r: rescan | Esc/q: back",
    )

    while True:
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        stdscr.addnstr(
            0,
            0,
            tr(f"Доступные Wi-Fi сети ({iface})", f"Available Wi-Fi networks ({iface})"),
            w - 1,
            curses.A_BOLD,
        )

        list_height = max(1, h - 4)
        if idx < offset:
            offset = idx
        elif idx >= offset + list_height:
            offset = idx - list_height + 1

        for row_i, net in enumerate(networks[offset : offset + list_height]):
            actual_i = offset + row_i
            mark = "*" if net.in_use else " "
            line = f" {mark} {net.ssid:<30} {net.signal:>3}%  {net.bars:<4}  {net.security:<10} {net.freq}"
            attr = curses.A_REVERSE if actual_i == idx else curses.A_NORMAL
            stdscr.addnstr(2 + row_i, 0, line, w - 1, attr)

        stdscr.addnstr(h - 1, 0, status_msg, w - 1, curses.A_DIM)
        stdscr.refresh()

        key = stdscr.getch()
        if key in (ord("q"), 27):
            return tr(f"Обновлено ({iface})", f"Refreshed ({iface})")
        if key in (curses.KEY_UP, ord("k")):
            idx = max(0, idx - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            idx = min(len(networks) - 1, idx + 1)
        elif key == ord("r"):
            stdscr.addnstr(h - 1, 0, tr("Сканирование...", "Scanning..."), w - 1, curses.A_BOLD)
            stdscr.refresh()
            networks = wifi_core.scan_networks(iface, rescan=True)
            idx = min(idx, max(0, len(networks) - 1))
        elif key in (10, 13, curses.KEY_ENTER):
            target = networks[idx]
            stdscr.addnstr(
                h - 1,
                0,
                tr(f"Подключение к {target.ssid}...", f"Connecting to {target.ssid}..."),
                w - 1,
                curses.A_BOLD,
            )
            stdscr.refresh()
            ok, msg = wifi_core.connect_network(iface, target.ssid, security=target.security)
            if ok:
                return tr(
                    f"Подключено к {target.ssid} ({iface})",
                    f"Connected to {target.ssid} ({iface})",
                )

            if msg == "NEEDS_PASSWORD" or target.security != "OPEN":
                password = prompt_input(
                    stdscr,
                    tr(
                        f"Пароль для {target.ssid} (Esc отмена): ",
                        f"Password for {target.ssid} (Esc to cancel): ",
                    ),
                    secret=True,
                )
                if password is None:
                    status_msg = tr("Отменено", "Cancelled")
                    continue
                stdscr.addnstr(
                    h - 1,
                    0,
                    tr(f"Подключение к {target.ssid}...", f"Connecting to {target.ssid}..."),
                    w - 1,
                    curses.A_BOLD,
                )
                stdscr.refresh()
                ok, msg = wifi_core.connect_network(
                    iface, target.ssid, password=password, security=target.security
                )
                if ok:
                    return tr(
                        f"Подключено к {target.ssid} ({iface})",
                        f"Connected to {target.ssid} ({iface})",
                    )

            status_msg = tr(
                f"Ошибка: {msg or 'не удалось подключиться'}",
                f"Error: {msg or 'connection failed'}",
            )


def draw_main(stdscr: curses.window) -> None:
    """Main TUI event loop."""
    curses.curs_set(0)
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_GREEN, -1)
        curses.init_pair(2, curses.COLOR_YELLOW, -1)
        curses.init_pair(3, curses.COLOR_CYAN, -1)

    selected = 0
    status_msg = tr("Готово", "Ready")

    while True:
        adapters = wifi_core.discover_adapters(detailed=True)
        preferred = wifi_core.load_preferred_role()
        active_main = _active_main_name(adapters)
        if adapters:
            selected = min(selected, len(adapters) - 1)

        h, w = stdscr.getmaxyx()
        stdscr.erase()

        title = tr(
            f" Dual Wi-Fi Manager  |  Сохранён: {preferred} ",
            f" Dual Wi-Fi Manager  |  Saved: {preferred} ",
        )
        stdscr.addnstr(0, 0, title, w - 1, curses.A_BOLD | curses.color_pair(3))

        row = 2
        if not adapters:
            stdscr.addnstr(
                row,
                0,
                tr("Wi-Fi интерфейсы не найдены.", "No Wi-Fi interfaces found."),
                w - 1,
            )
        else:
            for idx, iface in enumerate(adapters):
                if row >= h - 3:
                    break
                is_sel = idx == selected
                badges: list[str] = []
                if iface.name == active_main:
                    badges.append(tr("ОСНОВНОЙ", "PRIMARY"))
                if iface.role == preferred:
                    badges.append(tr("СОХРАНЁН", "SAVED"))
                if not iface.managed:
                    badges.append("unmanaged")
                if iface.iw_type and iface.iw_type.lower() in ("monitor", "ap"):
                    badges.append(iface.iw_type)

                badge_str = f" [{' | '.join(badges)}]" if badges else ""
                header = (
                    f"{'> ' if is_sel else '  '}{iface.name} ({iface.role}){badge_str} — "
                    f"{iface.product or iface.driver or 'Wi-Fi'}"
                )
                header_attr = curses.A_REVERSE | curses.A_BOLD if is_sel else curses.A_BOLD
                stdscr.addnstr(row, 0, header, w - 1, header_attr)
                row += 1

                lines = [
                    tr(
                        f"    Состояние : {iface.nm_state or '—'} (iw: {iface.iw_type or '—'}) | "
                        f"Сеть: {iface.ssid or iface.connection or '—'} | IP4: {iface.connectivity or '—'}",
                        f"    State     : {iface.nm_state or '—'} (iw: {iface.iw_type or '—'}) | "
                        f"Network: {iface.ssid or iface.connection or '—'} | IP4: {iface.connectivity or '—'}",
                    ),
                    tr(
                        f"    Сигнал    : {iface.signal_dbm or '—'} | Частота: {iface.freq or '—'} | "
                        f"Скорость: {iface.bitrate or '—'}",
                        f"    Signal    : {iface.signal_dbm or '—'} | Freq: {iface.freq or '—'} | "
                        f"Rate: {iface.bitrate or '—'}",
                    ),
                    tr(
                        f"    Сеть/IP   : {iface.ip4 or '—'} | Шлюз: {iface.gateway or '—'} | "
                        f"Метрика: {iface.metric or '—'}",
                        f"    IPv4/Net  : {iface.ip4 or '—'} | Gateway: {iface.gateway or '—'} | "
                        f"Metric: {iface.metric or '—'}",
                    ),
                    tr(
                        f"    Драйвер   : {iface.driver or '—'} | Постоянный MAC: {iface.perm_mac or '—'}",
                        f"    Driver    : {iface.driver or '—'} | Permanent MAC: {iface.perm_mac or '—'}",
                    ),
                ]
                for line in lines:
                    if row >= h - 3:
                        break
                    stdscr.addnstr(row, 0, line, w - 1)
                    row += 1
                row += 1

        help_bar = tr(
            "[↑/↓] Выбор  [p] Основной  [f] Force осн.  [o] Вкл/выкл NM  "
            "[c] Подкл.  [d] Откл.  [r] Обновить  [q] Выход",
            "[↑/↓] Select  [p] Primary  [f] Force prim.  [o] Toggle NM  "
            "[c] Connect  [d] Disconn.  [r] Refresh  [q] Quit",
        )
        stdscr.addnstr(
            h - 2,
            0,
            tr(f"Статус: {status_msg}", f"Status: {status_msg}"),
            w - 1,
            curses.color_pair(2),
        )
        stdscr.addnstr(h - 1, 0, help_bar, w - 1, curses.A_DIM)
        stdscr.refresh()

        key = stdscr.getch()
        if key in (ord("q"), ord("Q")):
            break
        if key in (curses.KEY_UP, ord("k")) and adapters:
            selected = (selected - 1) % len(adapters)
        elif key in (curses.KEY_DOWN, ord("j")) and adapters:
            selected = (selected + 1) % len(adapters)
        elif key == ord("r"):
            status_msg = tr("Обновлено", "Refreshed")
        elif key in (ord("p"), ord("f")) and adapters:
            sel = adapters[selected]
            force_switch = key == ord("f")
            action_label = tr(
                "Принудительное переключение" if force_switch else "Переключение",
                "Force switching" if force_switch else "Switching",
            )
            stdscr.addnstr(
                h - 2,
                0,
                tr(
                    f"{action_label} основного адаптера на {sel.name}...",
                    f"{action_label} primary adapter to {sel.name}...",
                ),
                w - 1,
                curses.A_BOLD,
            )
            stdscr.clrtoeol()
            stdscr.refresh()
            res = wifi_core.switch_main(sel.name, force=force_switch, persist=True, notify=True)
            status_msg = f"{res.message} ({res.warning})" if res.warning else res.message
        elif key == ord("o") and adapters:
            sel = adapters[selected]
            res = wifi_core.set_adapter_managed(sel.name, not sel.managed)
            status_msg = res.message
        elif key == ord("c") and adapters:
            sel = adapters[selected]
            if not sel.managed:
                status_msg = tr(
                    "Адаптер unmanaged — сначала нажмите [p] или [o]",
                    "Adapter is unmanaged — press [p] or [o] first",
                )
            else:
                status_msg = choose_network_tui(stdscr, sel.name)
        elif key == ord("d") and adapters:
            sel = adapters[selected]
            ok, msg = wifi_core.disconnect_interface(sel.name)
            status_msg = msg if msg else tr(
                "Отключено" if ok else "Ошибка отключения",
                "Disconnected" if ok else "Disconnect failed",
            )


def _print_result(res: wifi_core.SwitchResult) -> int:
    if res.ok:
        print(res.message)
        if res.warning:
            print(tr(f"Предупреждение: {res.warning}", f"Warning: {res.warning}"), file=sys.stderr)
        return 0
    print(tr(f"Ошибка: {res.message}", f"Error: {res.message}"), file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        parsed = parse_cli_args(args)
    except ValueError as exc:
        print(tr(f"Ошибка: {exc}", f"Error: {exc}"), file=sys.stderr)
        return 1

    if parsed.lang:
        os.environ["WIFI_MGR_LANG"] = parsed.lang

    if parsed.action == "help":
        print(get_help_text(), end="")
        return 0

    if not shutil.which("nmcli"):
        print(
            tr(
                "Ошибка: не найден nmcli. Установите и запустите NetworkManager.",
                "Error: nmcli not found. Install and start NetworkManager.",
            ),
            file=sys.stderr,
        )
        return 1

    if parsed.action == "status":
        return print_status(json_output=parsed.json_output)

    if parsed.action == "main":
        res = wifi_core.switch_main(
            parsed.target,
            force=parsed.force,
            persist=True,
            notify=parsed.notify,
        )
        return _print_result(res)

    if parsed.action == "toggle":
        res = wifi_core.toggle_main(force=parsed.force, notify=parsed.notify)
        return _print_result(res)

    if parsed.action == "on":
        res = wifi_core.set_adapter_managed(parsed.target, True, force=parsed.force)
        return _print_result(res)

    if parsed.action == "off":
        res = wifi_core.set_adapter_managed(parsed.target, False, force=parsed.force)
        return _print_result(res)

    if parsed.action == "apply-saved":
        res = wifi_core.apply_saved(parsed.event)
        return _print_result(res)

    try:
        curses.wrapper(draw_main)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
