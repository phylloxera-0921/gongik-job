"""공공기관 채용정보 API에서 진행 중인 공고를 받아
기계 분야, 신입 가능, 정규직 또는 인턴 공고만 data/jobs.json에 저장한다.
확인한 시각은 data/status.json에 저장한다.

문제가 하나라도 있으면 저장하지 않고 이유를 알려준 뒤 끝난다.
인증키가 들어 있는 요청 주소는 절대 출력하지 않는다.
"""

import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API_URL = "https://apis.data.go.kr/1051000/recruitment/list"
OUTPUT = "data/jobs.json"
STATUS = "data/status.json"
ROWS = 100
MAX_PAGES = 100
RETRY_WAIT = 3

# API 응답에 꼭 있어야 하는 항목 이름
FIELDS = [
    "recrutPblntSn",
    "instNm",
    "recrutPbancTtl",
    "pbancBgngYmd",
    "pbancEndYmd",
    "srcUrl",
    "ncsCdNmLst",  # 직무 분야 이름
    "recrutSe",  # 채용구분 코드
    "recrutSeNm",  # 채용구분 이름
    "hireTypeLst",  # 고용형태 코드
    "hireTypeNmLst",  # 고용형태 이름
]

# 필터 조건
FIELD_WORD = "기계"
ENTRY_CODES = {"R2010": "신입", "R2030": "신입+경력"}
REGULAR_CODE = "R1010"
INTERN_CODE = "R1070"  # 청년인턴(채용형)
TRIAL_CODE = "R1060"  # 청년인턴(체험형)
# 카드에 보여줄 이름
HIRE_LABELS = {REGULAR_CODE: "정규직", INTERN_CODE: "채용형 인턴", TRIAL_CODE: "체험형 인턴"}

# "단기계약", "무기계약직"의 "기계"는 기계직이 아니라서 뺀다
TITLE_PATTERN = re.compile(r"기계(?!약)")


class FetchError(Exception):
    """사용자에게 보여줄 실패 이유"""


def read_key():
    key = os.environ.get("DATA_API_KEY", "").strip()
    if not key:
        raise FetchError("인증키가 없어요. GitHub Secrets에 DATA_API_KEY가 있는지 확인해 주세요.")
    # 포털의 Encoding 키와 Decoding 키 중 어느 것을 넣어도 되게 맞춘다
    return urllib.parse.unquote(key)


def hide_key(text, key):
    """출력할 글자에 인증키가 섞여 있으면 가린다."""
    raw = os.environ.get("DATA_API_KEY", "").strip()
    quoted = urllib.parse.quote(key, safe="")
    for secret in {raw, key, quoted, quoted.lower(), urllib.parse.quote(key)}:
        if secret:
            text = text.replace(secret, "***")
    return text


def shorten(text):
    return " ".join(str(text).split())[:300]


def request_page(key, page):
    query = urllib.parse.urlencode({
        "serviceKey": key,
        "resultType": "json",
        "numOfRows": ROWS,
        "pageNo": page,
        "ongoingYn": "Y",
    })
    reason = ""
    for attempt in range(3):
        if attempt:
            time.sleep(RETRY_WAIT)
        try:
            with urllib.request.urlopen(f"{API_URL}?{query}", timeout=30) as response:
                body = response.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as error:
            detail = shorten(error.read().decode("utf-8", errors="replace"))
            reason = f"API가 오류를 보냈어요 (HTTP {error.code}): {detail}"
            if error.code in (401, 403):
                reason += " / 인증키가 맞는지, API 활용신청이 승인됐는지 확인해 주세요."
            if error.code < 500:
                raise FetchError(reason) from None
        except (OSError, http.client.HTTPException) as error:
            reason = f"API 서버에 연결하지 못했어요: {shorten(error)}"
    else:
        raise FetchError(reason)

    try:
        data = json.loads(body)
    except ValueError:
        raise FetchError(f"API가 JSON이 아닌 답을 보냈어요: {shorten(body)}") from None
    if not isinstance(data, dict):
        raise FetchError("API 응답 모양이 문서와 달라요.")
    return data


def read_items(data, page):
    items = data.get("result")
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        raise FetchError(
            f"{page}쪽에서 공고 목록을 받지 못했어요. "
            f"resultCode={shorten(data.get('resultCode'))}, "
            f"resultMsg={shorten(data.get('resultMsg'))}, "
            f"응답 항목 이름={', '.join(data)}"
        )
    return items


