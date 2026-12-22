"""What has to be done once in a new GLPI and only its own console can do.

The script is piped into the container that GLPI runs in. Running it again changes nothing but
the service account's password, which it sets to the one the integration uses.
"""

import secrets
from datetime import date
from shlex import quote

from officeit.core.access import DESK_PROFILES
from officeit.core.company import Company

_CONSOLE = "php /var/www/glpi/bin/console --no-interaction"
# Numbers that every GLPI has: its console does not take names.
_ADMIN, _SUPER_ADMIN = 3, 4
_BOSS = next(role for role, profile in DESK_PROFILES.items() if profile == "Super-Admin")
# Everybody knows their passwords.
_DEFAULT_ACCOUNTS = ("glpi", "post-only", "tech", "normal")

_SCRIPT = """\
set -eu
console() {{ {console} "$@"; }}

console config:set enable_api 1
console config:set enable_api_login_credentials 1
console config:set url_base {url}
console config:set language uk_UA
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
    echo 'Перший пароль для {login}: {password}'
    echo 'Його показано один раз. Змініть його після першого входу.'
fi
"""


def console_script(company: Company, today: date, url: str, login: str, password: str) -> str:
    administrators = [
        person.login for person in company.staff_on(today) if company.role_of(person).glpi == _BOSS
    ]
    return _SCRIPT.format(
        console=_CONSOLE,
        url=quote(url),
        login=quote(login),
        password=quote(password),
        service_profile=_ADMIN,
        administrators="".join(
            _ADMINISTRATOR.format(
                login=administrator, password=secrets.token_urlsafe(12), profile=_SUPER_ADMIN
            )
            for administrator in administrators
        ),
        default_accounts=" ".join(_DEFAULT_ACCOUNTS),
    )
