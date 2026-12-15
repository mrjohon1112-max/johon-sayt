# Johon dashboard migration

## Ads messages disabled (15 December)
- [x] Remove Ads/TON/CPA report lines and disable all Ads alerts; retain global report and panel history.
- [x] Verify muted guard and global report tests: 19 passed; radar and hourly-report schedules confirmed inactive to stop the old published Ads messages.

## New bot report (15 December)
- [x] Replace the hourly message with the uploaded global-search layout, retaining Ads traffic/TON and leaving SMM off.
- [x] Test channel-scoped rank state, unknown measurements and informational protection signals; 22 targeted tests passed and the report endpoint returned HTTP 200 after Telegram accepted the new message.
- [ ] Publish the updated global-only report, then resume only johon-hourly-report (job 3); waits for publication approval. Keep johon-radar paused.


## Official Telegram Ads only (7 December)
- [x] Retire SMM ordering (conveyor, refill, enable action); remove RichAds, AdsGram, invite links and old SMM sections from the panel.
- [x] Main channel join/leave counting, 2-hour stall alert, typed TON spend with TON per live subscriber, three-line hourly report; bot confirmed admin, webhook registered.
- [ ] First real join through the published webhook not yet observed.

## Internal Telegram account connection (22 November)
- [x] Replace rejected Telegram application credentials securely, normalize copied values, and allow GramJS to resend after data-center migration; real Telegram code delivery verified in the signed-in preview. Resume an owner-bound unexpired challenge after reload without returning phone/session/code hash.
- [x] Fix inactive-looking signed-out Telegram entry: switch the already-open signup form to login, scroll/focus it, and continue to the Telegram page after administrator sign-in.
- [x] Put a prominent Telegram account connection button above the dashboard content; signed-out users see the existing account sign-in before private connection controls.
- [x] Verify GramJS import, crypto, official Telegram WebSocket upgrade and MTProto connection in local workerd; connected=true, apiAccepted=true, authorized=false (no phone code sent). No Railway/external runner used.
- [x] Add administrator-only phone/code/2FA connection page, encrypted sessions/challenges, disconnect and internal search callback. Signed-in desktop/mobile page and signed-out denial verified; 29 targeted and all 138 TypeScript tests passed.
- [ ] Complete actual phone/code/2FA authorization and hosted search: waits for the user to enter their Telegram code on the private page, then publication. Do not claim an account is connected beforehand.

## Top-1 and drip-feed upgrade (22 November)
- [x] Add account-scoped Top-10 search snapshots, change alerts, automatic rank-1 lock and private connection controls.
- [x] Build a read-only MTProto container and authenticated callback ready for a 30-minute schedule.
- [x] Change excess-view threshold to >300 and queue 2000 each for 8312/751 on the affected post, with no off-conveyor spending.
- [x] Bound every Premium release to one 250–500 packet per service/hour, carry undersized/refused remainders and preserve compatible same-cycle fallbacks.
- [x] Apply aggregate 1.25x rival-growth pace to rank-1 UZ Premium and Search plans, retaining provider limits, stoppable spending and freeze rules.
- [x] Put observed rank, Premium maturity estimate and five balances first in reports; 126 TypeScript and 9 Python tests passed; signed-in desktop/mobile controls and unauthorized callback verified.
- [x] Replace external MTProto runner with internal GramJS execution and archive the old container instructions; local workerd transport verified.
- [x] Create authenticated johon-search schedule every 30 minutes for /api/public/jobs/search; actual results wait for phone/code authorization and publication. No universal rank, GEO or ten-second guarantees.

## Multi-farm upgrade (22 November)
- [x] Connect and verify SMMMain, SMMFollows and existing 1xpanel credentials; all five balances read through signed-in UI.
- [x] Replace rejected 1xpanel key through the secure form; balance and IDs 5433/8312 verified.
- [x] Add November 23 day-five streams, type-safe same-cycle fallback chains and TK backlog draining without duplicate hourly shares.
- [x] Add per-post counter-shield queue, immutable competitor IDs, five-provider balances and complete compact Premium reports.
- [x] Test rules (99 passed), verify signed-in balances, try TK backlog (both refused, 1000 carried), and send one Telegram report (accepted in 1.72s, timestamp read back).
- [ ] Activate funded new-farm orders: 1xpanel and SMMFollows balances are zero, SMMMain balance is insufficient; waits for top-ups and publication.
- [x] Replace private competitor Bot API queries with bounded public-page membership reads for the two user-selected usernames and retain daily growth comparisons.
- [x] Correct the first competitor to melbet_1xbet_winwinbet_xbet; public membership read verified at 2,109,299 on November 22.
- [ ] Verify real Premium/geo/search ranking: provider order ages and excess views are estimates; Telegram does not expose the requested exact metrics through Bot API.

