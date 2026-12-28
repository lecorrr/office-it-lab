# The integration falls behind

`officeit status` first. `Черга інтеграції` is work waiting; `Не вдалося обробити` is work given
up on, with the reason.

| Reason in the list | What to do |
|---|---|
| `401` or `403` from NetHunt or Finmap | The key was changed or revoked. Put the new one in `.env`, `docker compose up --detach app`, then `officeit retry` |
| `NetHunt has no folder «...»` | Somebody renamed or closed it. `officeit crm check` says which |
| `NetHunt has no field «...»` | A field was renamed or deleted in NetHunt. Rename it back, or change its `name` in `nethunt.yaml`. `officeit crm apply` creates one that is gone |
| `400` from NetHunt with a field name | The field does not take the value, such as words where a number belongs, or it must not be empty. NetHunt does take an option that is not in the list and a manager who is not a user: `officeit crm audit` finds those |
| `Finmap has no accounts entry «...»` | The account or category was renamed in Finmap. The same in `finance.yaml` |
| `no answer`, `503` | Their side is down. Nothing to do: it keeps trying for two days |

`officeit retry` puts everything back in the queue. It is always safe: writes that may have
happened are looked up first.

**The week's requests are running out.** `Запити до NetHunt` shows how many are used. Copies and the
question what has changed stop by themselves at 80%. `OFFICEIT_NETHUNT_POLL_MIN` makes that question
rarer. If calls alone use them up, the company needs a larger plan.

**A change in NetHunt has not arrived.** The program asks every five minutes. `officeit crm refresh`
copies everything now.

**A lead from the website is not in the CRM.** While NetHunt does not take it, the lead waits in n8n:
http://127.0.0.1:8833, the workflow «Заявка з сайту в NetHunt», Executions. A run marked `Error` is
not repeated by itself: n8n was cut off in the middle of an attempt, or Telegram did not answer
either. Retry it with the arrow beside it; whichever way you choose there, no contact is entered
twice. n8n keeps such runs for a week.

**A payment has not arrived.** Finmap is asked every five minutes, and only income that it counts as
received is taken. `officeit money reconcile` reads the last 45 days now.

**A payment is on the wrong deal.** `officeit money review` lists the ones waiting for a decision,
and `officeit money assign PAYMENT DEAL` moves one, also from a wrong deal to the right one.

**Restoring.** Every morning at 06:30 a backup goes to `backups/` on the data volume: the
database, and the CRM as one JSON line per record. The last 30 are kept. Copy them off the
machine. To go back, stop the app, replace `office.db` and start it: `officeit money reconcile`
and the next daily copy bring the rest up to date.
