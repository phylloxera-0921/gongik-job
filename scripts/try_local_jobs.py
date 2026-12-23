"""지방공기업 채용정보 API를 시험 조회한다. 파일은 저장하지 않는다.

지역 코드를 차례로 조회해서 응답에 실제로 들어 있는 항목과 값을 보여준다.
항목의 뜻이나 지역을 짐작하지 않고, 판단할 근거(기관명, 값, 문장)를 원문대로 적는다.
"""

import http.client
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections import Counter
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from try_past_jobs import Client, LimitError, escape

API_URL = "https://apis.data.go.kr/B551982/openApiEmployInfo/openXmlEmployInfo"
MAX_REQUESTS = 60
ROWS = 100
CODES = [f"007{number:03d}" for number in range(1, 21)]
KNOWN = {"007002": "부산", "007007": "울산", "007014": "경북", "007015": "경남"}
EXCLUDED = "제주"
EXPECTED = ["ENT_TITLE", "ENT_NAME", "PUB_DATE", "PUB_END_DATE", "URL", "DUTY_DETAIL"]

# 기관명에서 찾을 시·도 이름
REGIONS = {
    "서울": "서울", "부산": "부산", "대구": "대구", "인천": "인천", "광주": "광주", "대전": "대전",
    "울산": "울산", "세종": "세종", "경기": "경기", "강원": "강원", "충북": "충북|충청북도",
    "충남": "충남|충청남도", "전북": "전북|전라북도", "전남": "전남|전라남도", "경북": "경북|경상북도",
    "경남": "경남|경상남도", "제주": "제주",
}

# 값에 이 낱말이 들어 있는지 항목마다 세어 본다
WORDS = {
    "신입/경력": re.compile("신입|경력"),
    "고용형태": re.compile("정규직|무기계약|계약직|기간제|인턴|공무직"),
    "거주지 제한": re.compile("거주|주민등록|주소지|지역제한"),
    "직무 분야": re.compile("직렬|직류|기술직|행정직|전기|전산|토목|건축|사무"),
}
MECHANICAL = base.TITLE_PATTERN  # "단기계약", "무기계약직"은 빼고 "기계"를 찾는다
RELATED = re.compile("설비|공조|냉동|보일러|열관리|플랜트|배관")


class LocalClient(Client):
    """요청 수 세기와 재시도는 Client를 그대로 쓴다. start 자리에 지역 코드를 넣는다."""

    def send(self, page, start, end):
        return self.ask({"sidoCd": start, "pageNo": page, "numOfRows": ROWS})

    def ask(self, conditions):
        query = urllib.parse.urlencode({"serviceKey": self.key, "type": "xml", **conditions})
        try:
            with urllib.request.urlopen(f"{API_URL}?{query}", timeout=30) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            detail = base.read_error(error)
            reason = f"API가 오류를 보냈어요 (HTTP {error.code}): {detail}"
            key_problem = error.code in (401, 403) or re.search(r"SERVICE[_ ]?KEY", detail, re.IGNORECASE)
            if key_problem:
                reason += " / 공공데이터포털에서 이 API(15159757)도 활용신청했는지 확인해 주세요."
            elif error.code >= 500:
                raise base.TemporaryError(reason) from None
            raise base.FetchError(reason) from None
        except (OSError, http.client.HTTPException) as error:
            raise base.TemporaryError(f"API 서버에 연결하지 못했어요: {base.shorten(error)}") from None
        return read_xml(body)