def fetch_all(key):
    """(공고 목록, API가 알려준 전체 개수, 받은 페이지 수)를 돌려준다."""
    first = request_page(key, 1)
    items = read_items(first, 1)
    names = sorted({name for item in items for name in item})
    print(hide_key("응답 항목 이름: " + ", ".join(first), key))
    print(hide_key("공고 항목 이름: " + ", ".join(names), key))

    missing = [name for name in FIELDS if name not in names]
    if missing:
        raise FetchError(
            f"예상한 항목이 응답에 없어요: {', '.join(missing)} / "
            f"실제 공고 항목 이름: {', '.join(names)}"
        )

    try:
        total = int(first["totalCount"])
    except (KeyError, TypeError, ValueError):
        raise FetchError("응답에서 전체 공고 수(totalCount)를 읽지 못했어요.") from None

    pages = math.ceil(total / len(items))
    if pages > MAX_PAGES:
        raise FetchError(f"공고가 예상보다 너무 많아요 (전체 {total}개).")
    for page in range(2, pages + 1):
        items = items + read_items(request_page(key, page), page)

    # 받는 도중 목록이 바뀌면 같은 공고가 두 번 올 수 있어서 공고 번호로 정리한다
    unique = list({str(item.get("recrutPblntSn")): item for item in items}.values())
    if len(unique) < total * 0.9:
        raise FetchError(f"공고를 다 받지 못했어요 (전체 {total}개 중 {len(unique)}개).")
    return unique, total, pages


def make_date(value, label):
    """20270115 같은 날짜를 2027-01-15로 바꾼다. 비어 있으면 그대로 둔다."""
    if not value:
        return ""
    match = re.fullmatch(r"(\d{4})[-.]?(\d{2})[-.]?(\d{2})", value)
    if not match:
        raise FetchError(f"{label} 모양이 예상과 달라요: {shorten(value)}")
    return "-".join(match.groups())


def make_job(item):
    def text(name):
        value = item.get(name)
        return "" if value is None else str(value).strip()

    if not text("recrutPblntSn") or not text("instNm") or not text("recrutPbancTtl"):
        raise FetchError("공고 번호, 기관명, 제목 중 비어 있는 것이 있어요.")
    if not re.fullmatch(r"[0-9]+", text("recrutPblntSn")):
        raise FetchError(f"공고 번호가 숫자가 아니에요: {shorten(text('recrutPblntSn'))}")

    url = text("srcUrl")
    if not re.match(r"https?://", url, re.IGNORECASE):
        url = ""  # 웹 주소가 아니면 링크로 쓰지 않는다

    return {
        "id": int(text("recrutPblntSn")),
        "organization": text("instNm"),
        "title": text("recrutPbancTtl"),
        "startDate": make_date(text("pbancBgngYmd"), "시작일"),
        "deadline": make_date(text("pbancEndYmd"), "마감일"),
        "hireTypes": [
            label for code, label in HIRE_LABELS.items() if code in split_list(item, "hireTypeLst")
        ],
        "url": url,
    }


def split_list(item, name):
    """"가,나"처럼 쉼표로 이어진 값을 목록으로 나눈다."""
    return [part.strip() for part in str(item.get(name) or "").split(",") if part.strip()]


def check_codes(items):
    """코드의 뜻이 실제 응답의 이름과 맞는지 확인한다. 다르면 저장하지 않는다."""
    entry_seen = set()
    regular_seen = False
    pairs = set()

    for item in items:
        codes = split_list(item, "recrutSe")
        name = shorten(item.get("recrutSeNm") or "")
        if codes and name:
            pairs.add(f"{','.join(codes)}={name}")
            if len(codes) == 1:
                code = codes[0]
                has_entry = "신입" in name
                has_career = "경력" in name
                expected = {"R2010": (True, False), "R2030": (True, True)}.get(code)
                # 모르는 코드인데 이름에 "신입"이 있으면 빠뜨릴 수 있으니 멈춘다
                if (expected and expected != (has_entry, has_career)) or (not expected and has_entry):
                    raise FetchError(f"채용구분 코드의 뜻이 예상과 달라요: {code}={name}")
                if expected:
                    entry_seen.add(code)

        codes = split_list(item, "hireTypeLst")
        names = split_list(item, "hireTypeNmLst")
        if codes and names:
            if len(codes) == 1:
                pairs.add(f"{codes[0]}={','.join(names)}")
            regular_ok = (REGULAR_CODE in codes) == ("정규직" in names)
            intern_ok = (INTERN_CODE in codes) == any("채용형" in name for name in names)
            trial_ok = (TRIAL_CODE in codes) == any("체험형" in name for name in names)
            if not (regular_ok and intern_ok and trial_ok):
                raise FetchError(
                    f"고용형태 코드의 뜻이 예상과 달라요: {','.join(codes)}={','.join(names)}"
                )
            regular_seen = regular_seen or REGULAR_CODE in codes

    print("실제 코드와 이름: " + " / ".join(sorted(pairs)))
    if not entry_seen:
        raise FetchError("채용구분에서 신입 코드(R2010, R2030)를 확인하지 못했어요.")
    if not regular_seen:
        raise FetchError("고용형태에서 정규직 코드(R1010)를 확인하지 못했어요.")


def is_mechanical(item):
    return any(FIELD_WORD in name for name in split_list(item, "ncsCdNmLst"))


def is_entry(item):
    return any(code in ENTRY_CODES for code in split_list(item, "recrutSe"))


def has_hire_type(item, wanted):
    return any(code in wanted for code in split_list(item, "hireTypeLst"))


