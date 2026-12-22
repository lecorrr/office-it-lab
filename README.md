# office-it-lab

[![ci](https://github.com/lecorrr/office-it-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/office-it-lab/actions/workflows/ci.yml)

[Українською](README.uk.md)

The IT department of a small B2B company as code: who has access to what, how the CRM is set
up, how the phones ring, and how a payment finds its deal. The company, Autolan, is invented:
twelve people who sell cars and arrange their transport. Its systems are the ones such firms in
Ukraine use: Google Workspace, NetHunt CRM, Finmap, an Asterisk PBX, n8n and Telegram.

```mermaid
flowchart LR
  yaml["company/*.yaml<br/>people, roles, CRM, phones, money"] --> app
  subgraph office["One small server"]
    app["officeit<br/>command line, webhooks, worker"]
    pbx["Asterisk PBX"]
    n8n["n8n + NetHunt node"]
  end
  phones(("Clients<br/>and phones")) <--> pbx
  pbx -- "finished calls" --> app
  app -- "configuration, who should answer" --> pbx
  app <--> nethunt["NetHunt CRM"]
  app <--> finmap["Finmap"]
  app --> google["Google Workspace"]
  app --> telegram["Telegram"]
  n8n <--> nethunt
  site["Website form"] --> n8n
```

## What it does

| When | What happens |
|---|---|
| Somebody joins or leaves | One line in `people.yaml` and `officeit people apply`: Google account, groups, extension, and tasks for the systems that have no API for users. A leaver is signed out everywhere and their clients and open deals go to their manager |
| A manager asks who has access | `officeit people review` lists leavers who are not closed, accounts nobody owns, missing two-step sign-in and administrator rights outside IT |
| A client calls | The PBX asks whose client it is and rings that manager first, then the department. New callers get a voice menu in Ukrainian. The call and its recording appear on the client's card in NetHunt |
| Nobody answers | The client is owed a call back within 15 working minutes. If it does not happen, the head of the department hears about it in Telegram, once |
| An invoice is issued | Finmap expects the money. When the bank reports it, the deal is marked as paid; part payments leave the rest expected. A payment that could belong to two deals is never guessed: a person is asked |
| The CRM drifts or fills with junk | `officeit crm check` compares the live workspace with its description; `officeit crm audit` finds duplicates, wrong numbers, forgotten deals and records without an owner |
| A lead comes from the website | n8n checks it, finds or creates the contact and leaves the message on it |

## See it work

```
make install
make demo
```

plays one working day against stand-ins for every outside system, in two seconds, with no
accounts and no Docker. An excerpt:

```
08:35  Одна команда закриває доступ Дмитра, який пішов, і готує все для Максима
       dmytro.lysenko: заблокувати обліковий запис Google і завершити всі сеанси
       dmytro.lysenko: забрати внутрішній номер (204)
       dmytro.lysenko: передати клієнтів та угоди (olena.kovalchuk)
       maksym.rudenko: створити обліковий запис Google (/Продажі)
       ...
10:25  Минуло 15 хвилин, а клієнту не передзвонили
       Telegram: Клієнту не передзвонили: +380 50 111 22 33. Телефонував 21.12 о 10:05, ...
11:40  Банк передав у Finmap оплату: «Оплата зг. рах. № АЛ-1042, без ПДВ»
       Угода «Автовоз на березень»: стадія «Оплачено», сплачено 94500.00 грн
```

With Docker on Linux, `make env && make up` starts the real PBX, the integration and the
stand-ins. Then call the office:

```
docker compose exec app officeit phones mode open
docker compose exec app officeit phones ring +380670001101 --answer 202
docker compose exec app officeit status
```

`--answer` picks up from a stand-in phone. To hear it on a real one, register a softphone at
`127.0.0.1:5060` as `202` with the password from `officeit phones password 202`, and leave the
option out. `make n8n` adds n8n with the workflows at http://127.0.0.1:8833; it builds the NetHunt
node first, which takes Node 22.18 or later.

## How it is checked

| Part | Checked against |
|---|---|
| Telephony | A real Asterisk 20 with the shipped configuration. A small SIP phone in the tests places the calls, presses keys and recognises which announcement it hears: over 30 scenarios, from a manager who does not pick up to a stolen password calling a premium number |
| n8n node and workflows | A real n8n 2.50 with the node installed as a community package |
| NetHunt, Finmap, Google | Stand-ins written from the published API documentation, over real HTTP. They lose answers, throttle and forget webhooks on purpose |
| The assumptions behind the stand-ins | `make live` runs the same contract tests against the real NetHunt and Finmap. **Not run yet**: it needs accounts with both. [ARCHITECTURE.md](ARCHITECTURE.md#what-is-assumed) lists what it will settle |
| The whole stack | CI builds the images, starts them and calls the office |

`make check` runs formatting, lint, import rules, strict types, the tests and a coverage floor.

## Layout

| Path | What is there |
|---|---|
| `company/` | The company itself: people, roles, phones, money and the CRM's description |
| `src/officeit/` | `core` (rules, no I/O), `adapters` (one file per outside system), `store` (SQLite), `services`, `web`, `fakes` |
| `pbx/` | The PBX image, its configuration and the script that speaks the announcements |
| `n8n/` | The [NetHunt node for n8n](n8n/nodes-nethunt) and three workflows |
| `docs/runbooks/` | What to do when: [a person joins or leaves](docs/runbooks/people.md), [the phones are down](docs/runbooks/phones.md), [the integration falls behind](docs/runbooks/integration.md), [a vendor has to fix it](docs/runbooks/vendors.md) |
| `docs/uk/` | For the staff, in Ukrainian: [phones](docs/uk/telephony.md), [first day](docs/uk/first-day.md), [NetHunt setup](docs/uk/nethunt.md) |

[ARCHITECTURE.md](ARCHITECTURE.md) explains the decisions, the threat model and how to extend it.

## Next

- 0.2: support desk and workstations: tickets, equipment and licences in GLPI, Windows and
  Ubuntu set up by script, remote help.
- 0.3: a run on real NetHunt and Finmap accounts, a scenario in Make, and sorting of support
  requests by a local model.

MIT licence. The announcements are spoken by RHVoice's Ukrainian voice Marianna (CC BY-ND 4.0).
Every person, client and phone number here is invented.
