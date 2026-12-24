"""공공기관 채용정보 API에서 진행 중인 공고를 받아
신입 가능, 정규직 또는 인턴 공고만 직무 분야별 파일로 저장한다.
기계 분야는 data/jobs.json이고, 이 파일은 메일 스크립트도 읽는다.
확인한 시각은 data/status.json에 저장한다.
저장한 공고는 data/history.json에 계속 쌓고, 마감돼도 지우지 않는다.
무기계약직·비정규직 공고는 data/jobs-contract.json에 따로 저장한다. 메일이 읽는 파일과 기록에는 넣지 않는다.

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
STATUS = "data/status.json"
HISTORY = "data/history.json"
CONTRACT = "data/jobs-contract.json"
ROWS = 100
MAX_PAGES = 100
RETRY_WAITS = [60, 180, 300]  # 다시 시도하기 전에 기다리는 시간(초): 1분, 3분, 5분
MOVE_CODE = 75  # 접속이 막혀서 다른 컴퓨터로 옮겨야 한다는 종료 코드 (CAN_MOVE가 true일 때만)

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
# 화면에 보여줄 분야 이름: (실제 직무 분야 이름에서 찾을 낱말, 저장할 파일)
FIELD_FILES = {
    "기계": (("기계",), "data/jobs.json"),
    "전기·전자": (("전기", "전자"), "data/jobs-electrical.json"),
    "화학": (("화학",), "data/jobs-chemical.json"),
    "건설": (("건설",), "data/jobs-construction.json"),
    "전산·IT": (("정보통신",), "data/jobs-it.json"),
    "사무": (("사무",), "data/jobs-office.json"),
    "환경·안전": (("환경",), "data/jobs-environment.json"),
    "연구": (("연구",), "data/jobs-research.json"),
}
ENTRY_CODES = {"R2010": "신입", "R2030": "신입+경력"}
REGULAR_CODE = "R1010"
INTERN_CODE = "R1070"  # 청년인턴(채용형)
TRIAL_CODE = "R1060"  # 청년인턴(체험형)
# 카드에 보여줄 이름
HIRE_LABELS = {REGULAR_CODE: "정규직", INTERN_CODE: "채용형 인턴", TRIAL_CODE: "체험형 인턴"}
# data/jobs-contract.json에 넣을 고용형태. API는 기간제·계약직을 "비정규직"이라고 부른다
CONTRACT_LABELS = {"R1030": "무기계약직", "R1040": "비정규직"}

# "단기계약", "무기계약직"의 "기계"는 기계직이 아니라서 뺀다
TITLE_PATTERN = re.compile(r"기계(?!약)")


class FetchError(Exception):
    """사용자에게 보여줄 실패 이유"""


class TemporaryError(FetchError):
    """잠시 뒤 다시 시도하면 나아질 수 있는 실패 (연결 실패, 시간 초과, 서버 오류)"""


class BlockedError(TemporaryError):
    """API 서버에 아예 접속되지 않음. 지금 실행 중인 컴퓨터에서는 다시 해도 계속 안 됐다"""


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
    """긴 글을 줄인다. 인증키가 잘려서 일부만 남지 않게 먼저 가린다."""
    key = urllib.parse.unquote(os.environ.get("DATA_API_KEY", "").strip())
    return " ".join(hide_key(str(text), key).split())[:300]


def read_error(error):
    """오류 응답의 내용을 읽는다. 읽는 중에 끊기면 빈 글자를 돌려준다."""
    try:
        return shorten(error.read().decode("utf-8", errors="replace"))
    except (OSError, http.client.HTTPException):
        return ""


def request_page(key, page):
    query = urllib.parse.urlencode({
        "serviceKey": key,
        "resultType": "json",
        "numOfRows": ROWS,
        "pageNo": page,
        "ongoingYn": "Y",
    })
    try:
        with urllib.request.urlopen(f"{API_URL}?{query}", timeout=30) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        detail = read_error(error)
        reason = f"API가 오류를 보냈어요 (HTTP {error.code}): {detail}"
        # 서버 오류(5xx)로 와도 내용이 인증키 문제면 다시 시도하지 않는다
        key_problem = error.code in (401, 403) or re.search(r"SERVICE[_ ]?KEY", detail, re.IGNORECASE)
        if key_problem:
            reason += " / 인증키가 맞는지, API 활용신청이 승인됐는지 확인해 주세요."
        elif error.code >= 500:
            raise TemporaryError(reason) from None
        raise FetchError(reason) from None
    except (OSError, http.client.HTTPException) as error:
        blocked = isinstance(error, urllib.error.URLError) and isinstance(error.reason, TimeoutError)
        kind = BlockedError if blocked else TemporaryError
        raise kind(f"API 서버에 연결하지 못했어요: {shorten(error)}") from None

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
        "education": education_names(item),
    }


def fetch_with_retry(key):
    """일시적인 실패면 기다렸다가 처음부터 다시 받는다. (받은 결과, 시도한 횟수)를 돌려준다."""
    attempts = len(RETRY_WAITS) + 1
    for attempt in range(1, attempts + 1):
        try:
            return fetch_all(key), attempt
        except TemporaryError as error:
            if isinstance(error, BlockedError) and os.environ.get("CAN_MOVE") == "true":
                raise
            if attempt == attempts:
                raise FetchError(f"{attempts}번 시도했지만 모두 실패했어요. 마지막 이유: {error}") from None
            wait = RETRY_WAITS[attempt - 1]
            message = f"{attempt}번째 시도 실패: {error} / {wait // 60}분 뒤 다시 시도할게요."
            # 기다리는 동안에도 로그에 바로 보이게 한다
            print(hide_key(message, key), flush=True)
            time.sleep(wait)


def split_list(item, name):
    """"가,나"처럼 쉼표로 이어진 값을 목록으로 나눈다."""
    return [part.strip() for part in str(item.get(name) or "").split(",") if part.strip()]


def education_names(item):
    """학력 조건의 실제 이름 목록. 괄호 안의 쉼표에서는 나누지 않는다. 없으면 빈 목록"""
    text = str(item.get("acbgCondNmLst") or "")
    return [name.strip() for name in re.split(r",(?![^(]*\))", text) if name.strip()]


def is_graduate(name):
    """석사나 박사 학력인지 이름으로 확인한다. (화면의 isGraduateOnly와 같은 기준)"""
    return "석사" in name or "박사" in name


def report_education(items):
    """실제 응답의 학력 이름과 코드를 보여줄 줄과 경고를 만든다. 학력 때문에 저장을 막지는 않는다."""
    counts = {}
    mismatched = 0
    for item in items:
        names = education_names(item)
        codes = split_list(item, "acbgCondLst")
        if len(names) != len(codes):
            mismatched += 1
        for name in names:
            counts.setdefault(name, [0, set()])[0] += 1
        if len(names) == len(codes) == 1:
            counts[names[0]][1].add(codes[0])

    warnings = []
    if not counts:
        warnings.append("응답에 학력 이름(acbgCondNmLst)이 하나도 없어요. 화면에는 '학력 확인 필요'로 나와요.")
    if mismatched:
        warnings.append(f"학력 코드와 이름의 개수가 다른 공고가 {mismatched}개 있어요.")

    lines = ["| 실제 학력 이름 | 코드 | 공고 수 | 석·박사 |", "|---|---|---|---|"]
    for name, (count, codes) in sorted(counts.items()):
        cells = [name, ", ".join(sorted(codes)) or "확인 못 함", f"{count}개", "예" if is_graduate(name) else ""]
        lines.append("| " + " | ".join(shorten(cell).replace("~", "\\~") for cell in cells) + " |")
    empty = sum(not education_names(item) for item in items)
    lines += ["", f"학력이 비어 있는 공고: {empty}개", ""]
    return lines, warnings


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


def in_field(name, field):
    """실제 직무 분야 이름이 화면의 분야에 들어가는지 확인한다."""
    words, _ = FIELD_FILES[field]
    return any(word in name for word in words)


def is_field(item, field):
    return any(in_field(name, field) for name in split_list(item, "ncsCdNmLst"))


def is_mechanical(item):
    return is_field(item, "기계")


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
    """같은 내용을 로그와 실행 결과 화면에 모두 남기고, 분야별로 저장할 공고를 돌려준다."""
    warnings = []
    if len(items) != total:
        warnings.append(f"API가 알려준 전체 개수({total}개)와 받은 개수({len(items)}개)가 달라요.")

    # 실제 응답에 있는 직무 분야 이름을 모아서 어떤 이름을 썼는지 보여준다
    names = sorted({name for item in items for name in split_list(item, "ncsCdNmLst")})
    kept = {}
    columns = []
    for field in FIELD_FILES:
        matched = [name for name in names if in_field(name, field)]
        if not matched:
            warnings.append(f"실제 응답의 직무 분야 이름 중에 {field}에 해당하는 것이 없어요.")
        group = [item for item in items if is_field(item, field)]
        entry = [item for item in group if is_entry(item)]
        kept[field] = [item for item in entry if has_hire_type(item, HIRE_LABELS)]
        columns.append([
            field,
            "---",
            ", ".join(matched) or "없음",
            f"{len(group)}개",
            f"{len(entry)}개",
            f"{sum(has_hire_type(item, [REGULAR_CODE]) for item in entry)}개",
            f"{sum(has_hire_type(item, [REGULAR_CODE, INTERN_CODE]) for item in entry)}개",
            f"{len(kept[field])}개",
            f"{sum(has_hire_type(item, [TRIAL_CODE]) for item in kept[field])}개",
        ])

    education_lines, education_warnings = report_education(items)
    warnings += education_warnings

    skipped = [item for item in items if is_mechanical(item) and reasons_to_skip(item)]
    title_only = [
        item
        for item in items
        if not is_mechanical(item) and TITLE_PATTERN.search(str(item["recrutPbancTtl"]))
    ]

    counts = ", ".join(f"{field} {len(group)}개" for field, group in kept.items())
    headline = f"전체 {len(items)}개 중 {counts}가 남았어요."
    # ::notice와 ::warning은 실행 결과 화면의 Annotations에도 보인다
    print("::notice::" + headline)
    head = [f"## {headline}", ""]
    for warning in warnings:
        print("::warning::" + warning)
        head += [f"⚠️ **{warning}**", ""]
    head += [f"API가 알려준 전체 개수 {total}개, 받은 개수 {len(items)}개 ({pages}페이지)", ""]
    labels = [
        "단계",
        "---",
        "실제 직무 분야 이름",
        "해당 분야",
        "→ 신입 가능",
        "→ 정규직만 포함할 때",
        "→ 채용형 인턴도 포함할 때",
        "→ 체험형 인턴도 포함할 때 (저장 기준)",
        "저장한 공고 중 체험형 인턴을 뽑는 공고",
    ]
    head += ["| " + " | ".join(row) + " |" for row in zip(labels, *columns)]
    head += [
        "",
        "여러 분야를 뽑는 공고는 분야마다 한 번씩 세요.",
        "",
        "응답에 있는 모든 직무 분야 이름: " + " / ".join(shorten(name) for name in names),
        "",
        *education_lines,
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


def load_history():
    """지금까지 쌓은 기록을 읽는다. 읽지 못하면 덮어쓰지 않게 실패로 끝낸다."""
    try:
        with open(HISTORY, encoding="utf-8") as file:
            history = json.load(file)
        return {record["id"]: record for record in history}
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError):
        raise FetchError(f"지난 공고 기록({HISTORY})을 읽지 못했어요. 기록을 지키려고 멈췄어요.") from None


def keep_positions(job, history):
    """전에 상세 조회로 받아 둔 채용분야 이름이 있으면 그대로 이어서 쓴다. (채우는 일은 fetch_positions.py)"""
    positions = history.get(job["id"], {}).get("positions")
    return {**job, "positions": positions} if positions else job


def update_history(history, kept):
    """이번 공고를 기록에 더한다. 같은 공고 번호는 최신 내용으로 바꾼다."""
    records = {}
    for field, group in kept.items():
        for item in group:
            job = keep_positions(make_job(item), history)
            record = records.setdefault(job["id"], {**job, "fields": []})
            record["fields"].append(field)
    merged = {**history, **records}
    return sorted(merged.values(), key=lambda record: record["id"], reverse=True)


def save_contract(items, incomplete):
    """정규직·인턴 없이 무기계약직이나 비정규직만 뽑는 공고를 별도 파일에 저장하고, 보고서를 돌려준다."""
    for item in items:
        codes = split_list(item, "hireTypeLst")
        names = split_list(item, "hireTypeNmLst")
        for code, label in CONTRACT_LABELS.items():
            if codes and names and (code in codes) != (label in names):
                raise FetchError(f"고용형태 코드의 뜻이 예상과 달라요: {','.join(codes)}={','.join(names)}")

    # 전에 받아 둔 채용분야 이름은 이어서 쓴다. (채우는 일은 fetch_positions.py)
    try:
        with open(CONTRACT, encoding="utf-8") as file:
            saved = {job["id"]: job for job in json.load(file)}
    except FileNotFoundError:
        saved = {}

    jobs = []
    for item in items:
        fields = [field for field in FIELD_FILES if is_field(item, field)]
        if not fields or not is_entry(item) or has_hire_type(item, HIRE_LABELS) or not has_hire_type(item, CONTRACT_LABELS):
            continue
        codes = split_list(item, "hireTypeLst")
        job = {**make_job(item), "hireTypes": [label for code, label in CONTRACT_LABELS.items() if code in codes]}
        jobs.append({**keep_positions(job, saved), "fields": fields})
    if incomplete and not jobs:
        raise FetchError("전체 공고를 다 받지 못했는데 0개라서 믿을 수 없어요.")
    save(CONTRACT, jobs)

    lines = [
        f"## 무기계약직·비정규직 (신입 가능): {len(jobs)}개",
        "",
        "메일과 지난 공고 기록에는 넣지 않고 따로 저장했어요.",
        "",
        "| 분야 | 무기계약직 (기본으로 보임) | 비정규직 (\"계약직 포함\"을 켜면 보임) |",
        "|---|---|---|",
    ]
    for field in FIELD_FILES:
        group = [job for job in jobs if field in job["fields"]]
        permanent = sum("무기계약직" in job["hireTypes"] for job in group)
        lines.append(f"| {field} | {permanent}개 | {len(group) - permanent}개 |")
    return "\n".join(lines) + "\n"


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
        (items, total, pages), attempt = fetch_with_retry(key)
        # 저장하지 않을 공고까지 모두 검사해서 응답 모양이 바뀌면 바로 알아챈다
        checked = [make_job(item) for item in items]
        if not any(job["url"] for job in checked):
            raise FetchError("srcUrl에 웹 주소가 하나도 없어요. 공고 링크 항목이 아닌 것 같아요.")
        check_codes(items)
        kept = report(items, total, pages, key)
        # 0개는 전체 공고를 빠짐없이 받았을 때만 믿는다
        incomplete = len(items) != total
        if incomplete and not kept["기계"]:
            raise FetchError(
                f"조건에 맞는 기계 공고가 0개인데, 전체 {total}개 중 {len(items)}개만 받아서 믿을 수 없어요."
            )
        saved = load_history()
        history = update_history(saved, kept)
        for field, group in kept.items():
            if incomplete and not group:
                # 다른 분야 때문에 기계 공고 저장까지 막히지 않게 이 파일만 건너뛴다
                warning = f"{field} 공고가 0개인데 전체를 다 받지 못해서, {field} 파일은 바꾸지 않았어요."
                print("::warning::" + warning)
                add_summary(f"⚠️ **{warning}**\n")
                continue
            save(FIELD_FILES[field][1], [keep_positions(make_job(item), saved) for item in group])
        save(HISTORY, history)
        save(STATUS, {"checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        try:
            contract_report = save_contract(items, incomplete)
        except (FetchError, OSError, ValueError, KeyError, TypeError) as error:
            # 위에서 저장한 공고와 메일에는 영향이 없게 알리기만 한다
            contract_report = f"⚠️ 무기계약직·비정규직 파일은 바꾸지 않았어요. ({shorten(error)})"
            print("::warning::" + contract_report.replace("%", "%25"))
        print(contract_report)
        add_summary(contract_report)
    except BlockedError as error:
        # 워크플로가 이 종료 코드를 보고 새 컴퓨터에서 다시 시도한다
        reason = hide_key(str(error), key)
        print("::warning::" + reason.replace("%", "%25") + " / 다른 컴퓨터에서 다시 시도할게요.")
        add_summary(f"## 🔁 다른 컴퓨터에서 다시 시도할게요\n\n이 컴퓨터에서는 API 서버에 접속되지 않았어요. {reason}")
        return MOVE_CODE
    except FetchError as error:
        reason = hide_key(str(error), key)
        print("::error::" + reason.replace("%", "%25") + " (기존 공고 파일은 그대로예요)")
        add_summary(f"## ❌ 실패\n\n{reason}\n\n기존 공고 파일은 그대로예요.")
        return 1

    counts = ", ".join(f"{field} {len(group)}개" for field, group in kept.items())
    result = f"{attempt}번 만에 성공했어요. 공고를 저장할게요. ({counts})"
    print(result)
    add_summary(f"## ✅ 성공\n\n{result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
