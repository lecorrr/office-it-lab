#!/bin/bash
# Sets this computer up with a kit, breaks it and repairs it.
# Only for an Ubuntu that nobody needs afterwards, such as the pipeline's: it changes the name of
# the computer, its users and its firewall.
#
#   sudo tests/workstations/ubuntu.sh FOLDER_OF_THE_KIT
set -euo pipefail

setup=$1/set-workstation.sh
login=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["login"])' "$1/standard.json")
said=$(mktemp)

# Run the script and compare what it is unhappy about with what we expect.
expect() {
    local wanted=$1
    shift
    "$setup" "$@" | tee "$said" || true
    local found
    found=$(sed --quiet 's/^НЕ ТАК *\([^:]*\).*/\1/p' "$said" | paste --serial --delimiters=',')
    if [[ $found != "$wanted" ]]; then
        echo "expected trouble with: $wanted" >&2
        echo "found trouble with:    $found" >&2
        exit 1
    fi
}

echo "== Set up"
# The disk cannot be encrypted afterwards, and this one is not.
expect "Шифрування диска" --apply --yes
grep --quiet "^Перший пароль для $login: " "$said"
grep --quiet "^RustDesk ID: [0-9]" "$said"

echo "== Look again"
expect "Шифрування диска"

echo "== Break it"
usermod --append --groups sudo "$login"
ufw disable
apt-get remove --yes --quiet 7zip > /dev/null
echo "server = http://elsewhere.example" > /etc/glpi-agent/conf.d/office.cfg
rustdesk --option approve-mode password
expect "Програми,Права,Брандмауер,Агент GLPI,RustDesk,Шифрування диска"

echo "== Repair it while Ubuntu is busy updating itself"
python3 - <<'PYTHON' &
import fcntl
import time

locks = [open(f"/var/lib/{name}", "a") for name in ("dpkg/lock-frontend", "apt/lists/lock")]
for lock in locks:
    fcntl.lockf(lock, fcntl.LOCK_EX)
time.sleep(20)
PYTHON
sleep 1
expect "Шифрування диска" --apply --yes
echo "The Ubuntu kit works."
