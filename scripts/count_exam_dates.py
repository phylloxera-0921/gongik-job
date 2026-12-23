"""최근 1년 공고 중 전형 절차 글에 필기시험 날짜가 있는 것이 몇 개인지 센다. 파일은 저장하지 않는다.

- 목록 조회의 전형 절차 글(scrnprcdrMthdExpln)만 본다. 공고를 고르는 조건은 자동 갱신과 똑같다.
- "필기"가 있는 줄에 연·월·일이 모두 적힌 날짜만 인정한다. 연도가 없으면 짐작하지 않는다.
- 그 날짜가 발표, 서류, 면접 등의 날짜일 수 있으면 인정하지 않고 따로 보여준다.
- 필기일이 접수 마감일보다 빠르면 의심 목록으로 나눈다.
"""

import math
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import fetch_jobs as base
from fill_history import DAILY_LIMIT, RESERVED, load_progress
from try_exam_dates import ExamClient
from try_past_jobs import escape, reasons_to_skip

TEXT = "scrnprcdrMthdExpln"
WORD = "필기"
MAX_REQUESTS = 200
PAGE_SIZE = 500
EXAMPLES = 30

# 2026.12.19 / 2026년 12월 19일 / 2026-12-19 / '26.12.19 / 26.12.19
FULL_DATE = re.compile(
    r"(?<![\d.])(20\d\d|['‘’`]?2\d)\s*[.년/-]\s*(1[0-2]|0?[1-9])\s*[.월/-]\s*(3[01]|[12]\d|0?[1-9])(?!\d)"
)
# 연도 없이 월·일만 적힌 모양. "2.5~3배수", "2.5점" 같은 숫자는 뺀다
SHORT_DATE = re.compile(
    r"(?<![\d.])(?:1[0-2]|0?[1-9])\s*[.월/]\s*(?:3[01]|[12]\d|0?[1-9])(?!\d)"
    r"(?!\s*(?:[~∼～〜-]\s*[\d.]+\s*)?(?:배|점|%|명|:|문항|시간|분))"
)
# 날짜 앞 설명에 이 말이 있으면 필기시험을 보는 날이 아닐 수 있다
OTHER_WORDS = re.compile(
    r"발표|합격|결과|서류|면접|실기|접수|제출|등록|공고|공지|안내|게시|수험표|응시표|이의|신체검사|임용|입사|기준|이후|이전|까지|면제|유효"
)
ARROWS = re.compile(r"[→⇒➔➡▶▷►>|]")


def read_date(match):
    """찾은 글자를 날짜로 바꾼다. 2월 30일처럼 없는 날짜면 None"""
    year = int(match[1].lstrip("'‘’`"))
    try:
        return date(year if year > 99 else 2000 + year, int(match[2]), int(match[3]))
    except ValueError:
        return None


def read_line(line):
    """"필기"가 있는 한 줄에서 (필기시험 날짜들, 결과)를 돌려준다."""
    matches = [match for match in FULL_DATE.finditer(line) if read_date(match)]
    if not matches:
        return [], "연도 없이 월·일만" if SHORT_DATE.search(line) else "날짜 없음"

    ends = [match.end() for match in matches]
    starts = [match.start() for match in matches]
    before = [line[start:end] for start, end in zip([0, *ends], starts)]
    # "2026.4.25 필기시험"처럼 날짜를 먼저 쓴 줄은 날짜 뒤의 설명을 본다
    if WORD not in before[0] and not OTHER_WORDS.search(before[0]):
        labels = [ARROWS.split(line[start:end])[0] for start, end in zip(ends, [*starts[1:], len(line)])]
    else:
        labels = [ARROWS.split(label)[-1] for label in before]
    found = [
        read_date(match)
        for match, label in zip(matches, labels)
        if WORD in label and not OTHER_WORDS.search(label) and not SHORT_DATE.search(label)
    ]
    return found, "인정" if found else "다른 날짜이거나 헷갈림"


