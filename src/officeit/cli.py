"""The administrator's command line."""

import getpass
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated

import typer
import uvicorn

from officeit import __version__, demo
from officeit.adapters.asterisk import OfficeMode
from officeit.company import load_company
from officeit.core.access import Finding, Step
from officeit.core.crm import setup_guide
from officeit.errors import ConfigError, OfficeItError
from officeit.fakes.hooks import http_hook
from officeit.fakes.ring import Attempt, ring
from officeit.fakes.sip import Phone
from officeit.fakes.world import World
from officeit.services.status import describe
from officeit.settings import load_settings
from officeit.web.app import create_app
from officeit.wiring import Office, set_up_logging, utc_now

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False)
people = typer.Typer(no_args_is_help=True, help="Joiners, leavers and access rights.")
crm = typer.Typer(no_args_is_help=True, help="NetHunt: setup, data quality, backups.")
phones = typer.Typer(no_args_is_help=True, help="The office PBX.")
money = typer.Typer(no_args_is_help=True, help="Payments between Finmap and NetHunt.")
tasks = typer.Typer(no_args_is_help=True, help="What only a person can do.")
for name, group in {
    "people": people, "crm": crm, "phones": phones, "money": money, "tasks": tasks,
}.items():  # fmt: skip
    app.add_typer(group, name=name)

Day = Annotated[
    datetime | None, typer.Option("--on", formats=["%Y-%m-%d"], help="As if it were this day.")
]


@contextmanager
def _office() -> Iterator[Office]:
    office = Office(load_settings())
    try:
        yield office
    finally:
        office.close()


def _day(office: Office, on: datetime | None) -> date:
    return on.date() if on else office.today


@people.command("plan")
def people_plan(on: Day = None) -> None:
    """Show what has to change, and change nothing."""
    with _office() as office:
        _print_steps(office, office.people.plan(_day(office, on)))


@people.command("apply")
def people_apply(
    max_closures: Annotated[
        int | None, typer.Option(help="Allow closing this many people in one run.")
    ] = None,
) -> None:
    """Bring everyone's access in line with people.yaml and access.yaml."""
    with _office() as office:
        applied = office.people.apply(office.today, getpass.getuser(), max_closures)
        _print_steps(office, tuple(applied.steps))
        for login, password in applied.passwords.items():
            email = office.company.access.email(login)
            print(f"\nПерший пароль для {email}: {password}")
            print("Його показано один раз. Google попросить змінити його під час першого входу.")


@people.command("review")
def people_review() -> None:
    """Who has access they should not have, or a weakly protected account."""
    with _office() as office:
        findings = office.people.review(office.today)
        _print_findings(findings)
        raise typer.Exit(code=1 if findings else 0)


@crm.command("check")
def crm_check() -> None:
    """Compare the live workspace with nethunt.yaml. Exit code 1 when an integration is broken."""
    with _office() as office:
        drift = office.crm.check()
        for item in drift:
            where = f"{item.folder} / {item.field}" if item.field else item.folder
            print(f"{'ПОМИЛКА' if item.breaks else 'увага  '}  {where}: {item.text}")
        if not drift:
            print("Налаштування NetHunt збігаються з nethunt.yaml")
        raise typer.Exit(code=1 if any(item.breaks for item in drift) else 0)


@crm.command("guide")
def crm_guide(out: Annotated[Path | None, typer.Option(help="Write to this file.")] = None) -> None:
    """Print how to set the workspace up by hand, in Ukrainian."""
    text = setup_guide(load_company(load_settings().company_dir).crm)
    if out is None:
        print(text, end="")
    else:
        out.write_text(text, encoding="utf-8")


@crm.command("refresh")
def crm_refresh() -> None:
    """Copy the CRM now instead of waiting for the morning."""
    with _office() as office:
        for folder, count in office.crm.refresh().items():
            print(f"{office.company.crm.folders[folder].name}: {count}")


@crm.command("audit")
def crm_audit() -> None:
    """List duplicates, gaps, forgotten deals and records without an owner."""
    with _office() as office:
        issues = office.crm.audit(office.today)
        for issue in issues:
            folder = office.company.crm.folders[issue.folder].name
            print(f"{issue.problem}: {folder} / {issue.title}: {issue.text}")
        print(f"Усього: {len(issues)}")


@crm.command("backup")
def crm_backup() -> None:
    """Save the database and a readable copy of the CRM."""
    with _office() as office:
        office.crm.refresh()
        print(office.back_up())


@phones.command("list")
def phones_list() -> None:
    """Show every extension and whether its phone is switched on."""
    with _office() as office:
        for extension, online in sorted(office.pbx.online().items()):
            name = office.company.person(office.pbx.extensions()[extension]).name
            print(f"{extension}  {'на зв’язку' if online else 'вимкнений '}  {name}")


@phones.command("password")
def phones_password(extension: str) -> None:
    """Show the SIP password to type into a phone."""
    with _office() as office:
        print(office.pbx.password(extension))


@phones.command("deploy")
def phones_deploy() -> None:
    """Write the PBX's configuration again and reload it."""
    with _office() as office:
        office.pbx.deploy(office.company, office.company.staff_on(office.today))
        print(f"Внутрішніх номерів: {len(office.pbx.extensions())}")


@phones.command("mode")
def phones_mode(mode: OfficeMode) -> None:
    """Open or close the office line by hand, for a power cut or an air raid; auto undoes it."""
    with _office() as office:
        office.pbx.set_mode(mode)
        office.store.access.record(getpass.getuser(), "режим телефонії", mode.value, office.now())
        print(f"Режим телефонії: {mode.value}")


