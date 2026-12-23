#!/bin/bash
# Перевіряє робочий комп'ютер з Ubuntu за стандартом компанії, а з --apply і налаштовує його.
#
#   sudo ./set-workstation.sh                  нічого не змінює
#   sudo ./set-workstation.sh --apply [--yes]  --yes: не перепитувати, чи це той комп'ютер
#
# Стандарт лежить поруч, у standard.json: його разом із цим скриптом пакує `officeit desk kit`.
# Код завершення 0, коли все гаразд, і 1, коли ні.
set -euo pipefail

apply=no
yes=no
for option in "$@"; do
    case $option in
        --apply) apply=yes ;;
        --yes) yes=yes ;;
        *) echo "Невідомий параметр: $option" >&2; exit 2 ;;
    esac
done
if [[ $EUID -ne 0 ]]; then
    echo "Запустіть через sudo: інакше видно не все." >&2
    exit 2
fi

export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive
standard=$(dirname "$(readlink --canonicalize "$0")")/standard.json
notes=$(mktemp) # те, що треба записати, бо вдруге його не побачити
work=$(mktemp --directory)
trap 'rm -rf "$notes" "$work"' EXIT

SCREEN=/etc/dconf/db/local.d/50-office
SCREEN_LOCKS=/etc/dconf/db/local.d/locks/50-office
DCONF_PROFILE=/etc/dconf/profile/user
UPDATES=/etc/apt/apt.conf.d/20auto-upgrades
AGENT=/etc/glpi-agent/conf.d/office.cfg

# Їх заповнює стандарт. Програми записано як пакет|адреса|хеш, а налаштування RustDesk як назва|значення.
computer='' person='' login='' release='' lock_after_s='' agent_settings=''
programs=() forbidden=() rustdesk=()
settings=$(python3 - "$standard" <<'PYTHON'
import json
import shlex
import sys

with open(sys.argv[1], encoding="utf-8") as file:
    standard = json.load(file)
values = {
    "computer": standard["computer"],
    "person": standard["person"],
    "login": standard["login"],
    "release": standard["ubuntu"]["release"],
    "lock_after_s": standard["screen_lock_min"] * 60,
    "agent_settings": "\n".join(f"{name} = {value}" for name, value in standard["glpi_agent"].items()),
}
for name, value in values.items():
    print(f"{name}={shlex.quote(str(value))}")
programs = [
    "|".join((program["id"], program.get("url", ""), program.get("sha256", "")))
    for program in standard["ubuntu"]["programs"]
]
print(f"programs=({shlex.join(programs)})")
print(f"forbidden=({shlex.join(standard['forbidden'])})")
rustdesk = ["|".join(option) for option in standard["rustdesk"].items()]
print(f"rustdesk=({shlex.join(rustdesk)})")
PYTHON
)
eval "$settings"

is_installed() {
    [[ $(dpkg-query --show --showformat='${db:Status-Status}' "$1" 2>/dev/null) == installed ]]
}

# Нова Ubuntu в перші години оновлюється сама, і apt тим часом зайнятий. Встановлення вміє на це
# зачекати, а оновлення списків ні.
update_lists() {
    for _ in {1..120}; do
        apt-get update --quiet 2> "$work/apt" && return
        grep --quiet /lists/lock "$work/apt" || break
        sleep 5
    done
    cat "$work/apt" >&2
    return 1
}
install_packages() {
    update_lists
    apt-get -o DPkg::Lock::Timeout=600 install --yes --quiet "$@"
}

# check_... друкує, що не так, або нічого. fix_... виправляє; де її немає, це справа людини.

check_name() {
    local now
    now=$(hostnamectl hostname)
    [[ $now == "$computer" ]] || echo "зараз $now, а має бути $computer"
}
fix_name() { hostnamectl set-hostname "$computer"; }

check_release() {
    local now
    now=$(sed --quiet 's/^VERSION_ID="\(.*\)"$/\1/p' /etc/os-release)
    if dpkg --compare-versions "$now" lt "$release"; then
        echo "$now, треба $release: оновіть через do-release-upgrade"
    fi
}

