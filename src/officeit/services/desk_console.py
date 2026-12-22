"""What has to be done once in a new GLPI and only its own console can do.

The script is piped into the container that GLPI runs in. Running it again changes nothing but
the service account's password, which it sets to the one the integration uses.
"""

import secrets
from datetime import date
from shlex import quote

from officeit.core.access import DESK_PROFILES
from officeit.core.company import Company, Person

_CONSOLE = "php /var/www/glpi/bin/console --no-interaction"
# Numbers that every GLPI has: its console does not take names.
_ADMIN, _SUPER_ADMIN = 3, 4
_BOSS = next(role for role, profile in DESK_PROFILES.items() if profile == "Super-Admin")
# Everybody knows their passwords.
_DEFAULT_ACCOUNTS = ("glpi", "post-only", "tech", "normal")

_SCRIPT = """\
set -eu
console() {{ {console} "$@"; }}
sql() {{
    MYSQL_PWD=$GLPI_DB_PASSWORD mysql --default-character-set=utf8mb4 \
        --host="$GLPI_DB_HOST" --port="$GLPI_DB_PORT" --user="$GLPI_DB_USER" "$GLPI_DB_NAME"
}}

console config:set enable_api 1
console config:set enable_api_login_credentials 1
console config:set url_base {url}
console config:set language uk_UA
# A new GLPI shows invented numbers on its dashboards.
console config:set is_demo_dashboards 0
console config:set --context=inventory enabled_inventory 1

if console user:create {login} --password={password}; then
    console user:grant {login} --profile={service_profile} --entity=0 --recursive
else
    # GLPI refuses to set the password that is set already.
    console user:reset_password {login} --password={password} >/dev/null 2>&1 || true
fi
{administrators}
# GLPI keeps its last administrator, so these come after the company's own.
for account in {default_accounts}; do
    console user:disable "$account"
done
"""
_ADMINISTRATOR = """\
if console user:create {login} --password={password}; then
    console user:grant {login} --profile={profile} --entity=0 --recursive
    # The console cannot tell who they are. Without the profile they would land among those who
    # only ask for help, each time they sign in.
    sql <<'SQL'
UPDATE glpi_users SET profiles_id = {profile}, firstname = {first}, realname = {last},
    mobile = {mobile} WHERE name = {name};
SQL
    echo 'Перший пароль для {login}: {password}'
    echo 'Його показано один раз. Змініть його після першого входу.'
fi
"""


def console_script(company: Company, today: date, url: str, login: str, password: str) -> str:
    administrators = [
        person for person in company.staff_on(today) if company.role_of(person).glpi == _BOSS
    ]
    return _SCRIPT.format(
        console=_CONSOLE,
        url=quote(url),
        login=quote(login),
        password=quote(password),
        service_profile=_ADMIN,
        administrators="".join(map(_administrator, administrators)),
        default_accounts=" ".join(_DEFAULT_ACCOUNTS),
    )


def _administrator(person: Person) -> str:
    first, _, last = person.name.partition(" ")
    return _ADMINISTRATOR.format(
        login=person.login,
        password=secrets.token_urlsafe(12),
        profile=_SUPER_ADMIN,
        name=_text(person.login),
        first=_text(first),
        last=_text(last),
        mobile=_text(person.mobile or ""),
    )


def _text(value: str) -> str:
    """A value in SQL. Many Ukrainian names have an apostrophe in them."""
    escaped = value.replace("\\", "\\\\").replace("'", "''")
    return f"'{escaped}'"
