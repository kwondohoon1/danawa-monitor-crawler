"""Stay alive around the clock and crawl GPU/RAM/SSD prices at the top of every hour 07:00-18:00 KST.

GitHub's scheduled runs start hours late (the first morning run often after 09:00), so the runner
never stops: it waits for each hour itself, keeps waiting through the night for tomorrow's 07:00,
and hands over to a fresh run (workflow_dispatch) shortly before the 6-hour job limit.
The schedule is only a watchdog that restarts the chain if it ever breaks.
"""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time
from datetime import timedelta


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from danawa_crawler.hourly_prices import (  # noqa: E402
    HOURLY_CATEGORIES,
    current_slot,
    next_collection,
    now_kst,
    prune_old_days,
    record_hour,
    slot_done,
    update_readme,
)
from danawa_crawler.component_specs import crawl_missing_specs  # noqa: E402
from danawa_crawler.daily_watchdog import retry_failed_daily_runs  # noqa: E402
from danawa_crawler.open_market import collect_open_market  # noqa: E402
from danawa_crawler.price_outliers import fix_price_outliers  # noqa: E402

WATCHDOG_EVERY = 15 * 60  # 다음 수집을 기다리는 동안 이 간격(초)으로 하루 수집 실패를 확인


def run(command: list[str], check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=check)


def crawl(categories: list[str]) -> bool:
    args = [arg for category in categories for arg in ("--category", category)]
    for attempt in range(1, 3):
        result = run(
            [sys.executable, "scripts/crawl_danawa.py", *args, "--fail-on-empty", "--fetcher", "requests",
             "--max-pages", "100", "--delay", "0.1", "--skip-combined"],
            check=False,
        )
        if result.returncode == 0:
            run([sys.executable, "scripts/update_new_products.py", *args])
            return True
        print(f"crawl failed (attempt {attempt}, exit {result.returncode})", flush=True)
        time.sleep(60)
    return False


def commit_and_push(categories: list[str], message: str) -> None:
    # data/state/listings_seen.csv·eleven_stores.csv: 사기 의심 판매 거르기의 '처음 본 날'·11번가 상점 기록.
    # 빠져 있던 11-02~11-20 동안 매 실행 11-02 상태로 돌아갔고, 커밋 안 된 변경 때문에 pull --rebase 가 거부돼
    # 다른 수집이 먼저 푸시한 날엔 작업이 죽었다.
    paths = ["README.md", "data/hourly", "data/state/listings_seen.csv", "data/state/eleven_stores.csv"]
    for category in categories:
        paths += [
            f"data/latest/{category}.csv",
            f"data/latest/{category}_open.csv",
            f"data/specs/{category}_specs_new.csv",
            f"data/history/{category}_price_history.csv",
            f"data/new_products/{category}.csv",
            f"data/state/known_products/{category}.csv",
        ]
        # 부품 카탈로그(사진 주소·스펙 요약) — 쓰기에 실패했으면 파일이 없을 수 있어 있을 때만
        if (ROOT / f"data/catalog/{category}.csv").exists():
            paths.append(f"data/catalog/{category}.csv")
    run(["git", "add", "-A", "--", *paths])
    if run(["git", "diff", "--cached", "--quiet"], check=False).returncode == 0:
        print("No CSV changes", flush=True)
        return
    run(["git", "commit", "-m", message])
    for attempt in range(1, 6):
        run(["git", "pull", "--rebase", "--autostash", "origin", "main"], check=False)  # 남은 변경이 있어도 당겨 받음
        if run(["git", "push"], check=False).returncode == 0:
            return
        time.sleep(10 * attempt)
    raise RuntimeError("git push failed")


def collect(day: str, hour: int, categories: list[str], use_git: bool) -> bool:
    collected_at = now_kst().isoformat(timespec="seconds")
    if not crawl(categories):
        print(f"{day} {hour:02d}:00 crawl failed; will retry at the next hour", flush=True)
        return False
    output_dir = ROOT / "data"
    for category in categories:
        try:
            # 오늘 다나와에 새로 등록된 상품의 스펙 (전체 스펙 수집은 하루 한 번이라 그 전까지 비어 있음)
            fetched = crawl_missing_specs(output_dir, category)
            if fetched:
                print(f"{category}: fetched specs for {fetched} new products", flush=True)
        except Exception as error:
            print(f"{category} new product specs failed: {error}", flush=True)
    try:
        # 판매처 한 곳의 비정상 최저가(사기 의심)를 쇼핑몰별 가격으로 바로잡는다. 실패해도 수집은 계속
        fix_price_outliers(output_dir, day, hour, categories)
    except Exception as error:
        print(f"price outlier check failed: {error}", flush=True)
    try:
        # 현금몰을 뺀(오픈마켓+백화점·종합몰) 최저가와 배송비. 실패해도 수집은 계속
        collect_open_market(output_dir, day, hour, categories)
    except Exception as error:
        print(f"open-market prices failed: {error}", flush=True)
    record_hour(output_dir, day, hour, collected_at, categories)
    removed = prune_old_days(output_dir, day)
    if removed:
        print("removed old hourly folders:", ", ".join(removed), flush=True)
    update_readme(ROOT / "README.md", output_dir, day)
    if use_git:
        commit_and_push(categories, f"Update GPU RAM SSD price CSV {day} {hour:02d}:00")
    return True


