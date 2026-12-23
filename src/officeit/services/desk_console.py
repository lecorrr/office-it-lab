"""What has to be done once in a new GLPI and cannot be done from outside.

The script is piped into the container that GLPI runs in. Running it again changes nothing but
the passwords of the integration and of the computers' agents, which it sets to the ones in use.
"""

import json
import secrets
from dataclasses import dataclass
from datetime import date
from shlex import quote

from officeit.core.access import DESK_PROFILES
from officeit.core.company import Company, Person

# Numbers that every GLPI has: its console does not take names.
_ADMIN, _SUPER_ADMIN = 3, 4
_BOSS = next(role for role, profile in DESK_PROFILES.items() if profile == "Super-Admin")
# Everybody knows their passwords.
_DEFAULT_ACCOUNTS = ("glpi", "post-only", "tech", "normal")
AGENT_LOGIN = "agent"

_SCRIPT = """\
set -eu
console() {{ php /var/www/glpi/bin/console --no-interaction "$@"; }}
# For what the console has no command: GLPI's own code, with everything it needs loaded.
glpi() {{
    code="require '/var/www/glpi/vendor/autoload.php'; (new Glpi\\\\Kernel\\\\Kernel())->boot(); $1"
    shift
    php -r "$code" "$@"
}}

console config:set enable_api 1
console config:set enable_api_login_credentials 1
console config:set url_base {url}
console config:set language uk_UA
# A new GLPI shows invented numbers on its dashboards.
console config:set is_demo_dashboards 0
# The computers' agents report with a password, which is stored encrypted.
glpi 'Config::setConfigurationValues("inventory", ["enabled_inventory" => 1,
    "auth_required" => "basic_auth", "basic_auth_login" => $argv[1],
    "basic_auth_password" => (new GLPIKey())->encrypt($argv[2])]);' {agent_login} {agent_password}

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
    glpi '$DB->update("glpi_users", json_decode($argv[2], true), ["name" => $argv[1]]);' \\
        {login} {about}
    echo 'Перший пароль для {login}: {password}'
    echo 'Його показано один раз. Змініть його після першого входу.'
fi
"""


@dataclass(frozen=True)
class DeskSecrets:
    login: str  # the integration's own account
    password: str
    agent_password: str


def console_script(company: Company, today: date, url: str, access: DeskSecrets) -> str:
    administrators = [
        person for person in company.staff_on(today) if company.role_of(person).glpi == _BOSS
    ]
    return _SCRIPT.format(
        url=quote(url),
        login=quote(access.login),
        password=quote(access.password),
        service_profile=_ADMIN,
        agent_login=AGENT_LOGIN,
        agent_password=quote(access.agent_password),
        administrators="".join(map(_administrator, administrators)),
        default_accounts=" ".join(_DEFAULT_ACCOUNTS),
    )


def _administrator(person: Person) -> str:
    first, _, last = person.name.partition(" ")
    about = {"profiles_id": _SUPER_ADMIN, "firstname": first, "realname": last}
    if person.mobile:
        about["mobile"] = person.mobile
    return _ADMINISTRATOR.format(
        login=person.login,
        password=secrets.token_urlsafe(12),
        profile=_SUPER_ADMIN,
        about=quote(json.dumps(about, ensure_ascii=False)),
    )