def read_xml(body):
    """응답을 읽어 {"rows": 공고 줄, "code": 결과 코드, "total": 전체 개수, "shape": 태그 이름}으로 돌려준다."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise base.FetchError("응답에 예상하지 못한 선언이 있어서 읽지 않았어요.")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as error:
        text = base.shorten(body.decode("utf-8", errors="replace"))
        raise base.FetchError(f"XML로 읽을 수 없는 답이 왔어요 ({error}): {text}") from None

    def find(name):
        return next(((node.text or "").strip() for node in root.iter(name)), None)

    problem = find("returnReasonCode")
    if problem is not None:
        reason = f"{problem} {find('returnAuthMsg') or ''} {find('errMsg') or ''}"
        raise base.FetchError(f"API가 오류를 보냈어요: {base.shorten(reason)}")
    rows = [{cell.tag: (cell.text or "").strip() for cell in item} for item in root.iter("item")]
    code = find("resultCode")
    shape = list(dict.fromkeys(node.tag for node in root.iter()))
    if not rows and code is None:
        raise base.FetchError(f"예상과 다른 모양의 답이 왔어요. 태그: {base.shorten(shape)}")
    if not rows and code.strip("0") not in ("", "3"):
        raise base.FetchError(f"API가 오류를 보냈어요: {code} {base.shorten(find('resultMsg'))}")
    return {"rows": rows, "code": code, "message": find("resultMsg"), "total": find("totalCount"), "shape": shape}


def clean(value, limit=300):
    """한 줄로 줄이고, 담당자 전화번호와 이메일은 가린다."""
    text = " ".join(str(value).split())
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "(이메일)", text)
    text = re.sub(r"(?<!\d)0\d{1,2}[-). ]{1,2}\d{3,4}[-. ]\d{4}(?!\d)", "(전화번호)", text)
    return base.shorten(text)[:limit]


def around(pattern, value):
    """낱말 앞뒤 25글자를 보여준다."""
    text = " ".join(value.split())
    found = pattern.search(text)
    return clean(text[max(found.start() - 25, 0):found.end() + 25])


def posting_of(row):
    """한 공고가 여러 줄로 올 수 있어서 같은 공고인지 가르는 값"""
    return tuple(row.get(name, "") for name in ("ENT_NAME", "ENT_TITLE", "PUB_DATE", "PUB_END_DATE"))


def count_postings(rows):
    return len({posting_of(row) for row in rows})


def is_open(row, today):
    digits = re.sub(r"\D", "", row.get("PUB_END_DATE", ""))[:8]
    return len(digits) == 8 and digits >= today


def guess_region(rows):
    """기관명에 들어 있는 시·도 이름을 센다. 기관마다 한 번만 센다."""
    votes = Counter()
    for name in {row.get("ENT_NAME", "") for row in rows}:
        votes.update(region for region, pattern in REGIONS.items() if re.search(pattern, name))
    return votes


def fetch_all(client, results, warnings):
    """지역마다 첫 쪽을 받고, 쪽 나누기가 되는지 확인해서 남은 쪽을 받는다."""
    for code in CODES:
        try:
            data = client.get_page(1, code, "")
        except (LimitError, base.TemporaryError):
            raise
        except base.FetchError as error:
            warnings.append(f"{code} 조회 실패: {error}")
            # 첫 지역부터 안 되면 인증키나 주소 문제라서 더 요청하지 않는다
            if not results:
                raise base.FetchError("첫 조회가 실패해서 나머지는 요청하지 않았어요.") from None
            continue
        results[code] = {**data, "pages": 1}
        print(f"{code}: {len(data['rows'])}줄, 결과 코드 {clean(data['code'])}, "
              f"totalCount {clean(data['total'])}", flush=True)

    filled = [code for code in results if results[code]["rows"]]
    if not filled:
        return "공고가 없어서 확인하지 못했어요."
    # 가장 많은 지역에서 2쪽을 요청해 쪽 나누기가 되는지 본다
    largest = max(filled, key=lambda code: len(results[code]["rows"]))
    first = results[largest]["rows"]
    second = client.get_page(2, largest, "")["rows"]
    if second and all(row in first for row in second):
        return f"{largest}에서 2쪽을 요청해도 1쪽에 있던 줄만 왔어요. 쪽 번호가 통하지 않는 것 같아요."
    if not second:
        note = f"{largest}(1쪽 {len(first)}줄)에서 2쪽은 비어 있었어요."
    else:
        note = f"{largest}(1쪽 {len(first)}줄)에서 2쪽에 다른 줄이 {len(second)}줄 왔어요."
    for code in filled:
        page = 2
        rows = second if code == largest else None
        while len(results[code]["rows"]) >= ROWS * (page - 1):
            if rows is None:
                rows = client.get_page(page, code, "")["rows"]
            results[code]["pages"] = page
            new = [row for row in rows if row not in results[code]["rows"]]
            if not new:
                break
            results[code]["rows"] = results[code]["rows"] + new
            page += 1
            rows = None
    return note


def describe_region(code, data):
    """(지역 이름, 근거)를 돌려준다. 확실하지 않으면 이름 대신 '확인 필요'를 쓴다."""
    votes = guess_region(data["rows"])
    proof = ", ".join(f"{name} {count}곳" for name, count in votes.most_common(4)) or "시·도 이름이 든 기관 없음"
    if code in KNOWN:
        return KNOWN[code], proof
    if votes and votes.most_common(1)[0][1] > sum(votes.values()) / 2:
        return votes.most_common(1)[0][0], proof
    return "확인 필요", proof


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(escape(str(cell)) for cell in row) + " |" for row in rows] + [""]


def make_report(results, paging, warnings, requests, today):
    regions = {code: describe_region(code, data) for code, data in results.items()}
    kept = {code: data for code, data in results.items() if regions[code][0] != EXCLUDED}
    rows = [row for data in kept.values() for row in data["rows"]]
    opened = [row for row in rows if is_open(row, today)]
    fields = list(dict.fromkeys(name for data in results.values() for row in data["rows"] for name in row))

    lines = ["## 지방공기업 공고 시험 조회 (저장 안 함)", ""]
    lines += [f"⚠️ {escape(warning)}\n" for warning in warnings]
    lines += ["### 1. 지역별 공고 수", ""]
    lines += table(
        ["코드", "지역", "기관명 속 시·도 이름", "SIDO_CD 값", "줄 수", "공고 수", "접수 중 공고", "기관 예시"],
        [(
            code, regions[code][0], regions[code][1],
            ", ".join(clean(value, 30) for value in dict.fromkeys(row.get("SIDO_CD", "없음") for row in data["rows"])),
            len(data["rows"]), count_postings(data["rows"]),
            count_postings([row for row in data["rows"] if is_open(row, today)]),
            ", ".join(name for name, _ in Counter(clean(row.get("ENT_NAME", ""), 40) for row in data["rows"]).most_common(6)),
        ) for code, data in results.items() if data["rows"]],
    )
    empty = [code for code, data in results.items() if not data["rows"]]
    failed = [code for code in CODES if code not in results]
    lines += [
        f"- 공고가 0개라 확인하지 못한 코드: {', '.join(empty) or '없음'}",
        f"- 조회하지 못한 코드: {', '.join(failed) or '없음'}",
        f"- 쪽 나누기: {escape(paging)}",
        "",
        "### 2. 응답의 전체 항목",
        "",
    ]
    all_rows = [row for data in results.values() for row in data["rows"]]
    details = []
    for name in fields:
        values = Counter(row[name] for row in all_rows if row.get(name) not in (None, "", "-", "null"))
        examples = " / ".join(f"{clean(value, 50)} ({count})" for value, count in values.most_common(6))
        details.append((name, sum(values.values()), len(values), examples))
    lines += table(["항목", "값이 있는 줄", "서로 다른 값", "많이 나온 값 (개수)"], details)
    missing = [name for name in EXPECTED if name not in fields]
    lines += [f"- 알려주신 항목 중 응답에 없는 것: {', '.join(missing) or '없음'}", ""]

    lines += ["### 3. 낱말이 나온 항목", ""]
    found = []
    for label, pattern in {**WORDS, "기계": MECHANICAL, "설비 등 관련 낱말": RELATED}.items():
        for name in fields:
            matched = [row[name] for row in rows if pattern.search(row.get(name, ""))]
            if matched:
                examples = " / ".join(dict.fromkeys(around(pattern, value) for value in matched[:12]))
                found.append((label, name, len(matched), clean(examples, 200)))
    lines += table(["찾은 것", "항목", "줄 수", "원문 예시"], found)

    mechanical = {}
    for row in rows:
        names = [name for name in fields if MECHANICAL.search(row.get(name, ""))]
        if names:
            mechanical.setdefault(posting_of(row), []).append((row, names))
    related = {
        posting_of(row) for row in rows if any(RELATED.search(row.get(name, "")) for name in fields)
    } - set(mechanical)
    lines += ["### 4. '기계'가 들어 있는 공고", ""]
    lines += table(["기관", "제목", "마감", "나온 곳"], [(
        clean(key[0], 40), clean(key[1], 80), clean(key[3], 20) + ("" if is_open(group[0][0], today) else " (마감)"),
        " / ".join(dict.fromkeys(f"{name}: {around(MECHANICAL, row[name])}" for row, names in group for name in names))[:300],
    ) for key, group in mechanical.items()])

    open_mechanical = sum(is_open(group[0][0], today) for group in mechanical.values())
    unsure = [code for code in kept if results[code]["rows"] and regions[code][0] == "확인 필요"]
    lines += [
        f"### 5. 합계 ({EXCLUDED} 제외)",
        "",
        f"- 전국 공고: {count_postings(rows)}개 ({len(rows)}줄), 그중 접수 중: {count_postings(opened)}개",
        f"- '기계'가 들어 있는 공고: {len(mechanical)}개, 그중 접수 중: {open_mechanical}개",
        f"- '기계'는 없고 설비·공조·냉동·보일러·열관리·플랜트·배관이 있는 공고: {len(related)}개",
        f"- 갱신 한 번에 필요한 요청: {sum(data['pages'] for data in kept.values() if data['rows'])}번 "
        "(공고가 있는 지역만, 다시 시도 제외)",
        f"- 제주로 보고 뺀 코드: {', '.join(code for code in results if code not in kept) or '없음'}",
        f"- 기관명만으로 지역을 정하지 못한 코드: {', '.join(unsure) or '없음'}",
        f"- 이번에 쓴 요청: {requests}번 (최대 {MAX_REQUESTS}번)",
        "",
        "공고 수는 기관, 제목, 게시일, 마감일이 모두 같은 줄을 하나로 센 것이에요. "
        "'기계'가 들어 있다고 모두 기계직은 아니어서 원문을 읽고 판단해야 해요.",
    ]

    # 자세한 원문은 실행 로그에만 남긴다
    log = []
    for (organization, title, *_), group in list(mechanical.items())[:5]:
        log.append(f"\n===== 전체 항목 예시: {clean(organization)} / {clean(title)}")
        log += [f"  | {name}: {clean(value)}" for name, value in group[0][0].items()]
    log.append("\n===== 제주를 뺀 전체 공고")
    log += ["  | " + " / ".join(clean(part, 100) for part in key) for key in dict.fromkeys(map(posting_of, rows))]
    return "\n".join(lines) + "\n", "\n".join(log)


def main():
    try:
        key = base.read_key()
    except base.FetchError as error:
        print("::error::" + str(error))
        base.add_summary(f"## ❌ 실패\n\n{error}")
        return 1

    client = LocalClient(key, MAX_REQUESTS)
    results = {}
    warnings = []
    paging = "확인하지 못했어요."
    try:
        paging = fetch_all(client, results, warnings)
    except base.FetchError as error:
        warnings.append(f"도중에 멈췄어요. {error}")
    warnings = [base.hide_key(warning, key) for warning in warnings]
    for warning in warnings:
        print("::warning::" + warning.replace("%", "%25"))
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y%m%d")
    report, log = make_report(results, paging, warnings, client.requests, today)
    print(base.hide_key(log, key))
    print("\n" + base.hide_key(report, key))
    base.add_summary(base.hide_key(report, key))
    return 0 if any(data["rows"] for data in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
