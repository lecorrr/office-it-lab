# The website form in Make

The same job as [the form in n8n](../n8n/workflows/lead-form.json), for a company that does not want
to run n8n on a server of its own. A lead from the website is checked, the contact is found or
created in NetHunt, and the message is left on it.

```mermaid
flowchart LR
  form["Website form"] --> clean["Clean the lead"] --> complete{"Is it complete"}
  complete -- no --> back["422: what to correct"]
  complete -- yes --> find["Find the contact"] --> known{"Is it known"}
  known -- yes --> note["Note the request"] --> ok["200: known"]
  known -- no --> create["Create the contact"] --> first["Note the first request"] --> new["201: created"]
```

## Putting it into an account

1. Print the ids of your folders, and write the scenario for the one with the contacts and for the
   NetHunt user who takes new leads:

   ```
   uv run officeit crm folders
   uv run python makecom/build_scenario.py --folder ID --manager EMAIL --out out/lead-form.json
   ```

   After `make live` the file is there already.

2. In Make create a scenario and import `out/lead-form.json` from the editor's three dots.
3. Open "Website form", create a webhook, and add an API key of your own to it. The website sends the
   key in the `x-make-apikey` header, so that knowing the address is not enough to fill the CRM with
   rubbish.
4. Open "Find the contact" and add a keychain. The API key is the word `Bearer`, a space and a token
   from NetHunt's Settings, API & MCP. It goes into the header under the name `Authorization`, and
   the only service origin it is allowed for is `https://nethunt.com`. Choose the same keychain in the
   other three requests.
5. Switch the scenario on, and run `make live-form`, which asks for the webhook's address and key
   and tries it from all sides. Or send a lead yourself:

   ```
   curl -i 'https://hook.eu1.make.com/YOUR-WEBHOOK' \
     -H 'x-make-apikey: YOUR-KEY' -H 'Content-Type: application/json' \
     -d '{"name": "Онисько Марта", "phone": "050 111 22 44", "message": "Потрібен автовоз"}'
   ```

   The first time it answers `201 {"status": "created"}`, the second time `200 {"status": "known"}`,
   and without a phone `422` with the reason.

## Where it differs from n8n

- Make's functions cannot escape text for JSON, and its Create JSON module needs a data structure
  that has to be set up in the account by hand. So quotes, backslashes and line breaks in what the
  client wrote become spaces.
- A scenario that starts with a webhook is
  [switched off by its first error](https://help.make.com/scenario-settings). Here a request that
  NetHunt does not answer goes to "Try again later" instead: the website is told `200 Accepted`, and
  Make stores the run and repeats it three times, a quarter of an hour apart. In n8n the website
  hears `202`, the waits are 2, 15 and 60 minutes, and after the last one the chat in Telegram gets
  the lead.
- Make repeats the request that failed, and n8n begins again with the search. So if NetHunt saved a
  contact and its answer was lost on the way, the repeat in Make makes a second one.
  `officeit crm audit` names both.
- "Process data in order" is off, because a stored run would hold back every lead after it.
- Make charges for every module that runs. A new client takes six, a known one five.

Make has ready modules for NetHunt as well. The scenario sends plain requests instead, because those
can be tried here without an account. They use version 3 of Make's HTTP app, which the editor calls
"HTTP (legacy)" since there is a version 4.

## What was checked

`tests/makecom` runs the file against the stand-in for NetHunt and checks the same promises as
`tests/n8n`, and what happens while NetHunt is down. It does so with a small runner written from
Make's documentation, which refuses anything it does not know.

On 27 December 2026 Make itself imported the file as it is and ran it in front of a real NetHunt, and
`make live-form` passed: a new client got a contact, the same one again a second message on it, a lead
without a phone was sent back, and one without the key was refused.

The first attempt also showed a failure that nobody had planned. The key for NetHunt was wrong, so
NetHunt refused two leads from the same number, and Make kept them. A quarter of an hour later, with
the key corrected, it delivered both by itself. The first created the contact. The second, here, found
it and only added its message:

![The scenario in Make: the kept lead has gone from "Is it known" to "Known client"](../docs/images/make.png)

`lead-form.blueprint.json` is written by `build_scenario.py`, which takes the names of the fields
from `company/nethunt.yaml`. Change the script, not the file.