@phones.command("ring")
def phones_ring(
    client: str,
    press: Annotated[str, typer.Option(help="Keys the client presses in the menu.")] = "",
    talk: Annotated[int, typer.Option(help="Seconds to talk for.")] = 5,
    answer: Annotated[
        str, typer.Option(help="An extension to answer from, when no real phone is on.")
    ] = "",
) -> None:
    """Call the office as this client, through the stand-in provider. For trying things out."""
    with _office() as office:
        settings = office.settings
        if not ip_address(settings.trunk_host).is_loopback:
            raise ConfigError("OFFICEIT_TRUNK_HOST is a real provider; phone the office instead")
        attempt = Attempt(
            office.company.telephony.main_number,
            client,
            press=press,
            talk_s=talk,
            answer=(answer, office.pbx.password(answer)) if answer else None,
        )
        server = (settings.sip_host, settings.sip_port)
        reached = ring(server, settings.trunk_host, attempt, print)
    raise typer.Exit(code=0 if reached else 1)


@money.command("review")
def money_review() -> None:
    """List payments that a person has to assign to a deal."""
    with _office() as office:
        for item in office.money.unmatched():
            payment = item.payment
            print(f"{payment.id}  {payment.on:%d.%m.%Y}  {payment.amount} грн  {item.reason}")


@money.command("assign")
def money_assign(payment: str, deal: str) -> None:
    """Say which deal a payment belongs to."""
    with _office() as office:
        updated = office.money.assign(payment, deal, getpass.getuser())
        print(f"«{updated.title}»: сплачено {updated.paid} грн, лишилося {updated.outstanding} грн")


@money.command("reconcile")
def money_reconcile() -> None:
    """Compare Finmap with the CRM now instead of waiting for the morning."""
    with _office() as office:
        print(f"Виправлено: {office.money.reconcile(office.today)}")


@tasks.command("list")
def tasks_list() -> None:
    with _office() as office:
        for task in office.store.access.tasks():
            print(f"№{task.id}  {task.title}")


@tasks.command("done")
def tasks_done(number: int) -> None:
    """Confirm that a task is carried out."""
    with _office() as office:
        task = office.store.access.close_task(number, getpass.getuser(), office.now())
        print(f"Виконано: {task.title}")


@app.command()
def status() -> None:
    """Today's calls, open tasks, overdue invoices and the state of the integration."""
    with _office() as office:
        print(describe(office.status()))


@app.command()
def log(limit: int = 50) -> None:
    """Who changed whose access, and when. Newest first."""
    with _office() as office:
        for at, actor, action, target in office.store.access.history(limit):
            print(f"{at.astimezone(office.zone):%d.%m.%Y %H:%M}  {actor}  {target}: {action}")


@app.command()
def retry() -> None:
    """Try again everything the integration has given up on."""
    with _office() as office:
        print(f"Повернуто в чергу: {office.store.jobs.retry_failed(office.now())}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8830) -> None:
    """Receive webhooks and do the background work."""
    set_up_logging()
    with _office() as office:
        # Addresses carry tokens, so they stay out of the access log.
        uvicorn.run(create_app(office), host=host, port=port, access_log=False)


@app.command()
def fakes(host: str = "127.0.0.1", port: int = 8831, hooks: str = "") -> None:
    """Run the stand-ins for NetHunt, Finmap, Google, Telegram and the telephony provider."""
    set_up_logging()
    settings = load_settings()
    world = World(load_company(settings.company_dir), utc_now)
    world.populate()
    if hooks:
        hook = http_hook(hooks, settings.secret("hook_token"))
        world.nethunt.hook = world.finmap.hook = hook
    provider = Phone(
        (settings.sip_host, settings.sip_port),
        host=settings.trunk_host,
        port=settings.trunk_port,
        answer_after_s=2,
        hang_up_after_s=20,
    )
    try:
        uvicorn.run(world.app(), host=host, port=port, access_log=False)
    finally:
        provider.close()


@app.command("n8n-credentials")
def n8n_credentials() -> None:
    """Print the credentials that the n8n workflows use, for n8n's import command."""
    settings = load_settings()
    nethunt = {
        "email": settings.nethunt_email,
        "apiKey": settings.secret("nethunt_api_key"),
        "baseUrl": settings.nethunt_url,
    }
    lead = {"name": "X-Lead-Token", "value": settings.secret("lead_token")}
    form = "Токен форми на сайті"
    credentials = [
        {"id": "NetHuntCredent01", "name": "NetHunt", "type": "netHuntApi", "data": nethunt},
        {"id": "LeadFormToken001", "name": form, "type": "httpHeaderAuth", "data": lead},
    ]
    print(json.dumps(credentials, ensure_ascii=False))


@app.command("demo")
def play_demo() -> None:
    """Play one working day of the invented company. Needs no accounts and changes nothing."""
    demo.run(load_company(load_settings().company_dir), print)


@app.command()
def version() -> None:
    print(__version__)


def _print_steps(office: Office, steps: tuple[Step, ...]) -> None:
    if not steps:
        print("Доступи відповідають ролям, змін не потрібно")
    for login in dict.fromkeys(step.login for step in steps):
        print(f"{office.company.person(login).name} ({login})")
        for step in steps:
            if step.login == login:
                print(f"  - {step}")


def _print_findings(findings: tuple[Finding, ...]) -> None:
    for finding in findings:
        print(f"[{finding.severity}] {finding.login}: {finding.text}")
    if not findings:
        print("Зауважень немає")


def main() -> None:
    try:
        app()
    except OfficeItError as error:
        print(f"officeit: {error}", file=sys.stderr)
        raise SystemExit(2) from error
