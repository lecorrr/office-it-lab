#!/usr/bin/env bash
# Uses the running stack (make up) the way people do, and checks what comes of it.
set -euo pipefail

officeit() { docker compose exec -T app officeit "$@"; }

fail() {
  echo "FAILED: $1" >&2
  exit 1
}

nethunt() {
  # shellcheck disable=SC1091
  (set -a && . ./.env && curl --fail --silent --show-error \
    --header "Authorization: Bearer $OFFICEIT_NETHUNT_API_KEY" "$OFFICEIT_NETHUNT_URL$1")
}

echo "== access is applied, and applying it again changes nothing but manual tasks"
plan=$(officeit people plan)
echo "$plan"
if awk '/^  - / && !/вручну/ { found = 1 } END { exit !found }' <<<"$plan"; then
  fail "the plan is not empty"
fi

echo "== the PBX has the phones"
# Not piped into grep: it stops at the first match, and the program fails on the closed pipe.
phones=$(officeit phones list)
grep --quiet '^202' <<<"$phones" || fail "extension 202 is missing"

echo "== a client the CRM knows reaches their own manager"
officeit phones mode open
officeit phones ring +380670001101 --answer 202 --talk 3

echo "== a new client chooses logistics in the menu"
officeit phones ring +380501112233 --press 2 --answer 302 --talk 3

echo "== nobody answers the third call"
if officeit phones ring +380670001102; then echo "(the caller heard that we will call back)"; fi

echo "== all three calls are in the CRM"
contacts=$(nethunt /folders | jq --raw-output '.[] | select(.name == "Контакти") | .id')
for _ in $(seq 30); do
  logs=$(nethunt "/folders/$contacts/timeline?types=call" | jq .events)
  [ "$(jq length <<<"$logs")" -ge 3 ] && break
  sleep 1
done
jq --raw-output '.[].text' <<<"$logs"
jq --exit-status 'map(.text) | (any(startswith("Вхідний") and contains("Тарас Мельник (202)")))
  and (any(startswith("Вхідний") and contains("Павло Гриценко (302)")))
  and (any(startswith("Пропущений")))' <<<"$logs" >/dev/null || fail "a call is missing"

echo "== the recording opens from its link, and from no other"
link=$(jq --raw-output '[.[].text | capture("Запис: (?<url>[^ ]+)").url][0]' <<<"$logs")
curl --fail --silent --show-error --output /tmp/recording.wav "$link"
[ "$(stat --format %s /tmp/recording.wav)" -gt 16000 ] || fail "the recording is empty"
status=$(curl --silent --output /dev/null --write-out '%{http_code}' "${link%?}x")
[ "$status" = 404 ] || fail "a wrong link answered $status"

echo "== the state of things"
officeit status
echo "PASSED"
