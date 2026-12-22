# Architecture

## Layers

```
cli, web, demo      entry points: read settings, print, listen
wiring              builds everything from the settings; nothing connects until it is used
services            people, crm, calls, money, worker: one use case each
adapters   store    one file per outside system; SQLite
core                rules only: no files, network, database or clock
```

Each layer may import only the ones below it, and `core` may not import anything that does I/O.
`make check` enforces both with import-linter. `fakes` stand in for the outside systems in the
tests and the demo; nothing outside `cli` and `demo` imports them.

## How a call travels

1. The PBX receives a call and asks `GET /pbx/route` whose client it is. The answer comes from
   the local copy of the CRM, in a few milliseconds. No answer within two seconds means the menu.
2. When the call ends, the PBX writes one JSON file into a shared folder.
3. The worker takes the file in: the call is stored, a callback is owed or settled, and a job is
   queued, all in one transaction. Only then is the file deleted.
4. The job finds or creates the contact in NetHunt and writes the call on its card. If NetHunt is
   down, it tries again after 1, 5, 15 minutes and so on for about two days, then asks a person.

Hosted providers (Ringostat, UniTalk) enter at step 3 through a webhook, so a company without a
PBX of its own gets the same callbacks and cards.

## How a payment travels

1. A deal reaches the stage "Рахунок виставлено". The integration plans the income in Finmap under
   an external id made from the deal, so repeating it changes the plan instead of doubling it.
2. Finmap reports an operation by webhook. The body is only a hint: the operation is read again
   from Finmap's API, and only income that Finmap counts as received is taken further.
3. It is matched by the plan's id, then by the invoice number in the bank's comment, then by the
   client's name together with the exact amount. Anything less certain becomes a task.
4. The deal gets the total paid, and what is still owed is planned anew. Totals are written, not
   increments, so a webhook delivered twice changes nothing. A total that does not fit, too much
   or too little for a deal marked as paid, becomes a question for a person.
5. Every morning at 06:30 the last 45 days are read again, because Finmap does not promise to
   repeat a webhook that was lost.

## Decisions

| Decision | Reason |
|---|---|
| NetHunt is copied once a day and then kept fresh by its own workflows, not polled | Plans limit API requests per month. Polling three folders every minute would need about 130,000; this needs about 90 for the copies plus one or two per call and per changed deal. `officeit status` shows the count, and copies stop at 80% so that calls and payments still get through |
| A write that got no answer is looked up before it is repeated | NetHunt has no idempotency keys. Every call log carries a marker such as `[pbx 1797900000.1]`, and a retry searches for it first |
| Before a planned income is changed or deleted, Finmap is asked whether it is still only planned | The accountant may have confirmed it a minute ago, and a manager edits the deal before the webhook arrives. Without the question the edit would delete money that was received; with it, the money is counted. Finmap has no conditional delete, so a gap of a few hundred milliseconds remains |
| The PBX hands calls over as files | A PBX that posts to a web service loses the calls that end while it is down |
| Access in NetHunt and Finmap is a task for a person | Neither has an API for users. The task stays in the plan until somebody confirms it, so it cannot be forgotten quietly |
| `people apply` closes at most two people at a time | A damaged or half-saved `people.yaml` would otherwise lock the whole company out. More needs `--max-closures` |
| Accounts that are not in `people.yaml` are reported, never closed | They may be a scanner, a shared mailbox or a mistake, and only a person knows which |
| The whole department rings after the client's own manager | Taking turns would ring the manager who has just not answered for another 15 seconds |
| One phone per person, and the newest registration wins | With several, a phone that lost power without signing off keeps being rung |
| SQLite | One server, a few hundred events a day, one file to back up. Development and production run the same thing |
| Everything a colleague reads is in Ukrainian | They read it, not the administrator. Logs, errors and code are in English |

## Threat model

| What could go wrong | What prevents it |
|---|---|
| Somebody posts a false payment or call | Every webhook address holds a secret token, and a wrong one answers 404. Payments and CRM records are read again from their source, so a forged body achieves nothing. A forged call from a hosted provider is accepted as real by anyone who knows the token |
| A stolen SIP password runs up a phone bill | Phones may call only the countries in `telephony.yaml` and never premium numbers. The SIP port is not open to the internet. A leaver's password stops working, and the next holder of the number gets a new one |
| Recordings leak | Each link is signed, carries no login, and works only on the internal network or VPN. Recordings are deleted after 90 days. Whoever can open the client's card can listen, which is intended |
| A leaver keeps access | Closing comes first in every plan, and `people review` lists what is still open |
| Secrets end up in logs | Tokens are in addresses, so access logs are off and httpx is quietened. First passwords are shown once and stored nowhere |
| Emergency calls are blocked by a restriction | 101 to 104 and 112 are dialled from every phone, and no extension may use those numbers |

Only `/hooks/*` has to be reachable from outside. The routing question, the summary and the
recordings stay on the internal network; a reverse proxy in front should forward nothing else.

## What is assumed

NetHunt's and Finmap's documentation leaves these open. `make live` settles them against real
accounts, and a wrong one means a small change in one adapter:

- NetHunt's user field holds the person's email address.
- A date field accepts `2026-12-31` and comes back as a date or a moment in UTC.
- Listing records created since the year 2000 returns the whole folder in one answer.
- An unknown field name is refused and not ignored.
- NetHunt's workflow can put the record's id into the body of an API call. If it cannot, changes
  arrive with the next morning's copy instead of at once.
- Finmap's operation list includes `comment` and `externalId`, and an operation dated in the
  future is not `approved`.

One more takes two days to settle, so `make live` cannot: that a planned income stays planned when
its day comes. The morning round moves overdue plans to the next day, so this matters only if the
integration was down on that day. If Finmap confirms such plans by itself, unpaid invoices would
then look paid, and plans need a date further ahead.

The setup itself has one known limit: a call that a manager transfers to a colleague is recorded
under whoever answered first.

## Extending it

- **A new role:** a block in `company/access.yaml`. Everything else follows.
- **A field renamed in NetHunt:** its `name` in `company/nethunt.yaml`. The code uses the keys.
- **A new department on the phone:** a queue in `company/telephony.yaml`, a digit in `menu`, and
  the queue in the roles that answer it. `make up` speaks the new announcements.
- **Another telephony provider:** a reader in `adapters/providers.py` that returns a `Call`.
- **A system with an API for users:** an adapter like `adapters/google.py` and its steps in
  `core/access.py`.
