"""Builds the program from its settings. Nothing connects anywhere until it is used."""

import logging
import time
from collections.abc import Callable, Generator
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from zoneinfo import ZoneInfo

import httpx

from officeit.adapters.asterisk import Pbx, Spool, asterisk_api
from officeit.adapters.finmap import Finmap, finmap_api
from officeit.adapters.glpi import Glpi, glpi_api
from officeit.adapters.google import Directory, ServiceAccount, google_api
from officeit.adapters.http import BRISK, Api, Pace
from officeit.adapters.nethunt import NetHunt, nethunt_api
from officeit.adapters.ollama import Ollama, ollama_api
from officeit.adapters.telegram import (
    LISTEN_S,
    Bot,
    LogNotifier,
    Notifier,
    Telegram,
    files_url,
    telegram_api,
)
from officeit.company import fingerprint, load_company
from officeit.core.company import Company
from officeit.errors import BudgetError, ConfigError, RemoteError
from officeit.pbx import PbxOptions, Trunk
from officeit.services import calls, desk, money
from officeit.services.calls import CallService
from officeit.services.computers import ComputerService
from officeit.services.crm import CONTACT_JOB, DEAL_JOB, CrmService
from officeit.services.desk import DeskService
from officeit.services.desk_setup import DeskSetup
from officeit.services.money import MoneyService
from officeit.services.people import PeopleService
from officeit.services.sorting import Sorter
from officeit.services.status import Status, read_status
from officeit.services.worker import DailyTask, Worker
from officeit.settings import Settings
from officeit.store import Database, Job, Store, UsageStore

# What is left of the week's requests is kept for calls and payments, not for copies and audits.
_RESERVED_SHARE = 0.2
_BACKUPS_KEPT = 30  # one a day
# Built again when the company's files change. The connections underneath stay.
_BUILT_FROM_COMPANY = (
    "nethunt",
    "finmap",
    "directory",
    "crm",
    "people",
    "calls",
    "money",
    "glpi",
    "desk",
    "desk_setup",
    "computers",
    "worker",
)
# GLPI is ours and has no request limit, but there is no need to ask it every second either.
_DESK_EVERY = timedelta(seconds=15)
_DESK_DOWN_FOR = timedelta(minutes=10)

log = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


def set_up_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # It logs full addresses, and Telegram's carry the bot's token.
    logging.getLogger("httpx").setLevel(logging.WARNING)


class WeeklyMeter:
    def __init__(
        self, usage: UsageStore, system: str, limit: int, now: Callable[[], datetime]
    ) -> None:
        self._usage = usage
        self._system = system
        self._limit = limit
        self._now = now

    def spend(self, *, urgent: bool) -> None:
        now = self._now()
        used = self._usage.this_week(self._system, now)
        if self._limit and not urgent and used >= self._limit * (1 - _RESERVED_SHARE):
            raise BudgetError(
                f"{used} of {self._limit} {self._system} requests are used this week; "
                "the rest is kept for calls and payments"
            )
        self._usage.add(self._system, now)


class _Bearer(httpx.Auth):
    def __init__(self, token: str) -> None:
        self._token = token

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


