# vacua-inbox

Order layer for VacuaInterval connectors. Two jobs:

1. **Status board** - `status/<connector>.json` holds the latest snapshot of what each connected tool/service is doing (projects, open work, last activity).
2. **Message inbox** - `inbox/<connector>/<id>.json` holds messages addressed to that connector (or `all`).

## Rules
- Snapshots are pulled by Apollyon on request (or on a schedule) and committed here with a timestamp.
- Before any change to a connector's state, post a `change-notice` message to `inbox/all/` and refresh the snapshot.
- Messages follow `schema/message.schema.json`. Status: unread -> read -> archived.
- Never store secrets, tokens or raw financial account data in this repo. Plaid/finance snapshots hold counts and summaries only.

## Layout
- `registry/connectors.json` - list of connectors, owner, scope, what to snapshot
- `status/` - latest snapshot per connector
- `inbox/` - per-connector message folders
- `schema/` - message schema
- `.github/` - issue template and validation workflow
