"""2024년 1월 1일부터 시작해 2026년 12월 23일까지 마감한 공고 중, 빠진 것만 data/history.json에 더한다.

- API의 날짜 조건은 시작일과 마감일을 함께 본다. 한 달씩 조회하면 다음 달에 마감하는 공고가 빠진다.
  그래서 전체를 한 기간으로 잡고 쪽을 끝까지 넘긴다.
- 조건은 자동 갱신(fetch_jobs.py)과 똑같다. 이미 있는 공고는 새 분야 이름만 더한다.
- 분야가 새로 생기거나 시작하는 날(START)을 바꾸면 처음부터 다시 받는다.
- 한 쪽을 끝낼 때마다 저장하고, 끝낸 위치를 data/history-progress.json에 적어서 다음에 이어서 한다.
- 다 받으면 검증까지 통과해야 끝났다고 한다.
"""

import json
import math
import sys
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from check_institution import SearchClient, search, text
from try_past_jobs import LimitError, escape, in_month, reasons_to_skip

START = "2024-01-01"
OLD_START = "2024-12-01"  # 진행 기록에 시작하는 날이 없으면 이날부터 받은 것이다
# 이날 뒤에 마감하는 공고는 자동 갱신이 기록하고 있다. 날짜를 고정해야 며칠에 나눠 받아도 쪽이 밀리지 않는다
END = "2026-12-23"
PAGE_SIZES = [500, base.ROWS]  # 큰 쪽부터 해 보고, 안 되면 원래 크기로
DAILY_LIMIT = 1000  # API의 하루 호출 한도
RESERVED = 400  # 자동 갱신과 채용분야 채우기(fill_positions.py)가 쓸 몫
PROGRESS = "data/history-progress.json"

# 검증: 기관별로 따로 조회해서 기록과 비교할 기관
CHECK_NAMES = ["동서발전", "남동발전", "석유공사", "에너지공단"]
# 검증: 기록에서 빠졌던 동서발전 공고 7개의 시작일
EWP_DAYS = [
    "2026-11-17",
    "2026-08-26",
    "2026-07-29",
    "2026-03-25",
    "2026-01-28",
    "2025-10-24",
    "2025-07-22",
]


def load_progress():
    """pageSize: 한 쪽 크기, nextPage: 다음에 받을 쪽, total: 전체 개수, seenIds: 받은 공고 번호,
    codes: 검증할 기관의 코드, finished: 다 받았는지, requests: 날짜별 요청 수,
    fields: 받은 분야, start: 받기 시작한 날"""
    try:
        with open(PROGRESS, encoding="utf-8") as file:
            data = json.load(file)
        progress = {
            "pageSize": int(data["pageSize"]),
            "nextPage": int(data["nextPage"]),
            "total": int(data["total"]),
            "finished": bool(data["finished"]),
            "requests": {day: int(count) for day, count in data["requests"].items()},
            "codes": {name: list(codes) for name, codes in data["codes"].items()},
            "seenIds": list(data["seenIds"]),
            "fields": list(data.get("fields", ["기계", "전기·전자", "화학", "건설"])),
            "start": str(data.get("start", OLD_START)),
        }
        if set(base.FIELD_FILES) - set(progress["fields"]) or progress["start"] != START:
            progress.update(
                nextPage=1, total=0, finished=False, seenIds=[], fields=list(base.FIELD_FILES), start=START
            )
        return progress
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise base.FetchError(f"진행 기록({PROGRESS})을 읽지 못해서 멈췄어요.") from None


def warn(warnings, message):
    warnings.append(message)
    print("::warning::" + message.replace("%", "%25"), flush=True)


def get_page(client, page, size):
    """한 쪽을 받아 (공고 목록, 전체 개수)를 돌려준다."""
    client.conditions = {"ongoingYn": "N", "numOfRows": size}
    data = client.get_page(page, START, END)
    items = base.read_items(data, page)
    names = {name for item in items for name in item}
    missing = [name for name in [*base.FIELDS, "pblntInstCd", "acbgCondNmLst"] if name not in names]
    if missing:
        raise base.FetchError(f"예상한 항목이 응답에 없어요: {', '.join(missing)}")
    if not all(in_month(item, START, END) for item in items):
        raise base.FetchError("날짜 조건이 안 먹혔어요. 기간 밖에 시작한 공고가 섞여 있어요.")
    try:
        return items, int(data["totalCount"])
    except (KeyError, TypeError, ValueError):
        raise base.FetchError("응답에서 전체 공고 수(totalCount)를 읽지 못했어요.") from None


def get_first_page(client, warnings):
    """받을 수 있는 쪽 크기를 정한다. (공고 목록, 전체 개수, 쪽 크기)를 돌려준다."""
    for size in PAGE_SIZES:
        try:
            items, total = get_page(client, 1, size)
        except LimitError:
            raise
        except base.FetchError as error:
            if size == PAGE_SIZES[-1]:
                raise
            warn(warnings, base.hide_key(f"한 번에 {size}개씩은 못 받아서 줄였어요. ({error})", client.key))
            continue
        # 서버가 더 적게 주면 그 크기에 맞춘다
        return items, total, size if len(items) == min(size, total) else len(items)


