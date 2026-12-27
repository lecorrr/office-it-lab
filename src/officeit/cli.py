"""The administrator's command line."""

import getpass
import json
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from textwrap import indent
from typing import Annotated
from urllib.parse import urlsplit

import httpx
import typer
import uvicorn

from officeit import __version__, demo
from officeit.adapters.asterisk import OfficeMode
from officeit.adapters.http import BRISK, PATIENT, Api, Pace
from officeit.company import load_company
from officeit.core.access import Finding, Step
from officeit.core.crm import describe_step, setup_guide
from officeit.core.sorting import PROMPT
from officeit.errors import ConfigError, OfficeItError
from officeit.fakes.agents import LAPTOPS, report
from officeit.fakes.hooks import http_hook
from officeit.fakes.ring import Attempt, ring
from officeit.fakes.sip import Phone
from officeit.fakes.world import World
from officeit.services.desk_console import DeskSecrets, console_script
from officeit.services.desk_report import describe_tickets
from officeit.services.kit import pack, standard
from officeit.services.sorting import Sorter, describe_scores, load_cases, measure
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
desk = typer.Typer(no_args_is_help=True, help="The help desk: GLPI, the bot and the computers.")
for name, group in {
    "people": people, "crm": crm, "phones": phones, "money": money, "tasks": tasks, "desk": desk,
}.items():  # fmt: skip
    app.add_typer(group, name=name)

_COMPLETE_CRM = "У NetHunt є все з nethunt.yaml, створювати нічого"

Day = Annotated[
    datetime | None, typer.Option("--on", formats=["%Y-%m-%d"], help="As if it were this day.")
]


@contextmanager
def _office(pace: Pace = PATIENT) -> Iterator[Office]:
    office = Office(load_settings(), pace=pace)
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


@crm.command("plan")
def crm_plan() -> None:
    """Show which folders, fields and options NetHunt lacks, and create nothing."""
    with _office() as office:
        steps = office.crm.plan()
        for step in steps:
            print(describe_step(office.company.crm, step))
        if not steps:
            print(_COMPLETE_CRM)


@crm.command("apply")
def crm_apply() -> None:
    """Create the folders, fields and options that NetHunt lacks, and change nothing else there.

    Exit code 1 when NetHunt refused something.
    """
    with _office() as office:
        done = office.crm.apply()
        for step, refusal in done:
            print(describe_step(office.company.crm, step))
            if refusal:
                print(f"  ВІДМОВА: {refusal}")
        if not done:
            print(_COMPLETE_CRM)
        raise typer.Exit(code=1 if any(refusal for _, refusal in done) else 0)


@crm.command("folders")
def crm_folders() -> None:
    """List the folders with their ids, which n8n and Make ask for."""
    with _office() as office:
        for name, folder_id in office.crm.folder_ids().items():
            print(f"{folder_id}  {name}")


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


@money.command("setup")
def money_setup() -> None:
    """Create the income categories that Finmap lacks. Exit code 1 when the account is missing."""
    with _office() as office:
        for label in office.money.set_up():
            print(f"створити категорію доходів «{label}»")
        if not office.money.has_account():
            account = office.company.finance.account
            print(f"рахунку «{account}» немає: його створюють у Finmap, API цього не вміє")
            raise typer.Exit(code=1)
        print("У Finmap є рахунок і категорії з finance.yaml")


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


@desk.command("bootstrap")
def desk_bootstrap() -> None:
    """Print the script that prepares a new GLPI; `make desk` pipes it into GLPI's container."""
    with _office() as office:
        settings = office.settings
        access = DeskSecrets(
            settings.glpi_login,
            settings.secret("glpi_password"),
            settings.secret("glpi_agent_password"),
        )
        script = console_script(office.company, office.today, settings.glpi_url, access)
        print(script, end="")


@desk.command("plan")
def desk_plan() -> None:
    """Show how GLPI differs from support.yaml, telephony.yaml and the articles."""
    with _office() as office:
        _print_changes(office.desk_setup.plan())


@desk.command("apply")
def desk_apply() -> None:
    """Put the working hours, deadlines, topics and articles into GLPI."""
    with _office() as office:
        office.check_desk()
        _print_changes(office.desk_setup.apply())


