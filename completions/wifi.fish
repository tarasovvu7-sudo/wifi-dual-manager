# Fish completions for `wifi` (wifi-dual-manager)

complete -c wifi -e

function __wifi_detected_ifaces
    for dev in /sys/class/net/*/wireless
        if test -d "$dev"
            basename (dirname "$dev")
        end
    end
end

set -l __wifi_subcmds main toggle status on off
set -l __wifi_adapters wifi0 wifi1 wlan0 wlan1 internal external

# Top-level subcommands and adapter-first alias (`wifi wifi1 main`)
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a main -d "Сделать адаптер основным"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a toggle -d "Переключить основной адаптер"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a status -d "Показать состояние адаптеров"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a on -d "Включить управление NM на адаптере"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a off -d "Отключить адаптер (unmanaged)"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a "(__wifi_detected_ifaces)" -d "Обнаруженный Wi-Fi интерфейс"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a wifi0 -d "Встроенный адаптер (алиас)"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a wifi1 -d "Выносной USB-адаптер (алиас)"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a wlan0 -d "Встроенный адаптер (алиас)"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a wlan1 -d "Выносной USB-адаптер (алиас)"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a internal -d "Встроенный адаптер"
complete -c wifi -n "not __fish_seen_subcommand_from $__wifi_subcmds $__wifi_adapters (__wifi_detected_ifaces)" -f -a external -d "Выносной USB-адаптер"

# Adapter targets after `main`, `on`, `off`
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a "(__wifi_detected_ifaces)" -d "Обнаруженный Wi-Fi интерфейс"
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a wifi0 -d "Встроенный адаптер"
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a wifi1 -d "Выносной USB-адаптер"
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a wlan0 -d "Встроенный адаптер"
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a wlan1 -d "Выносной USB-адаптер"
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a internal -d "Встроенный адаптер"
complete -c wifi -n "__fish_seen_subcommand_from main on off; and not __fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces)" -f -a external -d "Выносной адаптер"

# `main` after adapter (`wifi wlan1 main`)
complete -c wifi -n "__fish_seen_subcommand_from $__wifi_adapters (__wifi_detected_ifaces); and not __fish_seen_subcommand_from $__wifi_subcmds" -f -a main -d "Сделать этот адаптер основным"

# Flags
complete -c wifi -s h -l help -f -d "Показать справку"
complete -c wifi -n "__fish_seen_subcommand_from main toggle on $__wifi_adapters (__wifi_detected_ifaces)" -s f -l force -f -d "Игнорировать блокировки monitor/AP/утилит"
complete -c wifi -n "__fish_seen_subcommand_from status" -l json -f -d "Вывод статуса в JSON"
complete -c wifi -n "__fish_seen_subcommand_from main" -l notify -f -d "Показать системное уведомление"
complete -c wifi -n "__fish_seen_subcommand_from toggle" -l no-notify -f -d "Не показывать системное уведомление"
complete -c wifi -l lang -x -a "en ru" -d "Язык интерфейса (en | ru)"
