"""한국동서발전의 최근 2년 공고를 조건 없이 조회해서, 왜 기록에 없는지 보여준다. 파일은 저장하지 않는다.

1. 이미 기록에 있는 동서발전 공고를 찾아, 실제 응답에서 기관 코드를 읽는다.
2. 그 기관 코드로 2년치를 한 번에 조회한다. (지난 공고와 진행 중인 공고를 따로)
3. 다른 기관 이름으로 올라온 것이 있는지 제목으로도 한 번 찾아본다.

빠진 이유는 기록을 만들 때 쓴 조건(reasons_to_skip)을 그대로 써서 확인한다.
"""

import http.client
import json
import math
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from try_past_jobs import Client, LimitError, escape, in_month, reasons_to_skip

NAME = "동서발전"
START = "2024-12-01"
# 기록에 있는 동서발전 공고. 기관 코드를 읽고, 2년치 조회가 제대로 됐는지 확인하는 데 쓴다
KNOWN_ID = "285726"
# 하루치로 먼저 찾고, 없으면 2년치 채우기 때 성공한 한 달치 조회로 찾는다
KNOWN_RANGES = [("2025-05-09", "2025-05-09"), ("2025-05-01", "2025-05-31")]

DAILY_LIMIT = 500
RESERVED = 60  # 자동 갱신이 쓸 몫
MAX_REQUESTS = 20
USED_FILE = "data/education-progress.json"  # 오늘 쓴 요청 수가 적혀 있다. 읽기만 한다


class SearchClient(Client):
    """요청 수 세기와 재시도는 Client를 그대로 쓰고, 조회 조건만 바꿔서 보낸다."""

    conditions = {}

    def send(self, page, start, end):
        query = urllib.parse.urlencode({
            "serviceKey": self.key,
            "resultType": "json",
            "numOfRows": base.ROWS,
            "pageNo": page,
            "pbancBgngYmd": start,
            "pbancEndYmd": end,
            **self.conditions,
        })
        try:
            with urllib.request.urlopen(f"{base.API_URL}?{query}", timeout=30) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            detail = base.read_error(error)
            reason = f"API가 오류를 보냈어요 (HTTP {error.code}): {detail}"
            key_problem = re.search(r"SERVICE[_ ]?KEY", detail, re.IGNORECASE)
            if error.code >= 500 and not key_problem:
                raise base.TemporaryError(reason) from None
            raise base.FetchError(reason) from None
        except (OSError, http.client.HTTPException) as error:
            raise base.TemporaryError(f"API 서버에 연결하지 못했어요: {base.shorten(error)}") from None

        try:
            data = json.loads(body)
        except ValueError:
            raise base.FetchError(f"API가 JSON이 아닌 답을 보냈어요: {base.shorten(body)}") from None
        if not isinstance(data, dict):
            raise base.FetchError("API 응답 모양이 문서와 달라요.")
        return data


def text(item, name):
    return str(item.get(name) or "").strip()


def search(client, start, end, conditions, matches):
    """조건에 맞는 공고를 모두 받아 (공고 목록, 전체 개수)를 돌려준다.

    첫 쪽에 matches에 안 맞는 공고가 있으면 조회 조건이 안 먹힌 것이라 멈춘다.
    """
    client.conditions = conditions
    first = client.get_page(1, start, end)
    try:
        total = int(first["totalCount"])
    except (KeyError, TypeError, ValueError):
        # 오류 답이면 read_items가 API가 보낸 이유를 알려준다
        base.read_items(first, 1)
        raise base.FetchError("응답에서 전체 공고 수(totalCount)를 읽지 못했어요.") from None
    shown = ", ".join(f"{name}={value}" for name, value in conditions.items())
    print(base.hide_key(f"조회: {start}~{end}, {shown} → 전체 {total}개", client.key), flush=True)
    if total == 0:
        return [], 0

    items = base.read_items(first, 1)
    if not all(matches(item) and in_month(item, start, end) for item in items):
        raise base.FetchError(f"조회 조건이 안 먹혔어요. 조건과 다른 공고가 섞여 있어요. (전체 {total}개)")
    pages = math.ceil(total / len(items))
    if pages - 1 > client.max_requests - client.requests:
        raise LimitError(f"전체 {total}개라서 {pages}번 요청해야 해요. 너무 많아서 멈췄어요.")
    for page in range(2, pages + 1):
        items = items + base.read_items(client.get_page(page, start, end), page)
    return list({text(item, "recrutPblntSn"): item for item in items}.values()), total


def search_both(client, end, conditions, matches, warnings):
    """지난 공고(N)와 진행 중인 공고(Y)를 따로 조회해서 합친다. ongoingYn을 빼면 어떻게 되는지 확인되지 않았다."""
    items, total = search(client, START, end, {"ongoingYn": "N", **conditions}, matches)
    try:
        more, count = search(client, START, end, {"ongoingYn": "Y", **conditions}, matches)
    except base.FetchError as error:
        warnings.append(f"진행 중인 공고는 조회하지 못했어요. {error}")
        return items, total
    return items + more, total + count


