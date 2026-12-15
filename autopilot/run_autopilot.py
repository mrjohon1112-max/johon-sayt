import os
import sys
import time
from pathlib import Path

from farm_scanner import default_farms_json_path, scan_all_16_farms
from failover_autopilot import FailoverAutopilot16, TgBotReporter


def default_db_path() -> str:
    env_path = os.environ.get("AUTOPILOT_DB_PATH", "").strip()
    if env_path:
        return env_path
    if Path("/data").exists() and os.access("/data", os.W_OK):
        return "/data/autopilot.db"
    return "data/autopilot.db"


def main() -> None:
    enabled = os.environ.get("AUTOPILOT_ENABLED", "true").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        print("[autopilot] AUTOPILOT_ENABLED=false — avtopilot o'chirilgan.", flush=True)
        return

    farms_json = default_farms_json_path()
    db_path = default_db_path()
    target_link = (os.environ.get("TARGET_LINK") or os.environ.get("TARGET_GROUP_LINK") or "").strip()
    daily_budget = float(os.environ.get("DAILY_BUDGET_USD", "75.0"))
    scan_on_start = os.environ.get("AUTOPILOT_SCAN_ON_START", "true").strip().lower() not in ("0", "false", "no")

    tg = TgBotReporter()

    if scan_on_start:
        print(f"[autopilot] 16 ta ferma skanerlanmoqda -> {farms_json}", flush=True)
        report = scan_all_16_farms(farms_json)
        print(report, flush=True)
        tg.send(report)

    if not target_link:
        print(
            "[autopilot] TARGET_LINK hali sozlanmagan. Railway Variables bo'limida TARGET_LINK, "
            "TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TARGET_GROUP_ID va FARM_API_KEY_1..16 ni kiriting.",
            flush=True,
        )
        return

    print(
        f"[autopilot] 24/7 FailoverAutopilot16 ishga tushmoqda | DB: {db_path} | Farms: {farms_json} | Budget: ${daily_budget:.2f}",
        flush=True,
    )
    bot = FailoverAutopilot16(
        db_path=db_path,
        farms_json_path=farms_json,
        target_link=target_link,
        daily_budget_usd=daily_budget,
        tg=tg,
    )
    bot.run_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[autopilot] Fatal error: {exc}", file=sys.stderr, flush=True)
        time.sleep(5)
