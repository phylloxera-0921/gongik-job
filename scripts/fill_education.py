"""지난 공고 기록(data/history.json)에서 학력이 빈 공고에만 학력을 채운다.

- 공고를 새로 더하지 않고, 학력이 아닌 항목은 바꾸지 않는다.
- 공고가 시작한 달을 한 달씩 받아서 공고 번호가 같은 것만 채운다.
- 한 달을 끝낼 때마다 저장해서, 중간에 멈춰도 다음에 실행하면 남은 달부터 이어서 한다.
- 오늘 쓴 요청 수를 data/education-progress.json에 적어서, 하루에 500번을 넘지 않게 한다.
"""

import calendar
import json
import sys
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from try_past_jobs import Client, LimitError, escape, fetch_month

DAILY_LIMIT = 500
# 자동 갱신이 쓸 몫: 하루 3번 x 한 번에 약 5쪽 x 최대 4번 시도
RESERVED = 60
PROGRESS = "data/education-progress.json"


def load_progress():
    """{"doneMonths": 끝낸 달, "emptyIds": API에도 학력이 빈 공고 번호, "requests": 날짜별 요청 수}"""
    try:
        with open(PROGRESS, encoding="utf-8") as file:
            data = json.load(file)
        return {
            "doneMonths": list(data["doneMonths"]),
            "emptyIds": list(data["emptyIds"]),
            "requests": {day: int(count) for day, count in data["requests"].items()},
        }
    except FileNotFoundError:
        return {"doneMonths": [], "emptyIds": [], "requests": {}}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise base.FetchError(f"진행 기록({PROGRESS})을 읽지 못해서 멈췄어요.") from None


def month_of(record):
    return record["startDate"][:7]


def month_range(name):
    year, month = map(int, name.split("-"))
    return f"{name}-01", f"{name}-{calendar.monthrange(year, month)[1]}"


def warn(warnings, text):
    warnings.append(text)
    print("::warning::" + text.replace("%", "%25"), flush=True)


def fill_month(client, name, records, progress, filled, warnings):
    """한 달을 받아 records(그달의 학력이 빈 기록)를 채운다. (표에 넣을 줄, 끝냈는지)를 돌려준다."""
    items, total = fetch_month(client, *month_range(name))
    if not any(base.education_names(item) for item in items):
        # 이대로 두면 그달 공고가 모두 "API에 없음"으로 굳는다
        raise base.FetchError("응답에 학력(acbgCondNmLst)이 하나도 없어요.")
    found = {str(item.get("recrutPblntSn")).strip(): item for item in items}
    count = 0
    for record in records:
        item = found.get(str(record["id"]))
        if item is None:
            continue
        names = base.education_names(item)
        if names:
            record["education"] = names
            filled.append(item)
            count += 1
        elif record["id"] not in progress["emptyIds"]:
            progress["emptyIds"].append(record["id"])

    # 덜 받은 달에 빈 공고가 남았으면 다음에 다시 받는다
    done = len(items) == total or count == len(records)
    if not done:
        warn(warnings, f"{name}: 전체 {total}개 중 {len(items)}개만 받았어요. 다음에 다시 받을게요.")
    state = "끝" if done else "다시 받기"
    return [name, f"{len(records)}개", f"{count}개", f"{len(records) - count}개", state], done


def make_report(rows, warnings, stopped, left, history, progress, filled, usage):
    empty = [record for record in history if not record.get("education")]
    # 다 받아 본 달에서도 못 채운 것만 "API에 없음"으로 센다
    unfilled = [record for record in empty if month_of(record) in progress["doneMonths"]]
    waiting = len(empty) - len(unfilled)

    lines = [f"## 학력을 {len(filled)}개 채웠어요", ""]
    if stopped:
        lines += [f"⚠️ {escape(stopped)}", ""]
    if left:
        lines += [f"**남은 달이 {len(left)}개 있어요 (공고 {waiting}개). 다시 실행하면 이어서 해요.**", ""]
    else:
        lines += ["**모든 달을 끝냈어요. 다시 실행하지 않아도 돼요.**", ""]
    lines += [f"⚠️ {escape(text)}\n" for text in warnings]
    lines += [
        "| 지난 공고 기록 | 개수 |",
        "|---|---|",
        f"| 전체 | {len(history)}개 |",
        f"| 학력 있음 | {len(history) - len(empty)}개 |",
        f"| **API에 없어서 못 채움** | **{len(unfilled)}개** |",
        f"| 아직 확인 전 | {waiting}개 |",
        "",
        usage,
        "",
    ]
    if rows:
        lines += ["| 공고 시작한 달 | 학력이 비었던 공고 | 채움 | 못 채움 | 상태 |", "|---|---|---|---|---|"]
        lines += ["| " + " | ".join(row) + " |" for row in rows] + [""]
    if filled:
        table, notes = base.report_education(filled)
        lines += ["### 이번에 채운 학력", ""] + [f"⚠️ {note}\n" for note in notes] + table
    if unfilled:
        lines += [f"### 못 채운 공고: {len(unfilled)}개", "", "| 기관명 | 제목 | 시작일 | 이유 |", "|---|---|---|---|"]
        for record in unfilled:
            reason = "학력 칸이 비어 있음" if record["id"] in progress["emptyIds"] else "공고가 API에 없음"
            cells = [record["organization"], base.shorten(record["title"]), record["startDate"], reason]
            lines.append("| " + " | ".join(escape(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    key = ""
    try:
        key = base.read_key()
        # 읽은 순서 그대로 다시 저장한다
        history = list(base.load_history().values())
        progress = load_progress()
    except base.FetchError as error:
        reason = base.hide_key(f"{error} (저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    months = {}
    for record in history:
        if not record.get("education") and month_of(record) not in progress["doneMonths"]:
            months.setdefault(month_of(record), []).append(record)

    today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
    used = progress["requests"].get(today, 0)
    client = Client(key, max(0, DAILY_LIMIT - RESERVED - used))
    rows = []
    warnings = []
    filled = []
    stopped = ""
    failed = False
    for name in sorted(months, reverse=True):
        try:
            row, finished = fill_month(client, name, months[name], progress, filled, warnings)
        except base.FetchError as error:
            # 요청 한도 때문에 멈춘 것은 실패가 아니다
            failed = not isinstance(error, LimitError)
            if failed:
                stopped = base.hide_key(f"{name}에서 멈췄어요. {error}", key)
            else:
                stopped = f"오늘 요청이 {DAILY_LIMIT}번을 넘지 않게 {name}에서 멈췄어요. 내일 다시 실행해 주세요."
            print(("::error::" if failed else "::warning::") + stopped.replace("%", "%25"), flush=True)
        else:
            rows.append(row)
            print(" / ".join(row), flush=True)
            if finished:
                progress["doneMonths"] = sorted(progress["doneMonths"] + [name])
            base.save(base.HISTORY, history)
        # 실패한 요청도 하루 한도에 들어가니 멈출 때도 적는다
        progress["requests"][today] = used + client.requests
        base.save(PROGRESS, progress)
        if stopped:
            break

    left = [name for name in months if name not in progress["doneMonths"]]
    usage = (
        f"API 요청 수: 이번에 {client.requests}번, 오늘 앞서 쓴 {used}번, "
        f"자동 갱신 몫 {RESERVED}번 = {client.requests + used + RESERVED}번 (하루 최대 {DAILY_LIMIT}번)"
    )
    report = make_report(rows, warnings, stopped, left, history, progress, filled, usage)
    report = base.hide_key(report, key)
    print(report)
    base.add_summary(report)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