@desk.command("computers")
def desk_computers() -> None:
    """Compare every computer with workstations.yaml. Exit code 1 when something is wrong."""
    with _office() as office:
        reviewed = office.computers.review()
        for computer, problems in reviewed:
            print(f"{office.computers.label(computer)}: {'; '.join(problems) or 'усе гаразд'}")
        raise typer.Exit(code=1 if any(problems for _, problems in reviewed) else 0)


@desk.command("kit")
def desk_kit(
    computer: str,
    login: str,
    out: Annotated[Path | None, typer.Option(help="Write to this file.")] = None,
) -> None:
    """Pack what is needed to set up this computer for this person, on Windows or Ubuntu."""
    settings = load_settings()
    company = load_company(settings.company_dir)
    target = out or Path(f"{computer}.zip")
    agent_password = settings.glpi_agent_password.get_secret_value()
    pack(standard(company, computer, company.person(login), agent_password), company, target)
    print(target)


@desk.command("laptops")
def desk_laptops() -> None:
    """Report the invented company's laptops to GLPI as their agents would. For trying it out."""
    settings = load_settings()
    if urlsplit(settings.glpi_url).hostname != "127.0.0.1":
        raise ConfigError("OFFICEIT_GLPI_URL is not on this machine; install the agent instead")
    for laptop in LAPTOPS:
        report(settings.glpi_url, laptop, settings.secret("glpi_agent_password"))
        print(f"{laptop.name}: {laptop.login}")


@desk.command("report")
def desk_report(days: int = 7) -> None:
    """How many requests there were, what about, and how many were dealt with in time."""
    with _office() as office:
        until = office.now()
        tickets = office.store.desk.opened_between(until - timedelta(days=days), until)
        print(describe_tickets(tickets, until))


@desk.command("eval")
def desk_eval(
    requests: Annotated[Path, typer.Option(help="Requests under their right topics.")] = Path(
        "evals/requests.yaml"
    ),
) -> None:
    """Measure how often requests get the right topic: from their words, and from the model."""
    with _office() as office:
        support = office.company.support
        cases = load_cases(requests, support)
        scores = [measure("words", support.topic_for, cases)]
        model = office.patient_model
        if model is None:
            print("There is no model to compare with. For one in Ollama on this machine:")
            print("OFFICEIT_OLLAMA_URL=http://127.0.0.1:11434 make eval")
        else:
            print(f"{model.model} is {model.build()}. Loading it")
            began = time.perf_counter()
            model.load()
            print(f"It took {time.perf_counter() - began:.0f} s. Now {len(cases)} requests")
            name = f"{model.model}, prompt {PROMPT}"
            scores.append(measure(name, Sorter(support, model).ask, cases))
        print(describe_scores(scores))


@desk.command("write")
def desk_write(
    login: str,
    text: Annotated[str, typer.Argument()] = "",
    press: Annotated[str, typer.Option(help="Press the button that says this.")] = "",
    share_number: Annotated[
        bool, typer.Option(help="Press the button that tells who I am.")
    ] = False,
) -> None:
    """Write to the bot as this employee, through the stand-in for Telegram."""
    body = {"press": press} if press else {"share_number": True} if share_number else {"text": text}
    if body == {"text": ""}:
        raise typer.BadParameter("nothing to say: give a text, --press or --share-number")
    with closing(_telegram_stand_in()) as telegram:
        telegram.write("POST", f"/{login}", body)


@desk.command("chat")
def desk_chat(login: str) -> None:
    """Show what this employee and the bot have said, on the stand-in for Telegram."""
    with closing(_telegram_stand_in()) as telegram:
        messages = telegram.get(f"/{login}")
    for message in messages:
        print(f"{'бот' if message['bot'] else login}:")
        print(indent(message["text"], "    "))
        if message["buttons"]:
            print(f"    [{'] ['.join(message['buttons'])}]")


def _telegram_stand_in() -> Api:
    url = load_settings().telegram_url
    if urlsplit(url).hostname != "127.0.0.1":
        raise ConfigError("OFFICEIT_TELEGRAM_URL is the real Telegram; write to the bot there")
    return Api("the stand-in for Telegram", httpx.Client(base_url=f"{url}/people"))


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
    with _office(BRISK) as office:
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
        "apiToken": settings.secret("nethunt_api_key"),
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


def _print_changes(changes: list[str]) -> None:
    for change in changes:
        print(change)
    if not changes:
        print("GLPI налаштовано, змін не потрібно")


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
