# wifi-dual-manager (`wifi`)

Минималистичный TUI и CLI-менеджер на Python (без внешних зависимостей) для эксклюзивного переключения основного Wi-Fi адаптера через NetworkManager на Linux — например, между встроенным PCI/SDIO Wi-Fi и внешним USB-адаптером.

## Возможности

- **Интерактивный TUI (`wifi`)** на `curses`: просмотр статуса, уровня сигнала, частоты, IPv4/шлюза/метрики, сканирование сетей и подключение к новым/сохранённым точкам доступа.
- **Эксклюзивное переключение основного адаптера**: выбранный адаптер переводится под управление NetworkManager (`managed yes`), а остальные — в `unmanaged`, чтобы не было конфликтов маршрутизации.
- **Перенос активного соединения (handoff)**: при переключении автоматически отвязывает профиль от старого интерфейса (`connection.interface-name`) и поднимает ту же сеть на новом адаптере.
- **Автопереключение при загрузке и hotplug USB (`systemd` + `udev`)**: запоминает последний выбранный основной адаптер в `main.json` и возвращает интернет на встроенный адаптер при физическом отключении USB-донгла.
- **Защита от конфликтов**: не трогает адаптеры в режимах `monitor` / `AP` и блокирует случайное переключение при активных беспроводных утилитах (с возможностью обойти через `--force`).
- **Скриптовый вывод и автодополнение**: поддержка `--json` в `wifi status` и автодополнение для Fish.

## Что подхватывается автоматически на другом компьютере

Утилита не требует ручной правки кода под конкретное железо и окружение:

- **Wi-Fi адаптеры**: определяются автоматически из `/sys/class/net/*/{wireless,phy80211}` и классифицируются по шине (`pci`/`sdio`/`platform`/`acpi` -> `internal`, `usb` -> `external`). Постоянные MAC-адреса можно задать опционально в конфиге, если нужно переопределить роль.
- **NetworkManager и `iw`**: состояние адаптеров, профили и сканирование идут через `nmcli`, а режим интерфейса (`managed`/`monitor`/`AP`), частота, сигнал и `phy` — через `iw`. При отсутствии `nmcli` выводится понятная ошибка.
- **Уведомления на рабочем столе**: автоматически используется `caelestia shell toaster` (если установлен и активен сокет `quickshell`), иначе стандартный `notify-send` (`libnotify`); если ничего нет — работает тихо без ошибок.
- **Сторонние беспроводные инструменты в `/proc`**: при переключении проверяются запущенные `hostapd`, `create_ap`, `wihotspot`, `wifi-repeater-tui`, `kismet`, `wifite`, `airgeddon`, `airodump-ng`, `aireplay-ng`, `hcxdumptool`, `bettercap`, `wifiphisher`, `mdk4`, `reaver`, `bully` (плюс любые свои процессы через конфиг). При этом если внешний USB-адаптер занят в `monitor`-режиме (например, в `airgeddon`), переключение интернета на встроенный адаптер остаётся доступным.
- **Автодополнение Fish**: `install.sh` сам находит Fish и подключает [completions/wifi.fish](completions/wifi.fish), который динамически подставляет реальные интерфейсы из `/sys/class/net/*/wireless` (например, `wlp3s0`, `wlx...`).
- **USB VID:PID и опциональные имена `wifi0`/`wifi1`**: `install-autohook.sh` при установке сам считывает постоянные MAC-адреса и `idVendor`/`idProduct` подключённого USB Wi-Fi адаптера для точного `udev`-правила (либо ставит универсальное правило для любого USB WLAN).

## Зависимости

- `python3` (3.10+, только стандартная библиотека)
- `NetworkManager` (`nmcli`)
- `iw` (для определения режимов `monitor`/`AP` и детальной телеметрии канала)
- Опционально: `libnotify` (`notify-send`) или `caelestia` для уведомлений; `systemd` + `udev` для автопереключения при hotplug; `fish` для автодополнения.

## Установка

### 1. Базовая установка (TUI + CLI для текущего пользователя)

```bash
git clone https://github.com/tarasovvu7-sudo/wifi-dual-manager.git
cd wifi-dual-manager
./install.sh
```