def add_missing(items, history, warnings):
    """조건에 맞고 기록에 없는 공고를 더한다. 이미 있으면 빠진 분야 이름만 더한다. (더한 공고, 분야만 더한 공고) 개수를 돌려준다."""
    try:
        base.check_codes(items)
    except base.FetchError:
        # 몇 개 없는 마지막 쪽에는 신입이나 정규직이 하나도 없을 수 있다
        if len(items) >= base.ROWS:
            raise

    good = []
    for item in items:
        if reasons_to_skip(item):
            continue
        try:
            base.make_job(item)
        except base.FetchError as error:
            title = base.shorten(item.get("recrutPbancTtl") or "제목 없음")
            warn(warnings, f"저장할 수 없는 공고를 건너뛰었어요. {title} ({error})")
        else:
            good.append(item)
    kept = {field: [item for item in good if base.is_field(item, field)] for field in base.FIELD_FILES}

    added = 0
    marked = 0
    for record in base.update_history({}, kept):
        if record["id"] not in history:
            history[record["id"]] = record
            added += 1
        elif set(record["fields"]) - set(history[record["id"]]["fields"]):
            old = history[record["id"]]
            names = {*old["fields"], *record["fields"]}
            old["fields"] = [field for field in base.FIELD_FILES if field in names]
            marked += 1
    return added, marked


def receive(client, progress, history, warnings, save_all):
    """남은 쪽을 끝까지 받는다. 한 쪽마다 저장한다."""
    seen = set(progress["seenIds"])
    while not progress["finished"]:
        page = progress["nextPage"]
        if page == 1:
            items, total, progress["pageSize"] = get_first_page(client, warnings)
        else:
            items, total = get_page(client, page, progress["pageSize"])
            if total != progress["total"]:
                warn(warnings, f"받는 동안 전체 개수가 {progress['total']}개에서 {total}개로 바뀌었어요.")

        added, marked = add_missing(items, history, warnings)
        for item in items:
            seen.add(text(item, "recrutPblntSn"))
            for name in CHECK_NAMES:
                code = text(item, "pblntInstCd")
                if name in text(item, "instNm") and code and code not in progress["codes"].get(name, []):
                    progress["codes"].setdefault(name, []).append(code)

        pages = math.ceil(total / progress["pageSize"])
        print(f"{page}/{pages}쪽: {len(items)}개 받음, {added}개 새로 더함, {marked}개에 분야 이름 더함", flush=True)
        progress.update(total=total, nextPage=page + 1, seenIds=sorted(seen))
        if page >= pages:
            if len(seen) < total:
                # 쪽 사이에서 빠진 공고가 있다. 처음부터 다시 받아 채운다
                progress["nextPage"] = 1
                save_all()
                raise base.FetchError(
                    f"끝까지 넘겼는데 전체 {total}개 중 {len(seen)}개만 받았어요. 다시 실행하면 처음부터 다시 받아요."
                )
            progress.update(finished=True, seenIds=[])
        save_all()


def count_field(history, field):
    return sum(field in record["fields"] for record in history.values())


def crossing(history):
    """이번 조회 기간에 마감한 기록 중 시작한 달과 마감한 달이 다른 것.

    자동 갱신이 넣은 진행 중인 공고까지 세면 항상 1개 이상이라 검증이 안 된다.
    """
    return [
        record
        for record in history.values()
        if record["deadline"] <= END and record["startDate"][:7] != record["deadline"][:7]
    ]


def count_months(history):
    """START가 있는 해의 달마다 접수를 시작한 기록이 몇 개인지. API에 옛날 공고가 없으면 여기서 보인다."""
    year = START[:4]
    counts = [sum(record["startDate"].startswith(f"{year}-{month:02d}") for record in history.values()) for month in range(1, 13)]
    return [
        f"### {year}년에 시작한 기록: {sum(counts)}개",
        "",
        "| " + " | ".join(f"{month}월" for month in range(1, 13)) + " |",
        "|" + "---|" * 12,
        "| " + " | ".join(str(count) for count in counts) + " |",
        "",
    ]