def read_text(text):
    """전형 절차 글 전체에서 (필기시험 날짜들, 결과, [(결과, 줄)])을 돌려준다."""
    if not text.strip():
        return [], "전형 절차 글이 비어 있음", []
    lines = [line.strip() for line in text.splitlines() if WORD in line]
    if not lines:
        return [], "'필기'라는 말이 없음", []
    dates = set()
    results = []
    for line in lines:
        found, result = read_line(line)
        dates.update(found)
        results.append((result, line))
    kinds = {result for result, _ in results}
    order = ["인정", "다른 날짜이거나 헷갈림", "연도 없이 월·일만", "날짜 없음"]
    return sorted(dates), next(kind for kind in order if kind in kinds), results


def fetch(client, conditions, label):
    """조건에 맞는 공고를 끝 쪽까지 받는다."""
    client.url = base.API_URL
    items = {}
    page = pages = 1
    while page <= pages:
        client.conditions = {"numOfRows": PAGE_SIZE, "pageNo": page, **conditions}
        data = client.get_page(page, "", "")
        found = base.read_items(data, page)
        if page == 1:
            names = {name for item in found for name in item}
            missing = [name for name in [*base.FIELDS, TEXT] if name not in names]
            if missing:
                raise base.FetchError(f"예상한 항목이 응답에 없어요: {', '.join(missing)}")
            try:
                total = int(data["totalCount"])
            except (KeyError, TypeError, ValueError):
                raise base.FetchError("응답에서 전체 공고 수(totalCount)를 읽지 못했어요.") from None
            pages = math.ceil(total / len(found))
            if pages - 1 > client.max_requests - client.requests:
                raise base.FetchError(f"{label} 공고가 {total}개라서 요청이 {client.max_requests}번을 넘게 돼요.")
        items.update({str(item.get("recrutPblntSn")): item for item in found})
        print(f"{label} {page}/{pages}쪽: {len(found)}개", flush=True)
        page += 1
    if len(items) < total:
        raise base.FetchError(f"{label} 공고 {total}개 중 {len(items)}개만 받아서 세지 않았어요. 다시 실행해 주세요.")
    return items


def examine(items, start):
    """시작일이 start 이후이고 조건에 맞는 공고를 하나씩 살펴본다."""
    rows = []
    broken = 0
    for item in items.values():
        if reasons_to_skip(item):
            continue
        try:
            job = base.make_job(item)
        except base.FetchError:
            broken += 1
            continue
        if job["startDate"] < start:
            continue
        dates, result, lines = read_text(str(item.get(TEXT) or ""))
        # 마감일이 없으면 비교할 수 없으니 의심 쪽에 둔다
        suspicious = bool(dates) and (not job["deadline"] or dates[0].isoformat() < job["deadline"])
        rows.append({"job": job, "dates": dates, "result": result, "lines": lines, "suspicious": suspicious})
    rows.sort(key=lambda row: row["job"]["id"], reverse=True)
    return rows, broken


def pick_examples(rows):
    """여러 기관이 보이게 기관마다 최신 공고 하나씩 먼저 고르고, 모자라면 나머지로 채운다."""
    first = list({row["job"]["organization"]: row for row in reversed(rows)}.values())[::-1]
    rest = [row for row in rows if not any(row is other for other in first)]
    return (first + rest)[:EXAMPLES]


def quote(line):
    """원문 그대로 옮긴다. 아주 긴 줄은 '필기' 근처만 옮긴다."""
    if len(line) > 300:
        begin = max(0, line.find(WORD) - 50)
        line = ("…" if begin else "") + line[begin:begin + 300] + "…"
    return escape(line)


def make_table(rows):
    lines = ["| 기관 | 제목 | 접수 마감 | 읽은 필기일 | 원문 |", "|---|---|---|---|---|"]
    for row in rows:
        job = row["job"]
        original = "<br>".join(quote(line) for result, line in row["lines"] if result == "인정")
        lines.append(
            f"| {escape(base.shorten(job['organization']))} | {escape(base.shorten(job['title']))} "
            f"| {job['deadline'] or '없음'} | {', '.join(day.isoformat() for day in row['dates'])} | {original} |"
        )
    return lines


def count_organizations(rows):
    return len({row["job"]["organization"] for row in rows})


