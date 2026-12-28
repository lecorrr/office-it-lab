# office-it-lab

[![ci](https://github.com/lecorrr/office-it-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/office-it-lab/actions/workflows/ci.yml)

[Українською](README.uk.md)

The IT department of a small B2B company as code: who has access to what, how the CRM is set
up, how the phones ring, how a payment finds its deal, and who helps when something breaks. The
company, Autolan, is invented: twelve people who sell cars and arrange their transport. Its
systems are the ones such firms in Ukraine use: Google Workspace, NetHunt CRM, Finmap, an Asterisk
PBX, a GLPI help desk, n8n, Make and Telegram.

```mermaid
flowchart LR
  yaml["company/<br/>people, roles, CRM, phones,<br/>money, support, computers"] --> app
  subgraph office["One small server"]
    app["officeit<br/>command line, webhooks, worker"]
    pbx["Asterisk PBX"]
    glpi["GLPI help desk"]
    n8n["n8n + NetHunt node"]
  end
  phones(("Clients<br/>and phones")) <--> pbx
  pbx -- "finished calls" --> app
  app -- "configuration, who should answer" --> pbx
  app <--> nethunt["NetHunt CRM"]
  app <--> finmap["Finmap"]
  app --> google["Google Workspace"]
  staff(("Employees")) <--> telegram["Telegram bot"] <--> app
  app <-- "tickets, equipment" --> glpi
  computers["Work computers<br/>with GLPI agents"] --> glpi
  n8n <--> nethunt
  site["Website form"] --> n8n
```

## What it does

| When | What happens |
|---|---|
| Somebody joins or leaves | One line in `people.yaml` and `officeit people apply`: Google account, groups, extension, and tasks for the systems that have no API for users. A leaver is signed out everywhere, their clients and open deals go to their manager, and the laptop and headset they still have are on the list |
| Somebody needs help | They tell a Telegram bot in their own words. A ticket opens in GLPI with a topic, which a local model can choose, with deadlines in working time, and a card for the technician: who it is, what computer they have, what is wrong with it, how to connect. Answers come back to the same chat, and the person says whether it works now |
| A new computer | `officeit desk kit LT-014 maksym.rudenko` packs scripts for Windows and Ubuntu that check it against the company's standard and set it up: programs, disk encryption, firewall, updates, screen lock, an account without administrator rights, the GLPI agent and RustDesk |
| A computer falls behind | Every morning what the agents report is compared with the same standard. Each computer that fails becomes a ticket, which closes by itself once it is fixed |
| A manager asks who has access | `officeit people review` lists leavers who are not closed, accounts nobody owns, missing two-step sign-in and administrator rights outside IT |
| A client calls | The PBX asks whose client it is and rings that manager first, then the department. New callers get a voice menu in Ukrainian. The call and its recording appear on the client's card in NetHunt |
| Nobody answers | The client is owed a call back within 15 working minutes. If it does not happen, the head of the department hears about it in Telegram, once |
| An invoice is issued | Finmap expects the money. When the bank reports it, the deal is marked as paid; part payments leave the rest expected. A payment that could belong to two deals is never guessed: a person is asked |
| The CRM is set up, drifts or fills with junk | `officeit crm apply` creates the folders and fields that NetHunt lacks. `officeit crm check` compares the live workspace with its description, and `officeit crm audit` finds duplicates, wrong numbers, forgotten deals and records without an owner |
| A lead comes from the website | n8n checks it, finds or creates the contact and leaves the message on it. When NetHunt does not take it, n8n keeps the lead and tries again for 77 minutes, then the chat in Telegram gets it. [The same form for Make](makecom) needs no server of your own |

What the technician sees when Iryna writes to the bot that her client cannot hear her. The card in
the dashed box is for them only:

![A ticket in GLPI: the request, the card about Iryna and her laptop, and the conversation](docs/images/ticket.png)

## See it work

```
make install
make demo
```

plays one working day against stand-ins for every outside system, in a few seconds, with no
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
11:05  Тарас пише боту: «Клієнт мене не чує, гарнітура нова»
       Звернення №1 прийнято. Тема: Телефонія.
       Відповімо до 11:20, вирішимо до 13:05.
       ...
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
option out.

`make desk` adds a real GLPI at http://127.0.0.1:8835 and sets it up, which takes a few minutes the
first time. It prints the first password of the administrator, `andrii.kravets`, once. Then ask for
help as an employee:

```
docker compose exec app officeit desk write iryna.savchuk "Не друкує принтер"
docker compose exec app officeit desk write iryna.savchuk --share-number
docker compose exec app officeit desk chat iryna.savchuk
```

`make remote` starts the company's own RustDesk server. `make n8n` adds n8n with the workflows at
http://127.0.0.1:8833; it builds the NetHunt node first, which takes Node 22.18 or later.

## How it is checked

| Part | Checked against |
|---|---|
| Telephony | A real Asterisk 20 with the shipped configuration. A small SIP phone in the tests places the calls, presses keys and recognises which announcement it hears: over 30 scenarios, from a manager who does not pick up to a stolen password calling a premium number |
| Help desk | A real GLPI 12: in the pipeline an employee asks the bot, a technician answers in GLPI and the employee confirms. The same contract tests run on GLPI and on its stand-in. Telegram is a stand-in there. On 23 December 2026 one request went through the real one, from a phone: a number, a text, a photo, the solution and the button that confirms it |
| Computers | The scripts set up the pipeline's own machines, an Ubuntu 24.04 with every program and a Windows Server 2025. What a server may lack, a TPM for BitLocker and winget, is checked on an invented Windows only |
| n8n node and workflows | A real n8n 2.50 with the node installed as a community package, in front of the stand-in for NetHunt. The stand-in refuses leads and loses answers, and n8n is killed while a lead waits |
| The form in Make | In the tests a small runner written from Make's documentation, with the stand-in for NetHunt. On 27 December 2026 [it ran in Make itself](makecom/README.md#what-was-checked), in front of a real NetHunt. Two leads that NetHunt refused at first were kept and delivered later |
| Topics of requests | `make eval` counts how many of 76 requests get the right one. Gemma 4 12B in 4 bits manages 71 (93%, 95% interval 86 to 97%) on an RTX 4060 Ti, half a second each, and words alone 29 (38%, 28 to 49%). Three of its five mistakes take a broken battery, keyboard or monitor for a request for a new one. Four requests give it orders, and it followed none. The requests are invented, and they and the prompt were written before any model saw them |
| NetHunt and Finmap | Stand-ins on every run, which lose answers, throttle and forget webhooks on purpose. On 27 December 2026 the same contract tests ran on real accounts of both, with one invoice from beginning to end. The first run showed that Finmap lists a payment seconds after it reports it, so the program would have missed payments. With that corrected, all 24 passed. [What else the real services taught](ARCHITECTURE.md#what-was-assumed) |
| Google Workspace | A stand-in only, written from the published API documentation |
| The whole stack | CI builds the images, starts them and calls the office |

`make check` runs formatting, lint, import rules, strict types, the tests and a coverage floor.

## Layout

| Path | What is there |
|---|---|
| `company/` | The company itself: people, roles, phones, money, the CRM's description, the help desk with its articles, and what a computer has to be like |
| `src/officeit/` | `core` (rules, no I/O), `adapters` (one file per outside system), `store` (SQLite), `services`, `web`, `fakes`, and `kit`, the setup scripts for computers |
| `pbx/` | The PBX image, its configuration and the script that speaks the announcements |
| `glpi/` | The three settings that GLPI's own image needs here |
| `n8n/`, `makecom/` | The [NetHunt node for n8n](n8n/nodes-nethunt) with three workflows, and the [scenario for Make](makecom) |
| `evals/` | Requests for help under their right topics |
| `docs/runbooks/` | What to do when: [a person joins or leaves](docs/runbooks/people.md), [the phones are down](docs/runbooks/phones.md), [the help desk](docs/runbooks/desk.md), [the integration falls behind](docs/runbooks/integration.md), [a vendor has to fix it](docs/runbooks/vendors.md), [the first run on real accounts](docs/runbooks/live.md) |
| `docs/uk/` | For the staff, in Ukrainian: [phones](docs/uk/telephony.md), [first day](docs/uk/first-day.md), [asking for help](docs/uk/support.md), [NetHunt setup](docs/uk/nethunt.md) |

[ARCHITECTURE.md](ARCHITECTURE.md) explains the decisions, the threat model and how to extend it.

MIT licence. The announcements are spoken by RHVoice's Ukrainian voice Marianna (CC BY-ND 4.0).
Every person, client and phone number here is invented.
