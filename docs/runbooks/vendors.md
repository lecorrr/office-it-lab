# A vendor has to fix it

| Vendor | For | Before writing to them |
|---|---|---|
| Telephony provider | Calls do not arrive or drop | An internal call works, so the PBX is fine |
| NetHunt | The API answers 5xx, a workflow does not fire | `officeit crm check` is clean. Send the `traceId` from the answer |
| Finmap | Webhooks or bank feeds stop | `officeit money reconcile` still reads payments |
| Google Workspace | Sign-in or mail for everybody | https://www.google.com/appsstatus |

A request that gets an answer the first time says what was expected, what happened, when, and how
often. One example is worth more than a description:

> Дзвінки з номерів Київстар на 044 000 01 00 обриваються через 32 секунди. Почалося 21.12 о
> 14:10, до того працювало. Приклад: 21.12, 14:22:07, з 067 000 11 01, Call-ID 5f1c2a. З інших
> операторів дзвінки не обриваються. З нашого боку BYE не надсилаємо, журнал SIP додаю.

Write down the ticket number and when they promised to answer, and ask again when that has passed.
Once it is fixed, add a line to the table above if the first check would have been different.
