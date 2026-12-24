"""이 PC에서 다나와를 수집한다. 작업 스케줄러가 하루 4번(07·11·15·18시) 부른다 (2026-12-24~).

GitHub Actions 는 다나와가 러너 접속을 403 으로 막아 12-11 부터 대부분 실패했다 → 수집을 이 PC로 옮기고 워크플로는 껐다.

한 번 실행에: GPU·RAM·SSD 가격 → 오늘 아직 못 받은 하루 수집(가격, 스펙) 순서로 하나씩.
- 하루 수집은 성공하면 그날은 다시 안 한다. 실패하면 다음 시각에 다시 한다.
- 연달아 STOP_AFTER_FAILURES 번 실패하면 막힌 것으로 보고 이번 실행을 끝낸다 (계속 두드리지 않는다).
- 스펙은 평소 새 상품·못 받은 상품만, FULL_SPEC_DAY 요일에만 전체를 다시 받는다 (이 PC 주소 하나로 나가므로 요청을 줄임).

기록: .local/logs/<날짜>.log, .local/done.json (오늘 끝난 수집)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
KST = timezone(timedelta(hours=9))
STOP_AFTER_FAILURES = 2
FULL_SPEC_DAY = {"monitor": 0, "tv": 1, "keyboard": 2, "laptop": 3, "components": 4}   # 월=0
PARTS = ["cpu", "motherboard", "hdd", "cooler", "case", "power"]
LIST_OPTIONS = ["--fail-on-empty", "--fetcher", "requests", "--max-pages", "100", "--delay", "0.1"]


@dataclass
class Job:
    name: str
    message: str
    commands: list[list[str]]
    paths: list[str]
    optional: list[list[str]] = field(default_factory=list)   # 실패해도 위 결과는 저장하는 추가 명령


def price_paths(slug: str) -> list[str]:
    return [f"data/latest/{slug}.csv", f"data/history/{slug}_price_history.csv",
            f"data/new_products/{slug}.csv", f"data/state/known_products/{slug}.csv"]


def list_job(name: str, message: str, slugs: list[str], **extra) -> Job:
    chosen = [arg for slug in slugs for arg in ("--category", slug)]
    paths = [path for slug in slugs for path in price_paths(slug)] + extra.pop("paths", [])
    return Job(name, message, [["scripts/crawl_danawa.py", *chosen, *LIST_OPTIONS, "--skip-combined"],
                               ["scripts/update_new_products.py", *chosen]], paths, **extra)


def spec_job(slug: str, weekday: int) -> Job:
    command = [f"scripts/crawl_{slug}_specs.py", "--workers", "6", "--timeout", "20", "--retries", "2",
               "--fail-on-error", "--max-error-share", "0.05"]
    if weekday != FULL_SPEC_DAY[slug]:
        command.append("--only-missing")
    return Job(f"{slug}-specs", f"Update {slug} specs CSV", [command], [f"data/specs/{slug}_specs.csv"])


def daily_jobs(weekday: int) -> list[Job]:
    """하루 한 번 수집할 것들. 모니터 신제품 판정이 스펙(등록년월)을 보므로 스펙은 매일 새 상품만이라도 받는다."""
    jobs = [
        list_job("monitor-prices", "Update monitor price CSV", ["monitor"],
                 optional=[["scripts/crawl_danawa.py", "--category", "monitor", "--add-delivery", *LIST_OPTIONS]],
                 paths=["data/latest/monitor_ship.csv", "data/history/monitor_ship_price_history.csv"]),
        Job("monitor-miniled-prices", "Update monitor Mini LED price CSV",
            [["scripts/crawl_danawa.py", "--category", "monitor_miniled", *LIST_OPTIONS, "--skip-combined"]],
            ["data/latest/monitor_miniled.csv", "data/history/monitor_miniled_price_history.csv"]),
        list_job("keyboard-prices", "Update keyboard price CSV", ["keyboard"]),
        Job("laptop-prices", "Update laptop price CSV",
            [["scripts/crawl_laptop_prices.py", "--fail-on-empty", "--max-pages-per-maker", "2", "--workers", "6", "--delay", "0.1"],
             ["scripts/update_new_products.py", "--category", "laptop"]], price_paths("laptop")),
        list_job("tv-prices", "Update TV price CSV", ["tv"]),
        list_job("parts-prices", "Update PC parts price CSV", PARTS,
                 optional=[["scripts/fill_catalog_variant_images.py", *[a for s in PARTS for a in ("--category", s)], "--limit", "200"]],
                 paths=[f"data/catalog/{slug}.csv" for slug in PARTS]),
        *[spec_job(slug, weekday) for slug in ("monitor", "keyboard", "tv", "laptop")],
    ]
    if weekday == FULL_SPEC_DAY["components"]:   # 새로 나온 상품은 가격 수집 때마다 *_specs_new.csv 로 받는다
        jobs.append(Job("component-specs", "Update component specs CSV",
                        [["scripts/crawl_component_specs.py", "--category", slug, "--workers", "6", "--timeout", "20",
                          "--retries", "2", "--fail-on-error", "--max-error-share", "0.05"] for slug in ("gpu", "ram", "ssd")],
                        [f"data/specs/{slug}_specs.csv" for slug in ("gpu", "ram", "ssd")]))
    return jobs


def log(text: str) -> None:
    print(f"[{datetime.now(KST):%H:%M:%S}] {text}", flush=True)


def run(command: list[str]) -> int:
    log("+ " + " ".join(command))
    output = sys.stdout if sys.stdout is not sys.__stdout__ else None
    return subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=output).returncode


def python(command: list[str]) -> int:
    return run([sys.executable, *command])


def commit_and_push(job: Job) -> bool:
    paths = [path for path in job.paths if (ROOT / path).exists()]
    run(["git", "add", "--", *paths])
    if run(["git", "diff", "--cached", "--quiet"]) == 0:
        log(f"{job.name}: no changes")
        return True
    if run(["git", "commit", "-q", "-m", job.message]) != 0:
        return False
    return push()


def push() -> bool:
    for attempt in range(1, 4):
        run(["git", "pull", "-q", "--rebase", "--autostash", "origin", "main"])
        if run(["git", "push", "-q", "origin", "HEAD:main"]) == 0:
            return True
        time.sleep(10 * attempt)
    return False


def run_job(job: Job) -> bool:
    ok = all(python(command) == 0 for command in job.commands)
    if not ok:
        # 반쯤 쓴 파일이 다음 수집의 커밋에 섞이지 않게 되돌린다 (이 폴더는 수집 전용)
        run(["git", "checkout", "-q", "--", "data"])
        return False
    for command in job.optional:
        if python(command) != 0:
            log(f"{job.name}: optional step failed, keeping the main result")
    return commit_and_push(job)


def read_done(path: Path, day: str) -> list[str]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return saved.get("done", []) if saved.get("day") == day else []


def collect(jobs: list[Job], done_path: Path, day: str, runner: Callable[[Job], bool], failures: int = 0) -> list[str]:
    """오늘 안 끝난 수집을 차례로. 실패한 이름들을 돌려준다."""
    done, failed = read_done(done_path, day), []
    for job in jobs:
        if job.name in done:
            continue
        if failures >= STOP_AFTER_FAILURES:
            log("several crawls in a row failed - Danawa may be blocking; stopping until the next run")
            failed.append("(stopped)")
            break
        started = time.monotonic()
        if runner(job):
            failures = 0
            done.append(job.name)
            done_path.parent.mkdir(parents=True, exist_ok=True)
            done_path.write_text(json.dumps({"day": day, "done": done}), encoding="utf-8")
            log(f"OK {job.name} ({time.monotonic() - started:.0f}s)")
        else:
            failures += 1
            failed.append(job.name)
            log(f"FAILED {job.name} ({time.monotonic() - started:.0f}s)")
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", action="store_true", help="Write output to .local/logs/<day>.log (used by the scheduled task).")
    args = parser.parse_args()
    os.environ.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    now = datetime.now(KST)
    day = now.date().isoformat()
    if args.log:
        logs = LOCAL / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        for old in sorted(logs.glob("*.log"))[:-30]:
            old.unlink()
        stream = (logs / f"{day}.log").open("a", encoding="utf-8")
        sys.stdout = sys.stderr = stream   # 자식 프로세스 출력은 run() 이 같은 파일로 넘긴다 (숨은 창이라 콘솔이 없음)
    log(f"=== start {now:%Y-%m-%d %H:%M}")
    push()   # 지난번에 못 올린 커밋이 있으면 올리고, 최신으로 맞춘다
    parts_ok = python(["scripts/run_hourly_component_prices.py", "--once"]) == 0
    log("OK gpu/ram/ssd prices" if parts_ok else "FAILED gpu/ram/ssd prices")
    failed = [] if parts_ok else ["gpu/ram/ssd prices"]
    failed += collect(daily_jobs(now.weekday()), LOCAL / "done.json", day, run_job, failures=0 if parts_ok else 1)
    log("=== finished" + (f", failed: {', '.join(failed)}" if failed else ", all good"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