Скрипт проверит наличие `python3`/`nmcli`, создаст симлинк `~/.local/bin/wifi` и при наличии Fish подключит автодополнение. Удаление: `./install.sh --uninstall`.

### 2. Установка автопереключения по boot/hotplug (опционально, требует root)

```bash
sudo ./install-autohook.sh
```

Что сделает `install-autohook.sh`:
- скопирует скрипты в `/usr/local/lib/wifi-dual-manager` и создаст `/usr/local/bin/wifi`;
- установит `systemd`-юниты `wifi-main-restore.service` и `wifi-main-hotplug@.service`;
- сгенерирует `/etc/udev/rules.d/99-wifi-main-hotplug.rules` (привязанный к найденному USB `VID:PID` или универсальный);
- создаст `/etc/wifi-dual-manager/config.json` (если его ещё нет) и каталог состояния для текущего пользователя.

Дополнительные опции `install-autohook.sh`:
- `--with-link-names` — создать `/etc/systemd/network/10-wifi-internal.link` и `10-wifi-external.link` для закрепления имён `wifi0`/`wifi1` по MAC-адресам найденных адаптеров;
- `--usb-vid <vid> --usb-pid <pid>` — явно указать USB ID для `udev`-правила;
- `--uninstall` — удалить `systemd`-юниты, `udev`-правило, `/usr/local/lib/wifi-dual-manager` и `.link`-файлы.

## Использование

### Команды CLI

```bash
wifi                          # Запустить интерактивный TUI
wifi status                   # Показать состояние всех адаптеров и сохранённый выбор
wifi status --json            # То же самое в формате JSON
wifi main external            # Сделать внешним USB-адаптер основным (встроенный -> unmanaged)
wifi main internal            # Сделать встроенный адаптер основным
wifi wlp3s0 main              # Алиас: сделать указанный интерфейс основным
wifi toggle                   # Переключить основной адаптер туда-обратно
wifi on <адаптер>             # Включить управление NetworkManager на адаптере
wifi off <адаптер>            # Перевести адаптер в unmanaged
wifi main wifi1 --force       # Принудительно переключить, игнорируя блокировки утилит
```

Допустимые алиасы:
- встроенный: `internal`, `int`, `builtin`, `wifi0`, `wlan0`
- внешний USB: `external`, `ext`, `usb`, `wifi1`, `wlan1`
- либо точное системное имя интерфейса (`wlp3s0`, `wlx...` и т.д.).

### Клавиши в TUI

| Клавиша | Действие |
|---|---|
| `↑`/`↓` или `j`/`k` | Выбор адаптера |
| `p` | Сделать выбранный адаптер основным (с сохранением) |
| `f` | Принудительно сделать основным (`--force`) |
| `o` | Переключить `managed` / `unmanaged` в NetworkManager |
| `c` | Сканировать сети и подключиться на выбранном адаптере |
| `d` | Отключить текущее соединение на выбранном адаптере |
| `r` | Обновить список и статус |
| `q` | Выход |

## Конфигурация (опционально)

Все настройки необязательны. Можно разместить JSON-конфиг по пути `/etc/wifi-dual-manager/config.json` или `~/.config/wifi-dual-manager/config.json` (пример — в [config.example.json](config.example.json)):

```json
{
  "internal_mac": "",
  "external_mac": "",
  "state_dir": "",
  "user": "",
  "notify_backend": "auto",
  "extra_global_conflicts": [],
  "extra_monitor_conflicts": []
}
```

- `internal_mac` / `external_mac` — необязательная привязка ролей по постоянному MAC (если автоопределения по шине `pci`/`usb` недостаточно).
- `notify_backend` — `"auto"` (по умолчанию), `"caelestia"`, `"notify-send"` или `"none"`.
- `extra_global_conflicts` / `extra_monitor_conflicts` — дополнительные имена процессов, при запуске которых автопереключение должно ставиться на паузу.

Переменные окружения `WIFI_MGR_CONFIG` и `WIFI_MGR_STATE_DIR` переопределяют пути к конфигу и состоянию.

## Тесты

Юнит-тесты полностью замоканы (не меняют сетевые настройки хоста):

```bash
pytest -v tests/
```

## Лицензия

[MIT](LICENSE)
