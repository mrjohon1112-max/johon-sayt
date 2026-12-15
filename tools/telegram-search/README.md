# Archived native Telegram search service

Do not deploy this folder to Railway or any external server. It is historical extraction/test code only; the dashboard no longer calls its `/snapshot` endpoint or reads `USERBOT_SERVICE_URL` / `USERBOT_SHARED_SECRET`.

## Active internal implementation

Use the administrator-only controls at `/telegram-account`. Protected TanStack server functions perform GramJS phone/code/2FA authorization using the project's `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`. The account and short-lived challenges are encrypted with `TELEGRAM_SESSION_ENCRYPTION_KEY` before storage. Codes and passwords are not persisted. The old `TELEGRAM_USER_SESSION` is not automatically imported or treated as an authorized account.

The internal transport uses outbound Worker WebSocket upgrades to Telegram's official DC hosts, with the Node-only WebSocket implementation replaced by a fail-closed shim. API credentials and decrypted sessions remain on the server. A successful authorization is required before the panel shows a connected account. A session grants full account access, although radar code only performs read-only search.

The managed callback remains `/api/public/jobs/search`, protected by the project's cron authentication. Activate its 30-minute schedule after account authorization and publication. Existing Bot API reports are separate and unchanged.

## Meaning and limits

Results preserve `contacts.Search.results` peer order, omit `my_results`, individual users and private peers, and keep at most ten public channels/groups. This is an account-scoped observed sample, not a universal Telegram ranking. `messages.SearchGlobal` is message search and is deliberately not presented as a channel ranking source. Fewer than ten results and an absent target remain absent, not rank 11 or zero.

Internal scans have a 20-second connection/request budget, disable automatic reconnects and do not sleep through Telegram flood waits. Outages and incomplete scans do not create a new snapshot. A 30-minute interval cannot detect events instantly. The dashboard alerts when a changed successful sample arrives. No external runtime is needed.

## Checks

Run `bunx vitest run src/test/telegram-account.test.ts src/test/search-radar.test.ts` for current account security and snapshot tests. Historical Python tests do not authorize a real account. Full live phone/code/2FA verification requires the user to enter their own code on the private page, not in chat.