# The help desk

People write to the Telegram bot or phone 601; technicians work in GLPI. The integration carries
messages between the two within 15 seconds.

## Every morning

`officeit status` lists open requests and marks the ones that missed a deadline. `officeit desk
computers` lists computers with something wrong; every morning each of them also becomes a ticket,
which closes by itself once the agent reports that all is well.

`officeit desk report --days 7` counts the requests of a week by topic and how many were answered
and solved in time. A topic that keeps growing needs an article or a new piece of equipment.

## When something is wrong

| What you see | What to do |
|---|---|
| `Служба підтримки не оновлюється з 10:05` in Telegram | GLPI is down or refuses a change; the message says which. What people write waits in the queue and nothing is lost. `docker compose --profile desk logs glpi` |
| `Інтеграція не змогла обробити message …` | One message was given up on, with the reason. Fix it, then `officeit retry` |
| `GLPI has no User named …` | They are in `people.yaml` and not in GLPI yet: `officeit people apply` |
| `GLPI has no SLA named …` or `ITILCategory` | Renamed or deleted in GLPI: `officeit desk apply` puts it back |
| `GLPI's clock shows …` | The zone in `glpi/php.ini` is not the one in `telephony.yaml` |
| The bot does not know somebody | Their `mobile` in `people.yaml` is not the number of their Telegram |
| Every computer stopped reporting at once | The password in `OFFICEIT_GLPI_AGENT_PASSWORD` was changed. Run the setup script from a new kit on each of them |
| A file did not get through | GLPI refuses a picture whose name says it is something else. Sending it as a photo helps |

## Changing it

Topics, deadlines and the words that lead to a topic are in `company/support.yaml`, the articles in
`company/articles/`. After `git pull` run `officeit desk plan`, look, then `officeit desk apply`.
Nothing that you added in GLPI by hand is deleted.

Rights in GLPI are given by hand, on purpose: the integration's account cannot make anybody a
technician. `officeit people plan` says who should be one, and `officeit people review` who should
not.

## Topics chosen by a model

Without a model the words in `support.yaml` give a request its topic, and people seldom use the
words one expects. A local model reads the whole request instead.

1. Install [Ollama](https://ollama.com) on this machine and run `ollama pull gemma4:12b`, or put
   another model's name into `OFFICEIT_OLLAMA_MODEL`.
2. Measure it first: `OFFICEIT_OLLAMA_URL=http://127.0.0.1:11434 make eval`. It prints how many of
   the requests in `evals/requests.yaml` got the right topic, with an interval, and every mistake.
3. If its interval is above the one for words, put the address into `.env` and run `make up`.

If the model does not answer within 30 seconds, the words decide: a stopped Ollama makes topics
worse and delays nothing else. The log says `requests are sorted by their words, without the model`,
and why.

The model stays in the graphics card's memory for as long as the program runs, and up to ten minutes
longer. `ollama ps` shows how much it takes. Once the program is stopped, `ollama stop gemma4:12b`
frees it at once.

`officeit desk report` lists the topics that a technician corrected. Add such requests to
`evals/requests.yaml`, without names, and measure again after every change of `about`, of the
prompt or of the model.

## A real bot and a real GLPI

1. Create the bot with @BotFather and put its token into `OFFICEIT_TELEGRAM_BOT_TOKEN`. Leave
   `OFFICEIT_TELEGRAM_URL=` empty. Use a separate bot from any other program: only one can read it.
2. Put everybody's work number into `people.yaml` as `mobile`. The bot serves only these numbers,
   and only when Telegram itself confirms that the number belongs to whoever is writing.
3. `make desk` starts GLPI on this machine only. For the office put a reverse proxy with a
   certificate in front of port 8835, and write its address into `inventory_url` in
   `workstations.yaml`: the computers' agents report there.
4. Back up GLPI's database, and the volume `glpi` with its key and attachments:
   `docker compose --profile desk exec -T glpi-db sh -c 'mariadb-dump --user=glpi --password="$MARIADB_PASSWORD" glpi' > glpi.sql`

## Remote help

RustDesk is set up by the kit to ask the person every time; there is no password that would let
somebody in without them. It goes through the company's own server, whose address and public key
are `remote_help` in `workstations.yaml`.
