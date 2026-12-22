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

The email you sign in to NetHunt with, and the API key from its settings
([where to find it](https://help.nethunt.com/en/articles/4260105-where-to-get-nethunt-api-key)).

## Operations

| Resource | Operations |
|---|---|
| Record | Create, delete, get, search, update (add, remove or replace values, field by field) |
| Comment | Create |
| Call log | Create, with a start time and a length |
| Folder | List folders, list a folder's fields |

A field given twice gets both values. Search uses NetHunt's
[advanced search](https://help.nethunt.com/en/articles/2534596-how-to-use-advanced-search) syntax.

## Trigger

Record created, updated or changed (with who changed what), comment created, call log created,
file added.

NetHunt has no webhooks for these, so the trigger asks at intervals, and **every poll spends one of
your plan's monthly API requests**: once a minute is about 43,000 a month, once an hour in office
time about 220. Each poll also looks two minutes back and skips what it has already given, so an
event saved at the last moment is neither lost nor repeated.

## Compatibility

Tested with n8n 2.50.18 on Node 24.

## Development

`npm run check` lints with n8n's own rules, builds, and runs the tests. The repository's
`tests/n8n` runs the node inside a real n8n.

[MIT](../../LICENSE)
