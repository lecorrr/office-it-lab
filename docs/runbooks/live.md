# The first run on real accounts

Everything here was built against stand-ins, written from the documentation of the services they
stand for. This page takes the project to real accounts and settles
[what is assumed](../../ARCHITECTURE.md#what-is-assumed). NetHunt's trial lasts 14 days, so begin
when there is time to finish.

Use accounts made for this, not your own: NetHunt works inside a Gmail mailbox and asks for access
to it.

## 1. What to sign up for

| Service | What to do there | What to take away |
|---|---|---|
| NetHunt | Sign up with the new Google account | Its email, and the API key from the settings ([where](https://help.nethunt.com/en/articles/4260105-where-to-get-nethunt-api-key)) |
| Finmap | Sign up. Create the account and the categories of `company/finance.yaml` under the same names, in hryvnias | The API key from the settings |
| Telegram | `/newbot` at @BotFather. Make a group for the administrators and add the bot | The bot's token. The group's id is `chat.id` in `https://api.telegram.org/botTOKEN/getUpdates` right after the bot was added |
| Make | Sign up | Nothing yet |

## 2. The CRM

Create the three folders with their fields by [the guide](../uk/nethunt.md), sections 1 to 3. Roles
need colleagues and the automations need a public address, so sections 4 and 5 can wait.

## 3. The keys

```
cp .env .env.stand-ins
```

In `.env` put the real `OFFICEIT_NETHUNT_EMAIL`, `OFFICEIT_NETHUNT_API_KEY` and
`OFFICEIT_FINMAP_API_KEY`, and leave `OFFICEIT_NETHUNT_URL=` and `OFFICEIT_FINMAP_URL=` empty. Do not
delete these two lines: the next `make env` would put the stand-ins back. Git ignores both files.

## 4. The assumptions

```
uv run officeit crm check
make live
```

The first names every folder and field that is missing or called something else. The second creates a
contact, a deal and a planned income, checks what the integration relies on, and deletes them again.

A test that fails here and passes on the stand-in means that the documentation was read wrongly.
Correct the stand-in in `src/officeit/fakes/` first, so that the same test fails without an account
too, and then the adapter until both pass.

## 5. One invoice from beginning to end

1. In NetHunt create a deal in the stage «Рахунок виставлено» with a company, a service, an amount,
   an invoice number, a date to pay by, and yourself as the manager.
2. Tell the program:

   ```
   uv run officeit crm refresh
   uv run officeit money reconcile
   ```

   The income is now planned in Finmap for the same amount and date.
3. In Finmap confirm that income as received, and run `uv run officeit money reconcile` again. The
   deal in NetHunt moves to «Оплачено», and the amount is under «Сплачено».

## 6. The bot

Put the token and the group's id into `OFFICEIT_TELEGRAM_BOT_TOKEN` and `OFFICEIT_TELEGRAM_CHAT_ID`,
and leave `OFFICEIT_TELEGRAM_URL=` empty. In `company/people.yaml` give one of the invented people your
own number as `mobile`, and do not commit that line. Then `make desk`, and write to the bot from your
phone. It asks for the number, opens a ticket in GLPI, and brings the technician's answer back.

## 7. The form in Make

[makecom/README.md](../../makecom/README.md) has the steps. Send a new lead, the same one again, and
one without a phone.

## 8. Afterwards

- In the README say in place of "not run yet" when it ran, what was checked, and what turned out
  different.
- Delete the API keys in NetHunt and Finmap, `/revoke` the bot's token, and delete the webhook in
  Make.
- `mv .env.stand-ins .env` brings the stand-ins back, and `git checkout company/people.yaml` takes
  your number out.
- End the trials before they turn into subscriptions.
