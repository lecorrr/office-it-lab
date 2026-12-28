# Changelog

## 1.0.1 (2026-12-28)

- The website form in n8n lost a lead that NetHunt did not take: the website got a `500`, and nobody
  had the lead. It now waits in n8n's database, also through a restart, and is tried again after 2,
  15 and 60 minutes. The website hears `202`. After the last attempt the chat in Telegram gets the
  name, the number and the message.
- Every attempt begins with the search, so a contact that NetHunt saved without an answer is not
  entered twice.
- NetHunt node 0.2.1: a request fails after 20 seconds without an answer. n8n sets no limit of its
  own, so a silent NetHunt kept the website waiting as well.
- The notice about a new deal is not lost any more when NetHunt refuses the question about the
  deal's company once.
- Upgrading: `make n8n`.

## 1.0.0 (2026-12-27)

- NetHunt and Finmap: with the corrections of 0.5.0 all 24 checks of `make live` pass on the real
  accounts.
- Make: the website form has run in Make itself, in front of the real NetHunt. Two leads that NetHunt
  refused at first were kept, and delivered a quarter of an hour later.
- `make live-form` reads what the form answers, and not only the status: Make's own `200 Accepted`
  passed for a success. It also says at once which of the two keys is wrong.
- `make eval` without a model says how to name one.

## 0.5.0 (2026-12-27)

What the first run on real NetHunt and Finmap accounts has taught:

- Payments: Finmap lists a payment a few seconds after its webhook. The program looked at once, found
  nothing and would have counted it the next morning only. It now looks fifteen seconds later.
- Payments: Finmap is asked every five minutes as well, so it works without webhooks, which need an
  address that is open to the internet. `OFFICEIT_FINMAP_POLL_MIN` changes how often.
- Payments: with many open invoices the morning check could give up, as Finmap refuses the eleventh
  request within five seconds. The program now waits those seconds.
- Payments: a planned income is dated at least three days ahead, since nobody says what Finmap makes
  of a plan when its day comes. The morning check also notices payments that were deleted or moved to
  another day.
- Help desk: the program keeps the model loaded. Ollama unloads it after five quiet minutes, and
  loading it can take longer than a request waits, which was then sorted by its words.
- The stand-ins do all of this the way the real services do.
- Upgrading: `make env`, then `make up`.

## 0.4.1 (2026-12-25)

- NetHunt's trial allows 30 requests a minute, and `make live` gave up when they ran out. The live
  checks and the commands now wait until the minute is over, also when a service rounds the rest of
  it down to nothing. The running program still leaves such work to its queue.
- `make live-keys` says what the right key looks like when it refuses one.

## 0.4.0 (2026-12-23)

- NetHunt: its public API v2 instead of the one made for Zapier, because the tokens that NetHunt
  gives out today work with v2 only. One token takes the place of the email and the key.
- `officeit crm apply` creates the folders, fields and options that NetHunt lacks, and
  `officeit crm plan` shows them first. `officeit crm check` now also reports a wrong type, a missing
  option and a link to the wrong folder.
- Changes in NetHunt arrive within five minutes without its workflows, which only the larger plans
  have. Requests are counted by the week, as the plans do.
- `officeit money setup` creates the categories of income that Finmap lacks.
- n8n: the node works with API v2. It finds records by a field, clears fields, and writes numbers,
  dates and yes-or-no fields the way NetHunt wants them; its trigger can tell what was changed.
- Make: the scenario works with API v2 as well.
- Real accounts: `make live-keys`, `make live`, `make live-bot` and `make live-form` replace most of
  the checklist.
- Upgrading: `make env`, then `make up`, and `make n8n` where n8n is used. For a real NetHunt put a
  token from Settings, API & MCP into `OFFICEIT_NETHUNT_API_KEY`. `OFFICEIT_NETHUNT_EMAIL` and
  `OFFICEIT_NETHUNT_MONTHLY_CALLS` are not read any more. The database changes itself.

## 0.3.0 (2026-12-23)

- Help desk: a local model can choose the topic of a request. `make eval` measures it against plain
  words, and the weekly report lists the topics that a technician corrected.
- Make: the website form as a scenario to import, written from the same files as the one for n8n.
- `officeit crm folders` lists the ids of the folders, which n8n and Make ask for.
- A checklist for the first run on real accounts.
- Fixed: an address deleted from `.env` to reach the real NetHunt, Finmap or Telegram came back with
  the next `make env` or `make desk`, and the program silently talked to a stand-in again. Leave the
  address empty instead (`OFFICEIT_NETHUNT_URL=`).
- Upgrading: `make env` adds the settings of the model. The database changes itself.

## 0.2.0 (2026-12-23)

- Help desk: a Telegram bot for the staff and GLPI 12 for the technicians, with topics, deadlines
  in working time, articles, a card about the person and their computer, and a weekly report. The
  administrator's tasks are tickets there as well.
- Computers: a kit that checks and sets up Windows and Ubuntu, a morning check of what the GLPI
  agents report, and the company's own RustDesk server.
- People: equipment to return and computers to prepare are in the plan, and so is who works in
  GLPI.
- `make env` adds what a new version needs to an existing `.env`.
- Upgrading: run `make env`, then `make up`. Everyone in `people.yaml` can now have a `mobile`; the
  bot knows them by it.

## 0.1.0 (2026-12-22)

- People and access: one plan for joiners, movers and leavers across Google Workspace, the PBX
  and the CRM, with manual tasks for systems without an API for users, and an access review.
- NetHunt: a described workspace with a setup guide, a check against the live one, a data audit,
  a daily copy and backup, and a monthly request budget.
- Telephony: an Asterisk 20 image configured from the company's files, with a Ukrainian voice
  menu, routing to the client's own manager, recording and callbacks. Webhooks from Ringostat
  and UniTalk work the same way.
- Money: planned income in Finmap for every invoice, payments matched to deals, a daily
  reconciliation, and money already received is never changed or deleted.
- n8n: a node and a trigger for NetHunt, and workflows for website leads, new deals and the
  morning summary.
- Stand-ins for NetHunt, Finmap, Google, Telegram and the telephony provider, and a demo day.