def find_code(client):
    """기록에 있는 공고를 실제 응답에서 찾아 기관 코드를 읽는다."""
    for start, end in KNOWN_RANGES:
        items, _ = search(client, start, end, {"ongoingYn": "N"}, lambda item: True)
        for item in items:
            if text(item, "recrutPblntSn") == KNOWN_ID and NAME in text(item, "instNm"):
                code = text(item, "pblntInstCd")
                if code:
                    return code
                raise base.FetchError("동서발전 공고에 기관 코드(pblntInstCd)가 비어 있어요.")
    raise base.FetchError(f"기록에 있는 동서발전 공고({KNOWN_ID}번)를 API에서 찾지 못했어요.")


def explain(item, history):
    """기록에 있는지, 없으면 왜 없는지"""
    reasons = reasons_to_skip(item)
    saved = text(item, "recrutPblntSn") in history
    if saved:
        return "기록에 있음"
    if reasons:
        return "빠짐: " + ", ".join(reasons)
    return "⚠️ 조건에 맞는데 기록에 없음"


def make_table(items, history):
    lines = [
        "| 기관명 | 제목 | 시작일 | 분야 | 채용구분 | 고용형태 | 빠진 이유 |",
        "|---|---|---|---|---|---|---|",
    ]
    names = ("instNm", "recrutPbancTtl", "pbancBgngYmd", "ncsCdNmLst", "recrutSeNm", "hireTypeNmLst")
    for item in sorted(items, key=lambda item: text(item, "pbancBgngYmd"), reverse=True):
        cells = [base.shorten(text(item, name) or "비어 있음") for name in names]
        cells.append(explain(item, history))
        lines.append("| " + " | ".join(escape(cell).replace("~", "\\~") for cell in cells) + " |")
    return lines + [""]


def make_report(code, end, items, total, others, warnings, history, usage):
    missing = [item for item in items if text(item, "recrutPblntSn") not in history]
    lines = [
        f"## 한국동서발전 공고 {len(items)}개 중 {len(missing)}개가 기록에 없어요 (저장 안 함)",
        "",
        f"기간 {START} ~ {end} (공고 시작일), 기관 코드 {escape(code)}, API가 알려준 전체 개수 {total}개",
        "",
    ]
    lines += [f"⚠️ {escape(warning)}\n" for warning in warnings]

    counts = {}
    for item in missing:
        for reason in reasons_to_skip(item) or ["조건에 맞는데 기록에 없음"]:
            counts[reason] = counts.get(reason, 0) + 1
    if counts:
        lines += ["| 빠진 이유 | 공고 수 |", "|---|---|"]
        lines += [f"| {reason} | {count}개 |" for reason, count in counts.items()]
        lines += ["", "이유가 여러 개인 공고는 이유마다 한 번씩 세요.", ""]

    lines += make_table(items, history)
    if others is not None:
        lines += [f"### 제목에 '{NAME}'이 있지만 기관 코드가 다른 공고: {len(others)}개", ""]
        if others:
            lines += make_table(others, history)
    return "\n".join(lines + [usage]) + "\n"


def read_used(today):
    try:
        with open(USED_FILE, encoding="utf-8") as file:
            return int(json.load(file)["requests"].get(today, 0))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise base.FetchError(f"오늘 쓴 요청 수({USED_FILE})를 읽지 못했어요.") from None


def main():
    key = ""
    client = None
    try:
        key = base.read_key()
        history = {str(number) for number in base.load_history()}
        today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
        used = read_used(today)
        client = SearchClient(key, max(0, min(MAX_REQUESTS, DAILY_LIMIT - RESERVED - used)))

        code = find_code(client)
        warnings = []
        items, total = search_both(
            client, today, {"pblntInstCd": code}, lambda item: text(item, "pblntInstCd") == code, warnings
        )
        if KNOWN_ID not in {text(item, "recrutPblntSn") for item in items}:
            raise base.FetchError(f"2년치 조회 결과에 있어야 할 공고({KNOWN_ID}번)가 없어서 믿을 수 없어요.")

        if len(items) != total:
            warnings.append(f"전체 {total}개 중 {len(items)}개만 받았어요.")
        others = None
        try:
            found, _ = search_both(
                client, today, {"recrutPbancTtl": NAME}, lambda item: NAME in text(item, "recrutPbancTtl"), warnings
            )
            others = [item for item in found if text(item, "pblntInstCd") != code]
        except base.FetchError as error:
            # 제목 검색은 덤이라서, 안 되더라도 기관 코드로 찾은 결과는 보여준다
            warnings.append(f"제목으로 찾아보는 것은 못 했어요. {error}")
    except base.FetchError as error:
        count = client.requests if client else 0
        reason = base.hide_key(f"{error} (API 요청 {count}번, 저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    usage = (
        f"API 요청 수: 이번에 {client.requests}번, 오늘 앞서 쓴 {used}번, "
        f"자동 갱신 몫 {RESERVED}번 = {client.requests + used + RESERVED}번 (하루 최대 {DAILY_LIMIT}번)"
    )
    report = base.hide_key(make_report(code, today, items, total, others, warnings, history, usage), key)
    print(report)
    base.add_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
