# Architecture

## Layers

```
cli, web, demo      entry points: read settings, print, listen
wiring              builds everything from the settings; nothing connects until it is used
services            people, crm, calls, money, desk, computers, worker: one use case each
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

## How a request for help travels

1. An employee writes to the bot. The message is queued before anything is done with it, and only
   then is Telegram told that it was read, so nothing is lost while GLPI is down.
2. The bot serves the numbers in `people.yaml` and nobody else. The number comes from Telegram's
   own button; a contact from somebody's address book proves nothing.
3. A ticket is opened under an external id made of the chat and the message, so a repeated attempt
   finds the first one. A local model chooses the topic. When there is none, or it does not answer
   or names something that is not a topic, the words in `support.yaml` do. GLPI itself counts the
   deadlines, by a calendar that is filled from `telephony.yaml`.
4. Every 15 seconds GLPI is asked for the tickets that have changed. What a technician writes goes
   to the person; private remarks do not.
5. The person says whether it works. The ticket closes or opens again, and after three days of
   silence it closes.

The administrator's own tasks (access by hand, equipment, a payment to sort out, a computer with
problems) are tickets as well. Solving the ticket confirms the task, and a task that settled itself
closes its ticket.

## Decisions

| Decision | Reason |
|---|---|
| NetHunt is copied once a day and asked every five minutes what has changed | Its workflows can report a change at once, but they come with the larger plans only and need an address that is open to the internet. The question costs two requests, about 4,000 a week, of the 20,000 that the smallest plan has. `officeit status` shows the count, and at 80% the copies and the questions stop so that calls and payments still get through. With workflows in place `OFFICEIT_NETHUNT_POLL_MIN=0` ends the asking |
| Values follow the fields as the workspace has them, not as `nethunt.yaml` describes them | A field keeps its id when somebody renames it, so an integration that is running goes on working. NetHunt converts nothing: a date has to be midnight in UTC, a company its id, and a field that holds several phones gets a list |
| `crm apply` creates, and never renames, retypes or deletes | A workspace is full of other people's work. What differs is reported by `crm check`, and a person decides |
| A write that got no answer is looked up before it is repeated | NetHunt has no idempotency keys. A contact is looked for by its number, and every call log carries a marker such as `[pbx 1797900000.1]`, which a retry looks for on the client's card first |
| Before a planned income is changed or deleted, Finmap is asked whether it is still only planned | The accountant may have confirmed it a minute ago, and a manager edits the deal before the webhook arrives. Without the question the edit would delete money that was received; with it, the money is counted. Finmap has no conditional delete, so a gap of a few hundred milliseconds remains |
| The PBX hands calls over as files | A PBX that posts to a web service loses the calls that end while it is down |
| Access in NetHunt and Finmap is a task for a person | Neither has an API for users. The task stays in the plan until somebody confirms it, so it cannot be forgotten quietly |
| `people apply` closes at most two people at a time | A damaged or half-saved `people.yaml` would otherwise lock the whole company out. More needs `--max-closures` |
| Accounts that are not in `people.yaml` are reported, never closed | They may be a scanner, a shared mailbox or a mistake, and only a person knows which |
| The whole department rings after the client's own manager | Taking turns would ring the manager who has just not answered for another 15 seconds |
| One phone per person, and the newest registration wins | With several, a phone that lost power without signing off keeps being rung |
| GLPI is asked for changes, and does not call us | It runs on the same machine and has no request limit. Webhooks would need an address, a secret and a queue on its side to be as reliable |
| Only a person makes somebody a technician in GLPI | GLPI does not let the integration's account hand out such rights, and that is worth keeping: its password alone makes nobody an administrator. The plan says who should have them, and GLPI itself shows when they do |
| The model may only name a topic from the list | Whatever a request says, the worst it can cause is a wrong topic. A technician corrects it in GLPI, and the weekly report counts such corrections |
| The model runs on the company's own machine | Requests name people, clients and now and then a password. Email addresses and long numbers are masked before the model reads them even so |
| The program keeps the model loaded, and so its share of the graphics card's memory | Ollama unloads a model after five quiet minutes. One that is not loaded took 72 seconds to answer when it was measured, a person's request waits 30, and Ollama stops loading once nobody waits for it. It would never have answered anybody, and only the log would have said so |
| One file says what a computer has to be like | The setup scripts and the morning check both read `workstations.yaml`, so they cannot disagree |
| The setup scripts check first and change only when told to | They are run on a computer somebody may already work on. The second run changes nothing |
| SQLite | One server, a few hundred events a day, one file to back up. Development and production run the same thing |
| Everything a colleague reads is in Ukrainian | They read it, not the administrator. Logs, errors and code are in English |

## Threat model

| What could go wrong | What prevents it |
|---|---|
| Somebody posts a false payment or call | Every webhook address holds a secret token, and a wrong one answers 404. Payments and CRM records are read again from their source, so a forged body achieves nothing. A forged call from a hosted provider is accepted as real by anyone who knows the token |
| A stolen SIP password runs up a phone bill | Phones may call only the countries in `telephony.yaml` and never premium numbers. The SIP port is not open to the internet. A leaver's password stops working, and the next holder of the number gets a new one |
| Recordings leak | Each link is signed, carries no login, and works only on the internal network or VPN. Recordings are deleted after 90 days. Whoever can open the client's card can listen, which is intended |
| A leaver keeps access | Closing comes first in every plan, and `people review` lists what is still open |
| A stranger or a former employee writes to the bot | It serves only the numbers of people who work here today by `people.yaml` |
| A request for help carries instructions for the model | The model has no tools and its answer is checked against the list of topics. `evals/requests.yaml` has four such requests, and `make eval` shows whether it obeyed them |
| Somebody fills the website form with rubbish | n8n and Make accept leads only with a key that the website knows |
| "Support" calls and asks to install a remote control program | RustDesk asks the person every time and has no password. Other such programs are reported every morning, and the staff guide says what the administrator never asks for |
| An installer is replaced on its way | What does not come from winget or apt is checked by its hash in `workstations.yaml` |
| A laptop is stolen | Its disk is encrypted and the screen locks after ten minutes. The person has no administrator rights on it, and the article for staff says whom to call at once |
| Somebody sends GLPI a false report about a computer | Agents report with a password of their own that opens nothing else. It is in every kit, so whoever has a kit could hide a problem with a false report, but not get in anywhere |
| Secrets end up in logs | Tokens are in addresses, so access logs are off and httpx is quietened. First passwords are shown once and stored nowhere |
| Emergency calls are blocked by a restriction | 101 to 104 and 112 are dialled from every phone, and no extension may use those numbers |

Only `/hooks/*` has to be reachable from outside. The routing question, the summary and the
recordings stay on the internal network; a reverse proxy in front should forward nothing else.

## What is assumed

The documentation of NetHunt and Finmap leaves these open. `make live` settles them against real
accounts, and a wrong one means a small change in one adapter:

- What was created a moment ago can be found within a minute, by its number and by its name. A
  repeated attempt comes a minute later and depends on it.
- None of the names in `nethunt.yaml` is reserved by NetHunt.
- The field that every record is called by is labelled «Name». The program does not mind another
  label, but the workflow for n8n and the scenario for Make would.
- What NetHunt does with a manager who is not a user of the workspace, and with an option that is
  not in the list. If it refuses them, the call waits in `officeit status` with the reason.
- Finmap's operation list includes `comment` and `externalId`, an operation dated in the future is
  not `approved`, and one that is moved to today is.
- NetHunt's workflow can put the record's id into the body of an API call. This one only a larger
  plan can settle. If it cannot, changes arrive within five minutes, as they do without workflows.

One more takes two days to settle, so `make live` cannot: that a planned income stays planned when
its day comes. The morning round moves overdue plans to the next day, so this matters only if the
integration was down on that day. If Finmap confirms such plans by itself, unpaid invoices would
then look paid, and plans need a date further ahead.

The scenario for Make has only been run by a runner written from Make's documentation.
[The first run on real accounts](docs/runbooks/live.md) goes through it as well. About computers, two things have not been seen on real hardware yet:
BitLocker with a TPM, and RustDesk through the company's server between two networks.

The setup itself has one known limit: a call that a manager transfers to a colleague is recorded
under whoever answered first.

## Extending it

- **A new role:** a block in `company/access.yaml`. Everything else follows.
- **A field renamed in NetHunt:** its `name` in `company/nethunt.yaml`. The code uses the keys.
- **A new field or folder in the CRM:** a line in `company/nethunt.yaml`, then `officeit crm apply`.
- **A new department on the phone:** a queue in `company/telephony.yaml`, a digit in `menu`, and
  the queue in the roles that answer it. `make up` speaks the new announcements.
- **A new topic for the help desk:** a block in `company/support.yaml`, where the model reads
  `about`; an article for it is a file in `company/articles/`. `officeit desk apply` puts both into
  GLPI. Add requests for it to `evals/requests.yaml` and run `make eval`.
- **A program on every computer:** a line in `company/workstations.yaml`.
- **Another telephony provider:** a reader in `adapters/providers.py` that returns a `Call`.
- **A system with an API for users:** an adapter like `adapters/google.py` and its steps in
  `core/access.py`.
