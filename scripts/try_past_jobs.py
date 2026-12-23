"""2025년 12월에 시작한 지난 공고를 시험으로 조회한다. 파일은 저장하지 않는다.

조건, 코드 확인, 인증키 가리기는 자동 갱신(fetch_jobs.py)의 함수를 그대로 쓴다.
"""

import http.client
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import fetch_jobs as base

START = "2025-12-01"
END = "2025-12-31"
SEARCH_NAME = "남동발전"
MAX_REQUESTS = 60  # 날짜 조건이 안 먹혀서 너무 많이 조회하는 것을 막는다


class LimitError(base.FetchError):
    """정해 둔 요청 수를 넘게 돼서 멈춤"""


class Client:
    """요청 수를 세면서 조회한다. 일시적인 실패는 쪽마다 3번까지 다시 시도한다."""

    def __init__(self, key, max_requests):
        self.key = key
        self.max_requests = max_requests
        self.requests = 0

    def get_page(self, page, start, end):
        waits = list(base.RETRY_WAITS)
        while True:
            if self.requests >= self.max_requests:
                raise LimitError(f"요청이 {self.max_requests}번이 돼서 멈췄어요.")
            self.requests += 1
            try:
                return self.send(page, start, end)
            except base.TemporaryError as error:
                if not waits:
                    raise
                wait = waits.pop(0)
                message = f"{page}쪽 실패: {error} / {wait // 60}분 뒤 다시 시도할게요."
                print(base.hide_key(message, self.key), flush=True)
                time.sleep(wait)

    def send(self, page, start, end):
        query = urllib.parse.urlencode({
            "serviceKey": self.key,
            "resultType": "json",
            "numOfRows": base.ROWS,
            "pageNo": page,
            "ongoingYn": "N",
            "pbancBgngYmd": start,
            "pbancEndYmd": end,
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


def fetch_month(client, start, end):
    """start부터 end까지 시작한 지난 공고를 받아 (공고 목록, API가 알려준 전체 개수)를 돌려준다."""
    first = client.get_page(1, start, end)
    items = base.read_items(first, 1)

    names = {name for item in items for name in item}
    missing = [name for name in base.FIELDS if name not in names]
    if missing:
        raise base.FetchError(f"예상한 항목이 응답에 없어요: {', '.join(missing)}")

    try:
        total = int(first["totalCount"])
    except (KeyError, TypeError, ValueError):
        raise base.FetchError("응답에서 전체 공고 수(totalCount)를 읽지 못했어요.") from None

    if not any(in_month(item, start, end) for item in items):
        raise base.FetchError(
            f"첫 쪽에 {start}~{end}에 시작한 공고가 하나도 없어요. "
            f"날짜 조건이 예상과 다르게 작동해요. (전체 {total}개)"
        )
    pages = math.ceil(total / len(items))
    if pages - 1 > client.max_requests - client.requests:
        raise LimitError(
            f"{start}~{end} 공고가 {total}개라서 {pages}번 요청해야 하는데, "
            f"{client.max_requests}번을 넘게 돼서 멈췄어요."
        )

    for page in range(2, pages + 1):
        items = items + base.read_items(client.get_page(page, start, end), page)
    unique = list({str(item.get("recrutPblntSn")): item for item in items}.values())
    return unique, total


def in_month(item, start, end):
    digits = re.sub(r"\D", "", str(item.get("pbancBgngYmd") or ""))
    return start.replace("-", "") <= digits <= end.replace("-", "")


def matched_fields(item):
    return [field for field in base.FIELD_FILES if base.is_field(item, field)]


def reasons_to_skip(item):
    reasons = []
    if not matched_fields(item):
        reasons.append("네 분야에 해당 없음")
    if not base.is_entry(item):
        reasons.append("신입 지원 불가")
    if not base.has_hire_type(item, base.HIRE_LABELS):
        reasons.append("정규직·인턴 없음")
    return reasons


def find_problems(items, total):
    """2번 작업에서 문제가 될 수 있는 점을 모은다."""
    problems = []
    if len(items) != total:
        problems.append(f"API가 알려준 전체 개수({total}개)와 받은 개수({len(items)}개)가 달라요.")
    outside = sum(not in_month(item, START, END) for item in items)
    if outside:
        problems.append(f"시작일이 {START}~{END}가 아닌 공고가 {outside}개 있어요.")
    try:
        base.check_codes(items)
    except base.FetchError as error:
        problems.append(str(error))
    broken = []
    for item in items:
        try:
            base.make_job(item)
        except base.FetchError as error:
            broken.append(str(error))
    if broken:
        problems.append(f"저장할 수 없는 모양의 공고가 {len(broken)}개 있어요. 예: {broken[0]}")
    return problems


def make_report(items, total, requests):
    kept = [item for item in items if not reasons_to_skip(item)]
    lines = [f"## 전체 {total}개 중 {len(kept)}개가 조건에 맞아요 (저장 안 함)", ""]
    for problem in find_problems(items, total):
        print("::warning::" + problem.replace("%", "%25"))
        lines += [f"⚠️ {escape(problem)}", ""]

    lines += [
        "| 항목 | 개수 |",
        "|---|---|",
        f"| 조회한 기간 (공고 시작일) | {START} ~ {END} |",
        f"| API가 알려준 전체 개수 | {total}개 |",
        f"| 받은 개수 | {len(items)}개 |",
        f"| 조건에 맞는 개수 | {len(kept)}개 |",
    ]
    for field in base.FIELD_FILES:
        lines.append(f"| → {field} | {sum(base.is_field(item, field) for item in kept)}개 |")
    lines += [
        f"| API 요청 수 | {requests}번 |",
        "",
        "여러 분야를 뽑는 공고는 분야마다 한 번씩 세요.",
        "",
    ]

    found = [item for item in items if SEARCH_NAME in str(item.get("instNm") or "")]
    lines += [f"### 기관명에 '{SEARCH_NAME}'이 있는 공고: {len(found)}개", ""]
    if found:
        lines += [
            "| 번호 | 기관명 | 제목 | 시작일 | 마감일 | 직무 분야 | 고용형태 | 채용구분 | 결과 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    for item in found:
        cells = [
            base.shorten(item.get(name) or "비어 있음")
            for name in (
                "recrutPblntSn",
                "instNm",
                "recrutPbancTtl",
                "pbancBgngYmd",
                "pbancEndYmd",
                "ncsCdNmLst",
                "hireTypeNmLst",
                "recrutSeNm",
            )
        ]
        cells.append(", ".join(reasons_to_skip(item)) or "조건에 맞음")
        lines.append("| " + " | ".join(escape(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def escape(text):
    """제목 속 기호가 표를 깨지 않게 한다."""
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", text)


def main():
    key = ""
    client = None
    try:
        key = base.read_key()
        client = Client(key, MAX_REQUESTS)
        items, total = fetch_month(client, START, END)
    except base.FetchError as error:
        count = client.requests if client else 0
        reason = base.hide_key(f"{error} (API 요청 {count}번, 저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    report = base.hide_key(make_report(items, total, client.requests), key)
    print(report)
    base.add_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