def make_report(rows, broken, checks, start, today, usage):
    good = [row for row in rows if row["dates"] and not row["suspicious"]]
    suspicious = [row for row in rows if row["suspicious"]]
    percent = f" ({len(good) / len(rows):.0%})" if rows else ""
    lines = [
        f"## 전체 {len(rows)}개 중 {len(good)}개에 필기 날짜가 있어요{percent} (저장 안 함)",
        "",
        f"조회한 기간 (공고 시작일): {start} ~ {today}",
        "",
        "| 결과 | 공고 | 기관 |",
        "|---|---|---|",
        f"| 조건에 맞는 전체 공고 | {len(rows)}개 | {count_organizations(rows)}곳 |",
        f"| ✅ 필기 날짜 인정 | {len(good)}개 | {count_organizations(good)}곳 |",
        f"| ⚠️ 의심 (필기일이 접수 마감일보다 빠름) | {len(suspicious)}개 | {count_organizations(suspicious)}곳 |",
    ]
    reasons = Counter(row["result"] for row in rows if not row["dates"])
    for reason, count in reasons.most_common():
        group = [row for row in rows if not row["dates"] and row["result"] == reason]
        lines.append(f"| 인정 안 함: {reason} | {count}개 | {count_organizations(group)}곳 |")
    lines += ["", "| 분야 | 전체 | 필기 날짜 인정 |", "|---|---|---|"]
    for field, numbers in checks["fields"].items():
        lines.append(
            f"| {field} | {sum(row['job']['id'] in numbers for row in rows)}개 "
            f"| {sum(row['job']['id'] in numbers for row in good)}개 |"
        )
    lines += ["", "여러 분야를 뽑는 공고는 분야마다 한 번씩 세요.", ""]
    if broken:
        lines += [f"⚠️ 모양이 이상해서 세지 못한 공고: {broken}개", ""]
    lines += [f"확인: 사이트 기록(history.json)의 같은 기간 공고 중 이번 조회에 없는 것 {checks['lost']}개", ""]
    lines += [f"### 원문 예시 {len(pick_examples(good))}개", "", *make_table(pick_examples(good)), ""]
    lines += [f"### ⚠️ 의심 목록 {len(suspicious)}개", "", *make_table(suspicious), "", usage]
    return "\n".join(lines) + "\n"


def print_lines(rows):
    """나중에 규칙이 맞았는지 확인할 수 있게, 날짜가 있던 '필기' 줄을 모두 로그에 남긴다."""
    for wanted in ("인정", "다른 날짜이거나 헷갈림", "연도 없이 월·일만"):
        print(f"\n===== {wanted}")
        for row in rows:
            for result, line in row["lines"]:
                if result == wanted:
                    days = ",".join(day.isoformat() for day in read_line(line)[0])
                    print(f"  | {row['job']['id']} {row['job']['organization']} [{days}] {line[:400]}")


def main():
    key = ""
    client = None
    try:
        key = base.read_key()
        now = datetime.now(timezone.utc) + timedelta(hours=9)
        today = now.strftime("%Y-%m-%d")
        start = (now - timedelta(days=365)).strftime("%Y-%m-%d")
        used = load_progress()["requests"].get(today, 0)
        client = ExamClient(key, max(0, min(MAX_REQUESTS, DAILY_LIMIT - RESERVED - used)))
        history = base.load_history()

        items = fetch(client, {"ongoingYn": "N", "pbancBgngYmd": start, "pbancEndYmd": today}, "지난 공고")
        items.update(fetch(client, {"ongoingYn": "Y"}, "진행 중인 공고"))
        base.check_codes(items.values())
    except base.FetchError as error:
        count = client.requests if client else 0
        reason = base.hide_key(f"{error} (API 요청 {count}번, 저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    rows, broken = examine(items, start)
    checks = {
        "lost": sum(
            record["startDate"] >= start and str(number) not in items for number, record in history.items()
        ),
        "fields": {
            field: {int(number) for number, item in items.items() if number.isdigit() and base.is_field(item, field)}
            for field in base.FIELD_FILES
        },
    }
    usage = f"API 요청 수: {client.requests}번 (최대 {client.max_requests}번)"
    report = base.hide_key(make_report(rows, broken, checks, start, today, usage), key)
    print_lines(rows)
    print("\n" + report)
    base.add_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
