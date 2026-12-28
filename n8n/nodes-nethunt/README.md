# n8n-nodes-nethunt

An [n8n](https://n8n.io) community node for [NetHunt CRM](https://nethunt.com), the CRM that lives
in Gmail. It works with records, comments and call logs, and starts workflows when something
changes. It can also be used as a tool by n8n's AI agents.

Not affiliated with NetHunt.

## Installation

Not on npm yet. From this folder, on the machine where n8n runs:

```
npm ci && npm run build
target=~/.n8n/nodes/node_modules/n8n-nodes-nethunt
mkdir -p "$target" && cp -r dist package.json "$target/"
```

Then restart n8n. For n8n in Docker see `make n8n` in the repository's Makefile.

## Credentials

A token for NetHunt's [public API](https://nethunt.com/api/docs), version 2: in NetHunt open
Settings, API & MCP, and create one. It begins with `nh_live_`. The keys for Zapier and Make do not
fit.

## Operations

| Resource | Operations |
|---|---|
| Record | Create, delete, find by a field, get, search by text, update |
| Comment | Create |
| Call log | Create, with a start time and a length |
| Folder | List folders, list a folder's fields |

Fields go by their names. The node reads what kind of field each one is and writes the value the way
NetHunt wants it, so `186 000,50` becomes a number and `2026-12-31` a date. A linked record is given
by its ID. In an update an empty value clears the field, and a field that holds several values can be
added several times; what is given replaces what was there.

What comes out is NetHunt's own answer: a date is in milliseconds since 1970
(`{{ DateTime.fromMillis($json.fields['Pay by'], { zone: 'utc' }).toISODate() }}`), and a linked
record is its ID, which Get turns into the record.

A request that gets no answer fails after 20 seconds. Look a record up before you repeat a request
that creates one, because NetHunt may have saved it.

## Trigger

| Event | What it gives |
|---|---|
| Record created | The record |
| Record updated | The record as it is now, also when it is new |
| Record changed | What was changed, from what to what, and by whom, if wanted for certain fields only |
| Comment created, call log created, file added | The entry from the record's timeline |

The trigger asks at intervals, and **every poll uses at least one of your workspace's API
requests**, which NetHunt counts by the minute, the day and the week: once a minute is about 10,000
a week. Each poll also looks two minutes back and skips what it has already given, so an event saved
at the last moment is neither lost nor repeated. NetHunt lists calls by the time they began, so for
calls it looks back a day; a call that is logged later than that is missed.

## Compatibility

Tested with n8n 2.50.18 on Node 24. Version 0.1 of this node used NetHunt's older API; its
credential and its update operation differ.

## Development

`npm run check` lints with n8n's own rules, builds, and runs the tests. The repository's
`tests/n8n` runs the node inside a real n8n.

[MIT](../../LICENSE)
