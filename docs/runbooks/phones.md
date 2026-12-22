# The phones are down

Start with `officeit phones list`. It shows which phones the PBX can see.

| What you see | Likely cause | What to do |
|---|---|---|
| Every phone is off | The PBX or its network | `docker compose ps pbx`, then `docker compose logs --tail=50 pbx` |
| One phone is off | That person's internet, VPN or a second login | Their line in `docs/uk/telephony.md` |
| `officeit phones list` cannot connect | The PBX is not running | `docker compose up --detach --wait pbx` |
| Phones are on, clients do not get through | The provider's line | Call a colleague's extension. If that works, it is the provider: see [vendors.md](vendors.md) |
| Clients hear that the office is closed | Hours, a holiday, or a mode left on | `officeit phones mode auto`, then `hours` and `closed_dates` in `telephony.yaml` |
| Calls connect but nobody hears anything | Voice packets are blocked | UDP 18000 to 18099 between the phone and the PBX |

**A power cut or an air raid.** `officeit phones mode closed` tells callers that you will phone
them back, and every one of them is on the callback list. `officeit phones mode auto` afterwards.
The mode is forgotten when the PBX restarts.

**After a repair**, call the office yourself: `officeit phones ring +380670001101` rings the
phones as a known client would, when the stand-in provider is configured.

A changed `telephony.yaml` needs `officeit phones deploy`; changed announcements need
`docker compose build pbx && docker compose up --detach pbx`.