missing_programs() {
    local program
    for program in "${programs[@]}"; do
        is_installed "${program%%|*}" || echo "$program"
    done
}
check_programs() {
    local missing
    missing=$(missing_programs | cut --delimiter='|' --fields=1 | paste --serial --delimiters=' ')
    [[ -z $missing ]] || echo "бракує: ${missing// /, }"
}
fix_programs() {
    local id url sha256 wanted=() failed=()
    while IFS='|' read -r id url sha256; do
        if [[ -z $url ]]; then
            wanted+=("$id")
        elif curl --fail --silent --show-error --location --output "$work/$id.deb" "$url" \
            && sha256sum --check --status <<< "$sha256  $work/$id.deb"; then
            wanted+=("$work/$id.deb")
        else
            failed+=("$id")
        fi
    done < <(missing_programs)
    chmod 755 "$work" # apt читає файли від імені окремого користувача
    [[ ${#wanted[@]} -eq 0 ]] || install_packages "${wanted[@]}"
    if [[ ${#failed[@]} -gt 0 ]]; then
        echo "не завантажилося або це не той файл: ${failed[*]}" >&2
        return 1
    fi
}

check_forbidden() {
    local name found=()
    for name in "${forbidden[@]}"; do
        if { dpkg-query --show --showformat='${Package}\n'; snap list 2>/dev/null || true; } \
            | grep --ignore-case "^$name" > /dev/null; then
            found+=("$name")
        fi
    done
    [[ ${#found[@]} -eq 0 ]] || echo "вилучіть: ${found[*]}"
}

check_account() { id "$login" &> /dev/null || echo "немає $login"; }
fix_account() {
    local password
    password=$(head --bytes 12 /dev/urandom | base64)
    useradd --create-home --shell /bin/bash --comment "$person" "$login"
    chpasswd <<< "$login:$password"
    chage --lastday 0 "$login" # попросити новий пароль під час першого входу
    echo "Перший пароль для $login: $password" >> "$notes"
}

check_rights() {
    [[ " $(id --name --groups "$login" 2>/dev/null) " != *" sudo "* ]] || echo "$login має права адміністратора"
}
fix_rights() {
    if [[ ${SUDO_USER:-} == "$login" ]]; then
        echo "увійдіть під адміністратором, а не під цим записом" >&2
        return 1
    fi
    gpasswd --delete "$login" sudo
}

check_firewall() {
    [[ $(ufw status 2>/dev/null) == "Status: active"* ]] || echo "вимкнено"
}
fix_firewall() {
    is_installed ufw || install_packages ufw
    ufw --force enable
}

check_updates() {
    if ! is_installed unattended-upgrades \
        || [[ $(apt-config dump --format '%v' APT::Periodic::Unattended-Upgrade) != 1 ]]; then
        echo "автоматичні оновлення вимкнено"
    fi
}
fix_updates() {
    is_installed unattended-upgrades || install_packages unattended-upgrades
    printf 'APT::Periodic::%s "1";\n' Update-Package-Lists Unattended-Upgrade > "$UPDATES"
}

# Діє для всіх, і людина не може його послабити.
screen_settings() {
    printf '[org/gnome/desktop/session]\nidle-delay=uint32 %s\n\n' "$lock_after_s"
    printf '[org/gnome/desktop/screensaver]\nlock-enabled=true\nlock-delay=uint32 0\n'
}
check_screen() {
    if ! cmp --silent "$SCREEN" <(screen_settings) || [[ ! -s $SCREEN_LOCKS ]] \
        || ! grep --quiet --line-regexp "system-db:local" "$DCONF_PROFILE"; then
        echo "не налаштовано, а має бути за $((lock_after_s / 60)) хв"
    fi
}
fix_screen() {
    is_installed dconf-cli || install_packages dconf-cli
    mkdir --parents "$(dirname "$SCREEN_LOCKS")" "$(dirname "$DCONF_PROFILE")"
    screen_settings > "$SCREEN"
    printf '/org/gnome/desktop/%s\n' session/idle-delay screensaver/lock-enabled \
        screensaver/lock-delay > "$SCREEN_LOCKS"
    [[ -s $DCONF_PROFILE ]] || echo "user-db:user" > "$DCONF_PROFILE"
    grep --quiet --line-regexp "system-db:local" "$DCONF_PROFILE" || echo "system-db:local" >> "$DCONF_PROFILE"
    dconf update
}

check_agent() {
    is_installed glpi-agent || { echo "не встановлено"; return; }
    if [[ $(cat "$AGENT" 2>/dev/null) != "$agent_settings" ]]; then
        echo "звітує не туди або не так"
    elif ! systemctl is-active --quiet glpi-agent; then
        echo "не працює"
    fi
}
fix_agent() {
    is_installed glpi-agent || { echo "не встановлено" >&2; return 1; }
    install --mode=600 /dev/null "$AGENT" # там пароль
    echo "$agent_settings" > "$AGENT"
    systemctl enable --quiet glpi-agent
    systemctl restart glpi-agent
}

check_rustdesk() {
    is_installed rustdesk || { echo "не встановлено"; return; }
    local option wrong=()
    for option in "${rustdesk[@]}"; do
        [[ $(rustdesk --option "${option%%|*}") == "${option#*|}" ]] || wrong+=("${option%%|*}")
    done
    [[ ${#wrong[@]} -eq 0 ]] || echo "інші налаштування: ${wrong[*]}"
}
fix_rustdesk() {
    is_installed rustdesk || { echo "не встановлено" >&2; return 1; }
    local option
    for option in "${rustdesk[@]}"; do
        rustdesk --option "${option%%|*}" "${option#*|}"
    done
}

check_encryption() {
    local root layers
    root=$(findmnt --noheadings --output MAJ:MIN / | tr --delete ' ')
    layers=$(lsblk --inverse --noheadings --output TYPE "/dev/block/$root") || return
    grep --quiet --word-regexp crypt <<< "$layers" \
        || echo "диск не зашифровано: це вибирають, коли встановлюють Ubuntu"
}

rules=(
    "name|Назва комп'ютера"
    "release|Версія Ubuntu"
    "programs|Програми"
    "forbidden|Заборонені програми"
    "account|Обліковий запис"
    "rights|Права"
    "firewall|Брандмауер"
    "updates|Оновлення Ubuntu"
    "screen|Блокування екрана"
    "agent|Агент GLPI"
    "rustdesk|RustDesk"
    "encryption|Шифрування диска"
)

echo "Стандарт для $computer, $person"
if [[ $apply == yes && $yes == no ]]; then
    read -r -p "Комп'ютер $(hostnamectl hostname) стане $computer. Продовжити? (так/ні) " answer
    [[ $answer == так ]] || { echo "Нічого не змінено."; exit 2; }
fi

left=0
for rule in "${rules[@]}"; do
    key=${rule%%|*}
    state=гаразд
    problem=$("check_$key" 2>&1) || problem=${problem:-не вдалося перевірити}
    if [[ -n $problem && $apply == yes ]] && declare -F "fix_$key" > /dev/null; then
        # Окремо, бо всередині умови set -e не діє і помилка пройшла б непоміченою.
        set +e
        (set -e; "fix_$key") > "$work/log" 2>&1
        code=$?
        set -e
        if [[ $code -eq 0 ]]; then
            state=зроблено
            problem=$("check_$key" 2>&1) || problem=${problem:-не вдалося перевірити}
        else
            problem=$(tail --lines 1 "$work/log")
        fi
    fi
    if [[ -n $problem ]]; then
        state="НЕ ТАК"
        left=$((left + 1))
    fi
    # printf рахує байти, а не літери, тому відступ робимо самі.
    printf '%s%*s %s%s\n' "$state" $((9 - ${#state})) "" "${rule#*|}" "${problem:+: $problem}"
done

if is_installed rustdesk; then
    echo "RustDesk ID: $(rustdesk --get-id)" >> "$notes"
fi
if [[ -s $notes ]]; then
    printf '\nЗапишіть:\n'
    cat "$notes"
fi
[[ $left -eq 0 ]]
