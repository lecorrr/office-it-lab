"""Everything the integrations have to remember, in one SQLite file."""

from officeit.store.access import AccessStore, Task
from officeit.store.calls import Callback, CallStore
from officeit.store.crm import CrmStore
from officeit.store.db import Database
from officeit.store.desk import DeskStore, KnownTicket
from officeit.store.jobs import Job, JobStore
from officeit.store.marks import MarkStore
from officeit.store.money import AppliedPayment, MoneyStore, Plan
from officeit.store.usage import NoticeStore, UsageStore

__all__ = [
    "AccessStore",
    "AppliedPayment",
    "CallStore",
    "Callback",
    "CrmStore",
    "Database",
    "DeskStore",
    "Job",
    "JobStore",
    "KnownTicket",
    "MarkStore",
    "MoneyStore",
    "NoticeStore",
    "Plan",
    "Store",
    "Task",
    "UsageStore",
]


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.jobs = JobStore(db)
        self.crm = CrmStore(db)
        self.calls = CallStore(db)
        self.money = MoneyStore(db)
        self.access = AccessStore(db)
        self.desk = DeskStore(db)
        self.usage = UsageStore(db)
        self.marks = MarkStore(db)
        self.notices = NoticeStore(db)