def reasons_to_skip(item):
    """조건에 안 맞는 이유 목록. 비어 있으면 저장할 공고다."""
    reasons = []
    if not is_mechanical(item):
        reasons.append(f"직무 분야에 기계 없음 ({shorten(item.get('ncsCdNmLst') or '비어 있음')})")
    if not is_entry(item):
        reasons.append("신입 지원 불가")
    if not has_hire_type(item, HIRE_LABELS):
        reasons.append("정규직·인턴 없음")
    return reasons


def make_table(items, escape):
    """빠진 공고를 표로 만든다. escape가 참이면 제목 속 기호가 표를 깨지 않게 한다."""
    lines = ["| 기관명 | 제목 | 고용형태 | 채용구분 | 이유 |", "|---|---|---|---|---|"]
    for item in items:
        cells = [
            shorten(item.get(name) or "비어 있음")
            for name in ("instNm", "recrutPbancTtl", "hireTypeNmLst", "recrutSeNm")
        ]
        cells.append(", ".join(reasons_to_skip(item)))
        if escape:
            cells = [re.sub(r"([\\`*_\[\]<>~|#])", r"\\\1", cell) for cell in cells]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def report(items, total, pages, key):
    """같은 내용을 로그와 실행 결과 화면에 모두 남긴다."""
    mechanical = [item for item in items if is_mechanical(item)]
    entry = [item for item in mechanical if is_entry(item)]
    regular = [item for item in entry if has_hire_type(item, [REGULAR_CODE])]
    with_intern = [item for item in entry if has_hire_type(item, [REGULAR_CODE, INTERN_CODE])]
    kept = [item for item in entry if has_hire_type(item, HIRE_LABELS)]
    trial = [item for item in kept if has_hire_type(item, [TRIAL_CODE])]

    skipped = [item for item in mechanical if reasons_to_skip(item)]
    title_only = [
        item
        for item in items
        if not is_mechanical(item) and TITLE_PATTERN.search(str(item["recrutPbancTtl"]))
    ]

    headline = f"전체 {len(items)}개 중 {len(kept)}개가 남았어요."
    # ::notice와 ::warning은 실행 결과 화면의 Annotations에도 보인다
    print("::notice::" + headline)
    head = [f"## {headline}", ""]
    if len(items) != total:
        warning = f"API가 알려준 전체 개수({total}개)와 받은 개수({len(items)}개)가 달라요."
        print("::warning::" + warning)
        head += [f"⚠️ **{warning}**", ""]
    head += [
        "| 단계 | 개수 |",
        "|---|---|",
        f"| API가 알려준 전체 개수 | {total}개 |",
        f"| 받은 개수 ({pages}페이지) | {len(items)}개 |",
        f"| 기계 분야 | {len(mechanical)}개 |",
        f"| → 신입 가능 | {len(entry)}개 |",
        f"| → 정규직만 포함할 때 | {len(regular)}개 |",
        f"| → 채용형 인턴도 포함할 때 | {len(with_intern)}개 |",
        f"| → 체험형 인턴도 포함할 때 (저장 기준) | {len(kept)}개 |",
        f"| 저장한 공고 중 체험형 인턴을 뽑는 공고 | {len(trial)}개 |",
        "",
    ]

    def build(escape):
        lines = list(head)
        for title, group in (
            ("기계 분야인데 빠진 공고", skipped),
            ("제목에만 '기계'가 있고 직무 분야는 기계가 아닌 공고", title_only),
        ):
            lines += [f"### {title}: {len(group)}개", ""]
            if group:
                lines += make_table(group, escape) + [""]
        return hide_key("\n".join(lines), key)

    print(build(escape=False))
    add_summary(build(escape=True))
    return kept


def save(path, data):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")
    os.replace(temporary, path)


def add_summary(text):
    """GitHub Actions 실행 결과 화면에 보이는 요약"""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as file:
            file.write(text + "\n")


def main():
    key = ""
    try:
        key = read_key()
        items, total, pages = fetch_all(key)
        # 저장하지 않을 공고까지 모두 검사해서 응답 모양이 바뀌면 바로 알아챈다
        checked = [make_job(item) for item in items]
        if not any(job["url"] for job in checked):
            raise FetchError("srcUrl에 웹 주소가 하나도 없어요. 공고 링크 항목이 아닌 것 같아요.")
        check_codes(items)
        jobs = [make_job(item) for item in report(items, total, pages, key)]
        # 0개는 전체 공고를 빠짐없이 받았을 때만 믿는다
        if not jobs and len(items) != total:
            raise FetchError(
                f"조건에 맞는 공고가 0개인데, 전체 {total}개 중 {len(items)}개만 받아서 믿을 수 없어요."
            )
        save(OUTPUT, jobs)
        save(STATUS, {"checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    except FetchError as error:
        reason = hide_key(str(error), key)
        print("::error::" + reason.replace("%", "%25") + " (기존 공고 파일은 그대로예요)")
        add_summary(f"## ❌ 실패\n\n{reason}\n\n기존 공고 파일은 그대로예요.")
        return 1

    no_link = sum(not job["url"] for job in jobs)
    result = f"공고 {len(jobs)}개를 저장할게요. (링크가 없는 공고 {no_link}개)"
    print(result)
    add_summary(f"## ✅ 성공\n\n{result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