- [x] Recreate dashboard, demo orders, settings, balances, catalog, ranks and monitoring.
- [x] Migrate durable storage and verify private admin access.
- [x] Preserve radar, Telegram alerts and scheduled checks in code; live verification waits for credentials.
- [x] Verify desktop/mobile and concrete business logic tests.
- [x] Assign admin access to mrjohon1112@gmail.com; email confirmed 2026-11-18 and admin role granted, verified in database.
- [x] Add Telekart top-up and Soc-proof account links; verified separate tabs and mobile layout. Provider checkout behind sign-in is unverified.
- [x] Service-ID ordering inside the private site: hourly auto-conveyor sends live orders from the admin card (ramp rules in src/lib/dashboard-ramp.ts, 7 tests).
- [x] Securely save Telekart, 1xpanel, Telegram bot token and chat ID in Lovable Cloud.
- [x] Verify Telekart balance (0.00 USD), live catalog and Telegram test delivery using signed-in admin access.
- [x] Diagnose 1xpanel HTTP 401; user chose Soc-proof instead, no replacement required.
- [x] Connect soc-proof.su instead of 1xpanel; signed-in UI balance 111.09 RUB and live catalog verified.
- [ ] Existing data import and published cutover (publish requested 2026-11-18; deployment and existing data export still pending).
- [x] Supplemental LIVE ordering/auto-ramp: built from the uploaded plan (1-5 day ramp, 45K/120K cycle caps, 500-unit accumulator, Telegram reports).
- [x] Auto-conveyor built and wired to the hourly schedule; channel link saved; card verified signed-in with the link filled.
- [x] Turned the auto-conveyor on at the user's request; card verified signed-in as "ISHLAYAPTI · 1-KUN" with start date 2026-11-18 recorded.
- [x] Fix radar_state jsonb writes: values were stored double-quoted so reads returned "true" with literal quotes; put()/marker() now write bare strings and reads strip stale quotes.
- [x] Verified the published managed schedule at 2026-11-18 16:40 UTC: POST /api/public/jobs/radar returned 200 and the health heartbeat updated. First live order remains pending for the 09:00 start.
- [x] Published the 24/7 autopilot, LIVE API and 1–5 day schedule controls; channel plus /2 and /3 links saved and verified in the signed-in production UI.
- [x] Activated the exact 2026-11-19 09:00 Asia/Tashkent schedule; production shows "REJADA · 11-19 09:00" and no provider orders exist beforehand. First live order remains unverified.
- [x] Fixed published conveyor-state loading by removing the Node-only HTML parser from provider and radar paths; signed-in production loading verified on 2026-11-18.
- [x] Telegram's public channel now exposes posts /3 and /4; both returned visible post pages at 17:13 UTC and the saved conveyor links were updated from /2 and /3 to /3 and /4. Auto-detection keeps these links until two newer public posts appear.
- [x] Refresh both provider balances through the signed-in admin UI on 2026-11-18: Telekart 10.10 USD and Soc-proof 1933.09 RUB.
- [ ] Deploy directly to Railway as requested: no Railway connection or account credentials available; blocked on authorized access.
- [ ] Delete/stop the old Railway project (source of the recurring "1xpanel" Telegram message): verified our site never sends it (code + DB + git history; no service uses 1xpanel, radar checks only telekart/soc-proof, no 1xpanel events). Blocked: no Railway credentials; waiting for the user's Railway account token (railway.com/account/tokens) to delete it via the API, or the user can revoke the bot token in BotFather as a faster kill switch.
- [x] Added /health and /api/public/health JSON with scheduler heartbeat, last run and seconds until the next managed check; both returned 200 in production and worker.is_alive became true after the 16:40 scheduled run.
- [x] Added the requested "Soatlik Tizim Holati" line to the hourly Telegram report; a manual non-ordering run completed at 16:41 UTC with no Telegram failure logged.
- [x] Re-verified live provider balances at 16:33 UTC (Telekart 10.10 USD, Soc-proof 1933.09 RUB), all three conveyor toggles enabled, and the 2026-11-19 09:00 Tashkent start; no provider orders exist yet. No 100% guarantee while Telegram does not publicly expose /2 and /3.
- [ ] Remaining pre-start blocker: full five-day funding was short by about 13.91 USD and 3591.31 RUB at the last balance check; the user plans to top up. Telegram /3 and /4 are now visible and saved, health, managed schedules, provider APIs and current settings are verified, and the 09:00 start remains unchanged.
- [x] User clarified and the code now keeps boosting existing posts continuously until two newer public posts are detected; links then switch automatically. The current-date view gate was removed and all 26 tests pass.
- [x] Split managed hourly work into independent radar, conveyor and Telegram report routes to avoid scheduler timeouts. Production returned 200 in 4.31s, 0.68s and 2.08s; schedules johon-radar (*/20), johon-conveyor (hourly at minute 0) and johon-hourly-report (minute 5) are active. No provider orders exist before the 09:00 start.
- [x] Global rank controller (1.0x/1.15x/1.35x 48h) ported from global_rank_reporter.py into the hourly conveyor and Telegram report; 4 tests.
- [x] Low-balance Telegram alert (Telekart <5 USD, Soc-proof <500 RUB) with payment buttons, max once per 4h or after recovery; 4 tests.
- [x] Competitor tracker: 5 channels measured hourly, leader +4000/day or all-sharp move → 1.35x for 48h, rank-1 monopoly ≥1.15x / leader +20% (capped 2x), Telegram block and panel table; 4 tests.
- [x] Monopoly Engine: admin Monopoly Lock toggle (1.15x, 1.35x on rotation), base 201 and UZ Search 751 pace leader daily +20% (20K/day ceiling), views ≥15% of subscribers, hourly report lines; 5 tests.
- [x] Hourly report header: global rotation status, active 45-day Premium (1451+798) vs 80,000, hours since start; urgent rotation alert on new rotation or rank rise; 5 tests.
- [x] Economy modes: panel selector "Tejamkor rejim" (Minimal Uyg‘otish / Tejamkor Snayper) replaces the daily plan with exact per-service amounts, stops all other flows and multipliers; 6 tests. Minimal is active until the user confirms which mode they want.

- [x] 2026-12-07 "Gigantlarni Yengish" mode: exact daily plan, 3h pause on position shift, #1 victory message + 1.25x rival pace, rivals xbet_melbet_1khbets / melbet_winwin_1xbet_xbets (public pages read 1,974,642 and 2,153,003), last rotation 28 Nov 22:05. Old backlog (e.g. 415,770 views on 751) cleared so it cannot leave as one order.
- [ ] Gigant mode first real orders unverified: all five balances were near zero at 15:15 UTC on 2026-12-07; waits for the user to top up.
