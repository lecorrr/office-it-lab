#!/usr/bin/env bash
# Asks the help desk of the running stack (make desk) for help the way an employee does, and
# answers in GLPI the way a technician does.
set -euo pipefail

officeit() { docker compose exec -T app officeit "$@"; }

fail() {
  echo "FAILED: $1" >&2
  officeit desk chat "$person" >&2
  exit 1
}

# Wait until the bot has said something with these words, and show it.
hear() {
  local said
  for _ in $(seq 40); do
    said=$(officeit desk chat "$person" | awk '/^[^ ]+:$/ { text = "" } { text = text $0 "\n" } END { printf "%s", text }')
    if [[ $said == бот:*"$1"* ]]; then
      echo "$said"
      return
    fi
    sleep 1
  done
  fail "the bot has not said: $1"
}

glpi=$(sed --quiet 's/^OFFICEIT_GLPI_URL=//p' .env)/apirest.php
person=iryna.savchuk
technician=andrii.kravets
password=$(openssl rand -hex 12)
docker compose --profile desk exec -T glpi php bin/console --no-interaction \
  user:reset_password "$technician" --password="$password" >/dev/null

# The technician's own session, with the rights that `make desk` gave them.
session=$(curl --fail --silent --show-error --user "$technician:$password" "$glpi/initSession" \
  | jq --raw-output .session_token)
as_technician() {
  local method=$1 path=$2
  curl --fail --silent --show-error --request "$method" --header "Session-Token: $session" \
    --json "${3:-}" "$glpi/$path"
}
as_technician POST changeActiveProfile '{"profiles_id": 4}' >/dev/null

echo "== somebody writes to the bot for the first time"
officeit desk write "$person" "Не друкує принтер на складі"
hear "поділіться своїм"
officeit desk write "$person" --share-number
hear "Тема: Друк і сканування."
ticket=$(officeit desk chat "$person" | sed --quiet 's/.*Звернення №\([0-9]*\) прийнято.*/\1/p' | tail -1)

echo "== ticket $ticket is in GLPI, with its deadlines and the card about the person"
found=$(curl --fail --silent --show-error --header "Session-Token: $session" "$glpi/Ticket/$ticket")
jq '{name, content, date, time_to_own, time_to_resolve}' <<<"$found"
jq --exit-status '.time_to_own != null and .time_to_resolve != null and .takeintoaccountdate == null' \
  <<<"$found" >/dev/null || fail "the ticket has no deadlines, or counts as answered"
card=$(curl --fail --silent --show-error --header "Session-Token: $session" "$glpi/Ticket/$ticket/ITILFollowup")
jq --exit-status 'any(.is_private == 1 and (.content | contains("Ірина Савчук")))' <<<"$card" >/dev/null \
  || fail "there is no card"

echo "== the technician asks, and solves it"
note() { jq --null-input --arg text "$1" --argjson ticket "$ticket" \
  '{input: {itemtype: "Ticket", items_id: $ticket, content: $text}}'; }
as_technician POST ITILFollowup "$(note '<p>Який саме принтер?</p>')" >/dev/null
hear "Андрій Кравець:"
as_technician POST ITILSolution "$(note '<p>Замінили картридж.</p>')" >/dev/null
hear "Усе працює?"

echo "== it works"
officeit desk write "$person" --press "Працює"
hear "Звернення №$ticket закрито."
status=$(curl --fail --silent --show-error --header "Session-Token: $session" "$glpi/Ticket/$ticket" | jq .status)
[ "$status" = 6 ] || fail "the status in GLPI is $status"

echo "== a second start changes nothing"
plan=$(officeit desk plan)
echo "$plan"
[ "$plan" = "GLPI налаштовано, змін не потрібно" ] || fail "the plan is not empty"
officeit desk report
echo "PASSED"
