# The first run on real accounts

Everything here was built against stand-ins, written from the documentation of the services they
stand for. This page takes the project to real accounts and settles
[what is assumed](../../ARCHITECTURE.md#what-is-assumed). The trials are short, NetHunt's 14 days and
Finmap's 7, so begin when there is time to finish.

Use accounts made for this, not your own: NetHunt signs in with Google and asks for access to the
mailbox.

## 1. What to sign up for

| Service | What to do there | What to take away |
|---|---|---|
| NetHunt | Sign up. Nothing has to be set up by hand | A token: Settings, API & MCP, Create token |
| Finmap | Sign up, and create one account in hryvnias if there is none. Any name will do | An API key: Settings, API |
| Telegram | `/newbot` at @BotFather | The bot's token |
| Make | Sign up | Nothing yet |

## 2. The keys

```
make live-keys
```

It asks for the keys, does not show them, and keeps them in `.env.live`, which Git ignores. The
stand-ins in `.env` stay as they are.

NetHunt has two kinds of keys. The one that fits is a token from API & MCP and begins with
`nh_live_`. The key from "Apps and other integrations" is for Zapier and for Make's own module.

## 3. NetHunt and Finmap

```
make live
```

It creates the three folders with their fields and the categories of income, and then two companies,
a contact, two deals and three incomes for «Перевірка інтеграції». On these it checks everything
that the integration relies on, takes one invoice from NetHunt to Finmap and back, and deletes them
again. It takes three or four minutes, because NetHunt's trial allows 30 requests a minute: "trying
again in 47 s" is no error. Run it as often as needed: what is there already is not created twice.

At the end it prints what the documentation does not say and the services do. `out/live.log` has
every request with its answer, without the keys.

A test that fails here and passes on the stand-in means that the documentation was read wrongly.
Correct the stand-in in `src/officeit/fakes/` first, so that the same test fails without an account
too, and then the adapter until both pass.

## 4. The bot

```
make live-bot
```

It asks for your phone number, because the bot serves nobody it does not know, and says what to do
on the phone: share the number, write, send a photo, press a button. The technician and GLPI are
played by a stand-in, so Docker is not needed.

## 5. The form in Make

`make live` has written the scenario for your workspace to `out/lead-form.json`.
[makecom/README.md](../../makecom/README.md) says how to import it. Then

```
make live-form
```

sends a new lead, the same one again, one without a phone and one without the key, and looks in
NetHunt for what became of them.

## 6. Afterwards

- In the README say in place of "not run yet" when it ran, what was checked, and what turned out
  different.
- Delete the token in NetHunt and the key in Finmap, `/revoke` the bot's token, delete the webhook in
  Make, and `rm .env.live`.
- End the trials before they turn into subscriptions.

For a company that stays with these services, the same keys go into `.env`, with the addresses of the
stand-ins left empty, and `officeit crm apply` and `officeit money setup` prepare its accounts.