class Office:
    def __init__(
        self,
        settings: Settings,
        *,
        company: Company | None = None,
        now: Callable[[], datetime] = utc_now,
        pace: Pace = BRISK,
    ) -> None:
        self.settings = settings
        # Files are watched only when the company was read from them.
        self._files = None if company else fingerprint(settings.company_dir)
        self.company = company or load_company(settings.company_dir)
        self.store = Store(Database(settings.data_dir / "office.db"))
        self.spool = Spool(settings.pbx_spool_dir)
        self.now = now
        self._pace = pace
        self._apis: list[Api] = []
        self._asked_at: dict[str, datetime] = {}
        self._desk_synced_at: datetime | None = None
        self._desk_down_since: datetime | None = None
        self._model_is_loaded: bool | None = None

    def close(self) -> None:
        for api in self._apis:
            api.close()
        self.store.db.close()

    def reload_company(self) -> None:
        """Take in the company's files if they changed. With a mistake in them, the version that
        is running stays."""
        if self._files is None:
            return
        found = fingerprint(self.settings.company_dir)
        if found == self._files:
            return
        self._files = found
        try:
            self.company = load_company(self.settings.company_dir)
        except ConfigError as error:
            log.error("the company's files were changed and are wrong: %s", error)
            self.notifier.send(f"У файлах компанії помилка, діє попередня версія. {error}")
            return
        for name in _BUILT_FROM_COMPANY:
            self.__dict__.pop(name, None)
        log.info("the company's files were changed and read again")

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.company.telephony.time_zone)

    @property
    def today(self) -> date:
        return self.now().astimezone(self.zone).date()

    @cached_property
    def nethunt(self) -> NetHunt:
        return NetHunt(self._nethunt_api, self.company.crm)

    @cached_property
    def _nethunt_api(self) -> Api:
        settings = self.settings
        meter = WeeklyMeter(self.store.usage, "NetHunt", settings.nethunt_weekly_calls, self.now)
        key = settings.secret("nethunt_api_key")
        return self._keep(nethunt_api(key, settings.nethunt_url, meter, self._pace))

    @cached_property
    def finmap(self) -> Finmap:
        return Finmap(self._finmap_api, self.zone, self.now)

    @cached_property
    def _finmap_api(self) -> Api:
        key = self.settings.secret("finmap_api_key")
        return self._keep(finmap_api(key, self.settings.finmap_url, self._pace))

    @cached_property
    def directory(self) -> Directory:
        return Directory(self._google_api, self.company.access.domain)

    @cached_property
    def _google_api(self) -> Api:
        settings = self.settings
        auth: httpx.Auth
        if settings.google_key_file is not None:
            if not settings.google_admin:
                raise ConfigError("OFFICEIT_GOOGLE_ADMIN is not set")
            auth = ServiceAccount(settings.google_key_file, settings.google_admin)
        elif settings.google_token.get_secret_value():
            auth = _Bearer(settings.google_token.get_secret_value())
        else:
            raise ConfigError("OFFICEIT_GOOGLE_KEY_FILE is not set")
        return self._keep(google_api(auth, settings.google_url))

    @cached_property
    def pbx(self) -> Pbx:
        settings = self.settings
        options = PbxOptions(
            trunk=Trunk(
                settings.trunk_host,
                settings.trunk_port,
                settings.trunk_username,
                settings.trunk_password.get_secret_value(),
            ),
            route_url=settings.pbx_route_url,
            route_token=settings.secret("hook_token"),
        )
        api = self._keep(asterisk_api(settings.pbx_url, settings.secret("pbx_password")))
        return Pbx(api, settings.pbx_office_dir, settings.data_dir / "phones.json", options)

    @cached_property
    def notifier(self) -> Notifier:
        settings = self.settings
        if not settings.telegram_chat_id:
            return LogNotifier()
        return Telegram(self._telegram_api, settings.telegram_chat_id)

    @cached_property
    def _telegram_api(self) -> Api:
        token = self.settings.secret("telegram_bot_token")
        return self._keep(telegram_api(token, self.settings.telegram_url))

    @cached_property
    def bot(self) -> Bot | None:
        """What employees write to. Without a token they are served by phone and in GLPI only."""
        token = self.settings.telegram_bot_token.get_secret_value()
        if not token:
            return None
        return Bot(self._telegram_api, files_url(token, self.settings.telegram_url))

    @cached_property
    def glpi(self) -> Glpi | None:
        if not self.settings.glpi_url:
            return None
        return Glpi(self._glpi_api, self.zone, self.settings.glpi_login)

    @cached_property
    def _glpi_api(self) -> Api:
        settings = self.settings
        password = settings.secret("glpi_password")
        return self._keep(glpi_api(settings.glpi_url, settings.glpi_login, password))

    @property
    def _the_glpi(self) -> Glpi:
        if self.glpi is None:
            raise ConfigError("there is no help desk: OFFICEIT_GLPI_URL is not set")
        return self.glpi

    @cached_property
    def desk(self) -> DeskService:
        return DeskService(
            self.company,
            self.store,
            self._the_glpi,
            Sorter(self.company.support, self.model),
            self.bot,
            self.notifier,
            now=self.now,
        )

    @cached_property
    def model(self) -> Ollama | None:
        """For people, who are told what became of their request once it has answered."""
        return self._model(timeout_s=30)

    @cached_property
    def patient_model(self) -> Ollama | None:
        """For loading and measuring. From a disk it may take minutes before the first answer."""
        return self._model(timeout_s=300)

    def load_model(self) -> None:
        """Have the model in memory before anybody writes. Ollama stops loading it when the one who
        asked gives up, so a request that waits 30 seconds would never get it there."""
        if self.patient_model is None:
            return
        began = time.monotonic()
        try:
            self.patient_model.load()
        except RemoteError as error:
            if self._model_is_loaded is not False:
                log.warning("requests are sorted by their words, without the model: %s", error)
            self._model_is_loaded = False
        else:
            if not self._model_is_loaded:
                took = time.monotonic() - began
                log.info("%s was loaded in %.0f s", self.patient_model.model, took)
            self._model_is_loaded = True

    def _model(self, timeout_s: float) -> Ollama | None:
        if not self.settings.ollama_url:
            return None
        api = self._keep(ollama_api(self.settings.ollama_url, timeout_s))
        return Ollama(api, self.settings.ollama_model)

    @cached_property
    def desk_setup(self) -> DeskSetup:
        return DeskSetup(self.company, self._the_glpi)

    def check_desk(self) -> None:
        """Refuse to set up a GLPI that lives in another time zone."""
        self._the_glpi.check_clock(self.now())

    @cached_property
    def computers(self) -> ComputerService:
        return ComputerService(self.company, self.store, self._the_glpi, now=self.now)

    @cached_property
    def crm(self) -> CrmService:
        return CrmService(self.company, self.store, self.nethunt)

    @cached_property
    def people(self) -> PeopleService:
        return PeopleService(
            self.company,
            self.store,
            self.directory,
            self.pbx,
            self.crm,
            self.glpi,
            now=self.now,
            sleep=self._pace.sleep,
        )

    @cached_property
    def calls(self) -> CallService:
        return CallService(
            self.company,
            self.store,
            self.nethunt,
            self.crm,
            self.notifier,
            public_url=self.settings.public_url,
            link_secret=self.settings.secret("hook_token"),
        )

    @cached_property
    def money(self) -> MoneyService:
        return MoneyService(
            self.company,
            self.store,
            self.nethunt,
            self.finmap,
            self.crm,
            self.notifier,
            now=self.now,
        )

    @cached_property
    def worker(self) -> Worker:
        handlers = {
            calls.JOB: self.calls.log_in_crm,
            CONTACT_JOB: self._contact_changed,
            DEAL_JOB: self._deal_changed,
            money.PAYMENT_JOB: self._payment_changed,
        }
        daily = [
            DailyTask("копія NetHunt", self.crm.refresh),
            DailyTask("звірка з Finmap", lambda: self.money.reconcile(self.today)),
            DailyTask("резервна копія", self.back_up),
            DailyTask("старі записи розмов", self._purge_recordings),
        ]
        if self.glpi is not None:
            handlers[desk.MESSAGE_JOB] = self.desk.take
            handlers[desk.TELL_JOB] = self.desk.tell
            daily.append(DailyTask("огляд комп'ютерів", self.computers.ask_about_problems))
        return Worker(self.store, handlers, daily, self.notifier, now=self.now, zone=self.zone)

    def work_once(self) -> None:
        """One round of background work: new calls and changes, queued jobs, alerts, the daily
        round."""
        self.reload_company()
        self.calls.collect(self.spool, self.now())
        self._watch_crm()
        self._watch_finmap()
        self.worker.run_due()
        self.calls.alert_overdue(self.now())
        self.worker.run_daily()
        self._sync_desk()

    @property
    def listens(self) -> bool:
        return self.glpi is not None and self.bot is not None

    def listen_once(self) -> int:
        """Wait for people to write to the bot, for as long as Telegram holds the line."""
        return self.desk.listen(LISTEN_S)

    def _watch_crm(self) -> None:
        if not self._is_time_to_ask("NetHunt", self.settings.nethunt_poll_min):
            return
        try:
            self.crm.look_for_changes(self.now())
        except (RemoteError, BudgetError) as error:
            # The next look starts from the same place, and the daily copy catches the rest.
            log.warning("NetHunt was not asked what changed: %s", error)

    def _watch_finmap(self) -> None:
        if not self._is_time_to_ask("Finmap", self.settings.finmap_poll_min):
            return
        try:
            self.money.look_for_payments(self.today)
        except (RemoteError, BudgetError) as error:
            log.warning("Finmap was not asked about payments: %s", error)

    def _is_time_to_ask(self, system: str, every_min: int) -> bool:
        now, last = self.now(), self._asked_at.get(system)
        if not every_min or (last is not None and now - last < timedelta(minutes=every_min)):
            return False
        self._asked_at[system] = now
        return True

    def _sync_desk(self) -> None:
        now = self.now()
        last = self._desk_synced_at
        if self.glpi is None or (last is not None and now - last < _DESK_EVERY):
            return
        self._desk_synced_at = now
        try:
            self.computers.settle_handovers()
            self.desk.sync()
        except RemoteError as error:
            # The rest of the office works without GLPI, and what people write waits in the queue.
            log.warning("the help desk was not updated: %s", error)
            down_since = self._desk_down_since = self._desk_down_since or now
            if now - down_since >= _DESK_DOWN_FOR and self.store.notices.first_time(
                f"glpi down {down_since.isoformat()}", now
            ):
                since = f"{down_since.astimezone(self.zone):%H:%M}"
                self.notifier.send(f"Служба підтримки не оновлюється з {since}: {error}")
        else:
            self._desk_down_since = None

    def _contact_changed(self, job: Job) -> None:
        self.crm.refresh_record("contacts", job.key)

    def _deal_changed(self, job: Job) -> None:
        self.money.deal_changed(job.key)

    def _payment_changed(self, job: Job) -> None:
        self.money.payment_changed(job.key)

    def status(self) -> Status:
        limit = self.settings.nethunt_weekly_calls
        overdue = self.money.overdue(self.today)
        return read_status(self.store, overdue, limit, self.now(), self.zone)

    def back_up(self) -> str:
        """Save the database and a readable copy of the CRM, by date."""
        folder = self.settings.data_dir / "backups"
        self.crm.backup(folder, self.now())
        self.store.db.backup(folder / f"office-{self.now():%Y-%m-%d}.db")
        for kind in ("nethunt-*.jsonl.gz", "office-*.db"):
            for old in sorted(folder.glob(kind))[:-_BACKUPS_KEPT]:
                old.unlink()
        return str(folder)

    def _purge_recordings(self) -> int:
        return self.calls.purge_recordings(self.settings.pbx_recordings_dir, self.now())

    def _keep(self, api: Api) -> Api:
        self._apis.append(api)
        return api
