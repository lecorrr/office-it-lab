# Changelog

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
