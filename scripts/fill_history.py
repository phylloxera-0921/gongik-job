"""2024년 12월부터 2026년 12월까지 시작한 지난 공고를 한 달씩 받아 data/history.json에 더한다.

- 조건은 자동 갱신(fetch_jobs.py)과 똑같다.
- 이미 있는 공고 번호는 건드리지 않는다.
- 한 달을 끝낼 때마다 저장하고, 끝낸 달은 data/history-progress.json에 적는다.
  그래서 중간에 멈춰도 다음에 실행하면 남은 달부터 이어서 한다.
"""

import calendar
import json
import sys
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from try_past_jobs import Client, LimitError, escape, fetch_month, reasons_to_skip

FIRST_MONTH = (2024, 12)
LAST_MONTH = (2026, 12)
MAX_REQUESTS = 500
PROGRESS = "data/history-progress.json"
SEARCH_NAME = "남동발전"


def list_months():
    """최근 달부터 오래된 달까지. 예: ["2026-12", "2026-11", ...]"""
    year, month = LAST_MONTH
    months = []
    while (year, month) >= FIRST_MONTH:
        months.append(f"{year}-{month:02d}")
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return months


def month_range(name):
    """그달의 첫날과 마지막 날. 이번 달이면 오늘(한국 날짜)까지"""
    year, month = map(int, name.split("-"))
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
    last = f"{name}-{calendar.monthrange(year, month)[1]}"
    return f"{name}-01", min(last, today)


def load_progress():
    try:
        with open(PROGRESS, encoding="utf-8") as file:
            return list(json.load(file)["doneMonths"])
    except FileNotFoundError:
        return []
    except (ValueError, KeyError, TypeError):
        raise base.FetchError(f"진행 기록({PROGRESS})을 읽지 못해서 멈췄어요.") from None


def pick_jobs(items):
    """조건에 맞는 공고를 분야별로 나눈다. (분야별 공고, 저장할 수 없는 공고 설명)을 돌려준다."""
    good = []
    broken = []
    for item in items:
        if reasons_to_skip(item):
            continue
        try:
            base.make_job(item)
        except base.FetchError as error:
            broken.append(f"{base.shorten(item.get('recrutPbancTtl') or '제목 없음')} ({error})")
        else:
            good.append(item)
    kept = {field: [item for item in good if base.is_field(item, field)] for field in base.FIELD_FILES}
    return kept, broken


def warn(warnings, text):
    warnings.append(text)
    print("::warning::" + text.replace("%", "%25"), flush=True)


def fill_month(client, name, history, warnings):
    """한 달을 받아 history에 더한다. (표에 넣을 줄, 끝냈는지)를 돌려준다."""
    items, total = fetch_month(client, *month_range(name))
    try:
        base.check_codes(items)
    except base.FetchError as error:
        warn(warnings, base.hide_key(f"{name}: {error} 이 달은 저장하지 않았어요.", client.key))
        return [name, f"{total}개", "-", "0개", "저장 안 함"], False

    kept, broken = pick_jobs(items)
    for text in broken:
        warn(warnings, base.hide_key(f"{name}: 저장할 수 없는 공고를 건너뛰었어요. {text}", client.key))

    records = base.update_history({}, kept)
    added = 0
    for record in records:
        if record["id"] not in history:
            history[record["id"]] = record
            added += 1

    # 덜 받은 달은 받은 만큼만 더하고, 다음에 다시 받는다
    done = len(items) == total
    if not done:
        warn(warnings, f"{name}: 전체 {total}개 중 {len(items)}개만 받았어요. 다음에 다시 받을게요.")
    return [name, f"{total}개", f"{len(records)}개", f"{added}개", "끝" if done else "다시 받기"], done


def make_report(rows, warnings, stopped, left, history, requests, added):
    lines = [f"## 지난 공고 {added}개를 새로 더했어요 (기록 전체 {len(history)}개)", ""]
    if stopped:
        lines += [f"⚠️ {escape(stopped)}", ""]
    if left:
        lines += [f"**남은 달이 {len(left)}개 있어요. Run workflow를 다시 누르면 이어서 해요.**", ""]
    else:
        lines += ["**2년치를 모두 끝냈어요. 다시 실행하지 않아도 돼요.**", ""]
    lines += [f"⚠️ {escape(text)}\n" for text in warnings]
    lines += [f"API 요청 수: {requests}번 (한 번 실행에 최대 {MAX_REQUESTS}번)", ""]
    if rows:
        lines += ["| 공고 시작한 달 | 전체 | 조건에 맞음 | 새로 더함 | 상태 |", "|---|---|---|---|---|"]
        lines += ["| " + " | ".join(row) + " |" for row in rows] + [""]

    found = [record for record in history.values() if SEARCH_NAME in record["organization"]]
    found.sort(key=lambda record: record["id"], reverse=True)
    lines += [f"### 기록에 있는 {SEARCH_NAME} 공고: {len(found)}개", ""]
    if found:
        lines += ["| 제목 | 시작일 | 마감일 | 분야 | 고용형태 |", "|---|---|---|---|---|"]
    for record in found:
        cells = [
            base.shorten(record["title"]),
            record["startDate"],
            record["deadline"],
            ", ".join(record["fields"]),
            ", ".join(record["hireTypes"]),
        ]
        lines.append("| " + " | ".join(escape(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    key = ""
    try:
        key = base.read_key()
        history = base.load_history()
        done = load_progress()
    except base.FetchError as error:
        reason = base.hide_key(f"{error} (저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    client = Client(key, MAX_REQUESTS)
    before = len(history)
    rows = []
    warnings = []
    stopped = ""
    failed = False
    for name in list_months():
        if name in done:
            continue
        try:
            row, finished = fill_month(client, name, history, warnings)
        except base.FetchError as error:
            # 요청 한도 때문에 멈춘 것은 실패가 아니다
            failed = not isinstance(error, LimitError)
            stopped = base.hide_key(f"{name}에서 멈췄어요. {error}", key)
            print(("::error::" if failed else "::warning::") + stopped.replace("%", "%25"), flush=True)
            break
        rows.append(row)
        print(" / ".join(row), flush=True)
        if finished:
            done.append(name)
        base.save(base.HISTORY, sorted(history.values(), key=lambda record: record["id"], reverse=True))
        base.save(PROGRESS, {"doneMonths": sorted(done)})

    left = [name for name in list_months() if name not in done]
    report = make_report(rows, warnings, stopped, left, history, client.requests, len(history) - before)
    report = base.hide_key(report, key)
    print(report)
    base.add_summary(report)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
