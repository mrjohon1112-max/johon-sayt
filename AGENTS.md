<!-- LOVABLE:BEGIN -->

> [!IMPORTANT]
> This project is connected to [Lovable](https://lovable.dev). Avoid rewriting
> published git history — force pushing, or rebasing/amending/squashing commits
> that are already pushed — as it rewrites history on Lovable's side and the
> user will likely lose their project history.
>
> Commits you push to the connected branch sync back to Lovable and show up in
> the editor, so keep the branch in a working state.

## What Lovable manages

Rules outside this block are the project's own. Change the pieces below in
Lovable, not by hand. With the [Lovable MCP](https://mcp.lovable.dev)
connected, `send_message` asks Lovable to do it; otherwise ask the user to
use the editor.

- **Database.** Do not add or edit `supabase/migrations/` or `drizzle/`.
  Ask Lovable to change the schema.
- **Generated files.** Do not edit a file whose header says it is automatically
  generated.
- **AI gateway.** Keep model calls on Lovable's gateway, and keep
  `LOVABLE_API_KEY` out of browser code.
- **Connectors.** Lovable provides native connectors. `list_connectors` shows
  which are enabled; `add_connector` only returns the dashboard link. When a
  connector is enabled, calls go through the connector gateway and need
  `LOVABLE_API_KEY`. When Lovable does not provide one, users can bring their
  own key and store it in Secrets.
- **Secrets.** Lovable manages them. Do not put secret values in the repo.

<!-- LOVABLE:END -->

## Dashboard architecture

- Keep the private dashboard in TanStack Start, using protected server functions for actions and Cloud RLS for admin-only access; client state never grants privileges.
- Store typed observation categories in the append-only dashboard event table; this preserves source histories without duplicating read/write implementations.
- Live provider orders are sent only by the admin-toggled hourly conveyor (ramp rules in a pure, tested module); all other provider calls stay read-only so spending happens in one stoppable place.
- Counter-shield requests are queued by radar and spent only by that conveyor; the authenticated backlog action drains existing TK quantity without adding an hourly share.
- Serialize conveyor work with a database lease, and persist ambiguous paid outcomes separately rather than issuing fallback duplicates after a timeout.
- Provider-aware order identities and paginated history feed view allocation and Premium estimates; matching numeric IDs across providers must never merge histories.
- Use compatibility-specific fallback chains; global Premium backups must not replace base subscribers or post views.
- Keep provider event identifiers distinct when switching integrations; retain legacy status support so existing histories are never attributed to a different provider.
- Run time-based radar checks through an authenticated managed HTTP schedule, keeping provider code in server-only modules for Worker compatibility.
- Parse competitor membership only from the public Telegram membership block with bounded fetches; persist unknown measurements as missing rather than zero to avoid false growth and rotation signals.
- Run account-scoped MTProto search in internal protected server functions and authenticated schedule handlers; verify hosted-runtime compatibility and never present samples as universal Telegram ranking.
- Use request-scoped GramJS clients with an official-DC Worker WebSocket byte-stream adapter and a fail-closed Node-WebSocket shim; this avoids native-addon transport imports and persistent server processes.
- Encrypt Telegram sessions and owner-bound expiring login challenges before storing them; never persist codes/passwords or expose decrypted credentials, since MTProto sessions grant full account access.
- Normalize and validate Telegram application credentials before client initialization and SendCode; stored credentials alone must never be presented as verified authorization.
- Resume pending Telegram verification only for its authenticated owner before expiry, exposing only challenge ID, step and expiry so reloads do not request duplicate codes.
- Limit Premium release to one provider-compatible 250–500 packet per service/hour and carry unsent remainder, so backlog catch-up cannot create a spike.
- Bound conveyor tasks to three workers and an eight-second paid-request budget; timeouts remain ambiguous and never trigger fallback duplicates.
- Save each hourly radar part as soon as it finishes and retry unfinished parts on later 15-minute runs; the hourly message always lists every mandatory block, tagging older measurements with their time, so scheduler cut-offs never produce a partial or differently shaped report.
- Plan modes live in one pure module and override the whole conveyor plan (exact daily amounts, unlisted services skipped, no multipliers or counter-orders); only the full-speed mode may raise amounts, and only by its rank-1 rival pace, so modes stay predictable.
- In a plan mode cap each accumulator near three hours of its share and clear accumulators on a mode change; refused or unfunded hours must never leave later as one spike order.
- Any observed search position shift pauses subscriber/Premium services through the shared freeze marker while view services keep running.
- SMM ordering is retired behind one flag checked where the conveyor, refills and its enable action start; old modules stay for history, so re-enabling is a single reviewed change.
- Ad tracking counts every join and leave of the one main channel (constant in the pure ads module) from Telegram chat_member webhook updates (derived secret token, deduplicated by update ID, tagged with the channel) stored as append-only events; cabinet balance, views, spend and per-ad stalls come from the official Telegram Ads API through one read-only server module (allow-listed read methods only, since the token can spend the budget); admin-entered spend is only the fallback when the cabinet does not answer, never invented.
- Ads notifications are disabled: the guard entry is a no-op and only the global hourly report may send Telegram messages; keep Ads panel/history intact and conveyor/search schedules paused.
- The hourly report uses global-bot-report with separate channel-scoped Cloud rank state and fresh channel-tagged search events; coefficients are informational only, preserving Ads tracking without reviving paid orders or presenting stale ranks as current.
- Shield radar (attack detection, 12-hour hold, 200K corridor) is a pure module whose state rides inside the channel-scoped report rank state; it only adds report lines and must never place orders or change channel permissions.