def finished(failed: list[str], collected: int) -> int:
    """이 실행 중 수집에 실패한 시간이 있으면 실패(1)로 끝낸다. 다음 실행으로 넘기기(hand_over)는 이미 끝난 뒤라
    체인은 그대로 이어진다. (2026-11-24~ 목록 수집이 매번 실패했는데 작업은 '성공'으로 끝나서 1주일 동안 몰랐다)"""
    if failed:
        print(f"::error::Danawa crawl failed for {', '.join(failed)}", flush=True)
        return 1
    if not collected:   # 밤에 다음 실행으로 넘기기만 한 실행 — '성공'이어도 가격을 받은 게 아니다
        print("::notice::No prices were collected in this run (nothing was due)", flush=True)
    return 0


def daily_watchdog() -> None:
    # 하루 한 번 도는 수집(모니터 가격 등)이 오늘 실패했으면 다시 실행. 실패해도 매시 수집은 계속
    try:
        retry_failed_daily_runs(ROOT)
    except Exception as error:
        print(f"daily watchdog failed: {error}", flush=True)


def sleep_with_watchdog(seconds: float, use_git: bool) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while end - time.monotonic() > 0:
        if use_git:
            daily_watchdog()
        time.sleep(min(WATCHDOG_EVERY, max(0.0, end - time.monotonic())))


def hand_over() -> None:
    workflow = os.environ.get("HOURLY_WORKFLOW_FILE", "update-component-prices.yml")
    run(["gh", "workflow", "run", workflow, "--ref", "main"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", action="append", choices=HOURLY_CATEGORIES)
    parser.add_argument("--max-minutes", type=int, default=330, help="Hand over to a new run after this long.")
    parser.add_argument("--once", action="store_true", help="Collect the current hour (if due) and exit.")
    parser.add_argument("--no-git", action="store_true", help="Do not pull, commit, push or hand over.")
    args = parser.parse_args()

    categories = args.category or list(HOURLY_CATEGORIES)
    use_git = not args.no_git
    deadline = now_kst() + timedelta(minutes=args.max_minutes)
    failed: list[str] = []
    collected = 0

    while True:
        now = now_kst()
        day, hour = now.date().isoformat(), current_slot(now)
        if hour is not None:
            if use_git:
                run(["git", "pull", "--rebase", "--autostash", "origin", "main"], check=False)
            if slot_done(ROOT / "data", day, hour, categories):
                print(f"{day} {hour:02d}:00 already collected", flush=True)
            else:
                if collect(day, hour, categories, use_git) is False:
                    failed.append(f"{day} {hour:02d}:00")
                else:
                    collected += 1
                if not args.once and current_slot(now_kst()) not in (None, hour):
                    # 수집이 다음 정각을 넘겨 끝났으면 그 시간 몫을 바로 수집
                    # (아래 next_collection 은 이미 지난 정각을 건너뛰어 그 시간이 통째로 빠졌다)
                    continue

        if args.once:
            return finished(failed, collected)
        upcoming = next_collection(now_kst())
        if not use_git and upcoming.date() != now_kst().date():
            print("Today's 07:00-18:00 window is finished", flush=True)
            return finished(failed, collected)
        if upcoming + timedelta(minutes=10) > deadline:
            # 다음 수집이 이 실행의 시간 안에 안 들어오면, 시간 한도 직전까지 기다렸다가 새 실행에 넘긴다
            # (밤새 체인을 이어 다음 날 07:00 에 이미 떠 있도록 — GitHub 예약 실행은 몇 시간씩 늦게 옴)
            hand_at = deadline - timedelta(minutes=5)
            wait = (hand_at - now_kst()).total_seconds()
            if wait > 0:
                print(f"Next collection {upcoming:%m-%d %H:%M}; waiting {wait / 60:.0f} min, then handing over", flush=True)
                sleep_with_watchdog(wait, use_git)   # 밤 사이 이른 아침 하루 수집(04~08시 예약)도 챙김
            print(f"Handing over before {upcoming:%m-%d %H:%M} (job time limit)", flush=True)
            if use_git:
                hand_over()
            return finished(failed, collected)
        wait = (upcoming - now_kst()).total_seconds()
        print(f"Sleeping {wait / 60:.1f} min until {upcoming:%Y-%m-%d %H:%M} KST", flush=True)
        sleep_with_watchdog(max(0, wait) + 5, use_git)


if __name__ == "__main__":
    raise SystemExit(main())