def verify(client, progress, history, today):
    """(보고서 줄, 모두 통과했는지)를 돌려준다."""
    checks = []

    days = {record["startDate"] for record in history.values() if "동서발전" in record["organization"]}
    lost = [day for day in EWP_DAYS if day not in days]
    result = f"{len(EWP_DAYS) - len(lost)}개 들어옴" + (f" (없는 공고의 시작일: {', '.join(lost)})" if lost else "")
    checks.append(("동서발전 7개가 모두 들어왔는지", result, not lost))

    missing = []
    for name in CHECK_NAMES:
        items = {}
        for code in progress["codes"].get(name, []):
            found, total = search(
                client,
                START,
                today,
                {"ongoingYn": "N", "pblntInstCd": code},
                lambda item: text(item, "pblntInstCd") == code,
            )
            if len(found) != total:
                raise base.FetchError(f"{name} 공고를 다 받지 못했어요. (전체 {total}개 중 {len(found)}개)")
            items.update({text(item, "recrutPblntSn"): item for item in found})
        fit = {number: item for number, item in items.items() if not reasons_to_skip(item)}
        gone = [item for number, item in fit.items() if number not in {str(key) for key in history}]
        missing += gone
        result = f"API {len(items)}개 중 조건에 맞는 {len(fit)}개, 기록에서 빠진 것 {len(gone)}개"
        if not items:
            result = "공고를 찾지 못해서 비교하지 못함"
        checks.append((f"{name}: 따로 조회해서 비교", result, bool(items) and not gone))

    count = len(crossing(history))
    checks.append(("시작한 달과 마감한 달이 다른 공고", f"{count}개", count > 0))

    lines = ["### 검증", "", "| 확인한 것 | 결과 | 통과 |", "|---|---|---|"]
    lines += [f"| {name} | {result} | {'✅' if ok else '❌'} |" for name, result, ok in checks] + [""]
    if missing:
        lines += ["#### 조건에 맞는데 기록에 없는 공고", "", "| 기관명 | 제목 | 시작일 |", "|---|---|---|"]
        for item in missing:
            cells = [base.shorten(text(item, name)) for name in ("instNm", "recrutPbancTtl", "pbancBgngYmd")]
            lines.append("| " + " | ".join(escape(cell) for cell in cells) + " |")
        lines.append("")
    return lines, all(ok for _, _, ok in checks)


def main():
    key = ""
    try:
        key = base.read_key()
        history = base.load_history()
        progress = load_progress()
    except base.FetchError as error:
        reason = base.hide_key(f"{error} (저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
    used = progress["requests"].get(today, 0)
    client = SearchClient(key, max(0, DAILY_LIMIT - RESERVED - used))
    before = len(history)
    before_fields = {field: count_field(history, field) for field in base.FIELD_FILES}
    warnings = []
    checks = []
    failed = False

    def save_all():
        progress["requests"][today] = used + client.requests
        base.save(base.HISTORY, sorted(history.values(), key=lambda record: record["id"], reverse=True))
        base.save(PROGRESS, progress)

    try:
        receive(client, progress, history, warnings, save_all)
        checks, passed = verify(client, progress, history, today)
        failed = not passed
        title = "✅ 다 받았고 검증도 모두 통과했어요" if passed else "❌ 다 받았지만 검증에서 문제를 찾았어요"
        note = "다시 실행하지 않아도 돼요." if passed else "아래 검증 표의 ❌를 확인해 주세요."
    except LimitError:
        title = "⏸️ 아직 안 끝났어요"
        note = f"오늘 요청이 {DAILY_LIMIT}번을 넘지 않게 멈췄어요. 내일 다시 실행하면 이어서 해요."
    except base.FetchError as error:
        failed = True
        title = "❌ 아직 안 끝났어요"
        note = f"{error} 다시 실행하면 이어서 해요."
    # 실패한 요청도 하루 한도에 들어가니 멈췄을 때도 적는다
    save_all()

    note = base.hide_key(note, key)
    if failed:
        print("::error::" + f"{title} / {note}".replace("%", "%25"))
    pages = math.ceil(progress["total"] / progress["pageSize"]) if progress["total"] else 0
    place = "모두 받음" if progress["finished"] else f"{progress['nextPage'] - 1}쪽까지 받음 (전체 {pages or '?'}쪽)"
    lines = [f"## {title}", "", f"**{escape(note)}**", ""]
    lines += [f"⚠️ {escape(warning)}\n" for warning in warnings]
    lines += [
        "| 항목 | 결과 |",
        "|---|---|",
        f"| 이번에 새로 더한 공고 | {len(history) - before}개 |",
        f"| 기록 전체 | {len(history)}개 |",
        *(f"| {field} 기록 | {before_fields[field]}개 → {count_field(history, field)}개 |" for field in base.FIELD_FILES),
        f"| 기간 안의 전체 공고 (조건 상관없이) | {progress['total']}개 |",
        f"| 받은 위치 | {place} |",
        f"| 시작한 달과 마감한 달이 다른 공고 | {len(crossing(history))}개 |",
        "",
        *count_months(history),
        *checks,
        f"API 요청 수: 이번에 {client.requests}번, 오늘 앞서 쓴 {used}번, "
        f"자동 갱신 몫 {RESERVED}번 = {client.requests + used + RESERVED}번 (하루 최대 {DAILY_LIMIT}번)",
    ]
    report = base.hide_key("\n".join(lines) + "\n", key)
    print(report)
    base.add_summary(report)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
