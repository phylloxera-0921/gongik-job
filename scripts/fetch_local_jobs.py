"""지방공기업 공고를 받아 신입이 지원할 수 있는 정규직·무기계약직·인턴·계약직 공고를 저장한다. (제주 제외)

- fetch_jobs.py가 중앙 공고를 저장한 다음에 실행한다. 실패해도 중앙 공고 파일은 건드리지 않는다.
- data/local-jobs.json: 지금 올라와 있는 공고 중 화면의 분야에 맞거나, 맞는지 확인이 필요한 공고.
  기간제·계약직은 분야가 확실한 것만 넣는다
- data/local-history.json: 조건에 맞는 공고를 분야와 상관없이 계속 쌓은 기록. 마감돼도 지우지 않는다
- data/local-status.json: 모든 지역을 빠짐없이 확인한 마지막 시각
"""

import json
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from try_local_jobs import LocalClient, clean
from try_past_jobs import escape

JOBS = "data/local-jobs.json"
HISTORY = "data/local-history.json"
STATUS = "data/local-status.json"

# 2026-12-23 시험 조회에서 확인한 지역 코드. 제주(007016)는 조회하지 않는다
CODES = {
    "007001": "서울", "007002": "부산", "007003": "대구", "007004": "인천", "007006": "대전",
    "007007": "울산", "007008": "경기", "007009": "강원", "007010": "충북", "007011": "충남",
    "007012": "전북", "007013": "전남·광주", "007014": "경북", "007015": "경남", "007017": "세종",
}
# 시험 조회 때 공고가 0개라 어느 지역인지 모르는 코드. 공고가 생기면 놓치지 않게 같이 조회한다
UNKNOWN_CODES = ["007005", "007018", "007019", "007020"]
EXCLUDED = "제주"
# 응답의 지역 이름(SIDO_CD)을 화면에 보여줄 짧은 이름으로 바꾼다
REGIONS = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천",
    "대전광역시": "대전", "울산광역시": "울산", "경기도": "경기", "강원특별자치도": "강원",
    "충청북도": "충북", "충청남도": "충남", "전북특별자치도": "전북", "전남광주통합특별시": "전남·광주",
    "경상북도": "경북", "경상남도": "경남", "세종특별자치시": "세종",
}

FULL_PAGE = 100  # 한 지역이 이만큼이면 빠진 공고가 있을 수 있다
MAX_PAGES = 5
MAX_REQUESTS = 60
SHORT_WAITS = [5, 20]  # 연결이 끊기면 기다릴 시간(초). 자동 갱신이 늦어지지 않게 짧게
MAX_FAILURES = 3  # 연달아 이만큼의 지역이 실패하면 멈춘다
MAX_SECONDS = 210  # 이 시간이 지나면 새로 조회하지 않는다. 단계의 제한 시간(6분) 전에 저장까지 끝내려고

FIELDS = ["NO", "ENT_TITLE", "ENT_NAME", "SIDO_CD", "PUB_DATE", "PUB_END_DATE", "URL", "ENT_RECRUIT", "EMPLOY_GB", "JOB_TYPE", "LOCAL_YN", "LOCAL_NAME"]
ENTRY = {"신입", "신입+경력"}
KNOWN_ENTRY = ENTRY | {"경력"}
REGULAR = "일반정규직"
PERMANENT = "무기계약직"
CONTRACTS = {"기간제", "일반계약직", "전문계약직"}
KNOWN_TYPES = {REGULAR, PERMANENT, *CONTRACTS, "인턴", "비상임"}
UNKNOWN_INTERN = "인턴(유형 확인 필요)"

# 채용 공고가 아니라 결과나 일정을 알리는 글
NOTICE = re.compile(
    r"합격|임용\s*등록|(채용|전형|시험|심사)\s*결과|결과\s*(발표|공고|안내)|"
    r"(면접|필기|서류)\s*(시험|전형|심사)?\s*(일정|장소|안내|시행)|(채용|공고)\s*(취소|철회)"
)

# "단기계약", "중장기계획", "기계식 주차", "기계경비"처럼 기계직이 아닌 말은 뺀다
MECHANICAL = re.compile(r"기계(?!약|획|식|경비|체조|속|산업|부품|연구|측|층|좌)")
# 기계직일 수도 있는 시설·설비 일
RELATED = re.compile(
    r"시설\s*관리|시설직|시설물|청사\s*관리|설비|공조|냉동|보일러|열관리|배관|플랜트|정비|"
    r"기술직|기능직|기술\s*\d|공업직|공업\s*\d"
)
# 자격증을 여러 분야에서 받거나 일부 직급에만 요구하는지
MIXED_LICENSE = re.compile(r"전기|환경|소방|건축|토목|화공|안전|통신|전자|한정|또는")
# 기계직이 아닌 것을 알 수 있는 일
OTHER_JOB = re.compile(
    r"간호|의사|전문의|의무직|진료|약사|치료사|치위생|임상|방사선|병리|응급|요양|영양|조리|미화|청소|경비|주차|"
    r"운전|버스|복지|돌봄|보육|교사|교육|강사|지도|상담|수영|헬스|체육|사서|도서|문화|공연|전시|학예|예술|연구|"
    r"행정|사무|회계|재무|경영|기획|홍보|마케팅|감사|전산|정보|투자|금융|보증|이사|임원|대표|원장|실장|처장|팀장|"
    r"본부장|센터장|전문위원|변호사|노무|원무|역무|매표|건축|토목|전기|조경|소방|통신|환경|관광|수의|청소년|디자인|사장|계획\s*수립|사감|무용|회원관리"
)

# 기계 말고 다른 분야를 가르는 규칙. recruit: 직무 분야 칸, text: 제목·직급·업무 내용, license: 자격증 칸
OTHER_FIELDS = {
    "전기·전자": {
        "recruit": re.compile("전기|전자"),
        "text": re.compile(r"전기(?!차|자동차|요금)|전자(?!책|도서|결재|우편|정부|문서|입찰|상거래|제품)"),
        "license": re.compile(r"전기(?!차|자동차)|전자"),
    },
    "화학": {
        "recruit": re.compile("화학"),
        "text": re.compile("화학|화공"),
        "license": re.compile("화학|화공|위험물"),
    },
    "건설": {
        "recruit": re.compile("건설"),
        "text": re.compile("건축|토목|건설(?!기계)"),
        "license": re.compile("건축|토목|건설(?!기계)"),
    },
    "전산·IT": {
        "recruit": re.compile("정보통신"),
        "text": re.compile(r"전산|정보통신|정보보안|정보처리|(?<!개인)정보보호|빅데이터|데이터베이스|소프트웨어|(?<![A-Za-z])(?:ICT|IT)(?![A-Za-z])"),
        "license": re.compile("전산|정보통신|정보보안|정보처리"),
    },
    "사무": {
        "recruit": re.compile("사무"),
        "text": re.compile(r"사무(?!소|국|처|실|관|총장)|행정(?!복지|구역|심판|과\s)|회계|경영지원|총무|인사(?=\s*(?:[,·ㆍ/]|관리|업무|담당|노무))"),
    },
    "환경·안전": {
        "recruit": re.compile("환경"),
        "text": re.compile(r"환경\s*(?:기사|직|관리|공학|분야|보전|기술)|대기환경|수질|폐수|하수|폐기물|소각|에너지|산업안전|소방안전|안전\s*관리(?!요원|비)|보건관리자"),
        "license": re.compile("환경|수질|폐기물|에너지관리|산업안전|소방안전"),
    },
    "연구": {
        "recruit": re.compile("연구"),
        # 기관 이름의 "연구원"과 헷갈리지 않게, 앞에 다른 글자가 붙지 않은 것만
        "text": re.compile(r"연구직|연구위원|연구사|연구보조|(?<![가-힣])(?:선임|책임|전문|위촉|초빙|전임)?연구원(?=\s*(?:채용|모집|공개|[(),·\d])|$)"),
    },
}
# 시설·설비 일은 이 분야일 수도 있다
FACILITY_FIELDS = {"전기·전자", "건설"}
# OTHER_JOB에 없지만 어떤 일인지 분명한 말
CLEAR_JOB = re.compile(r"보안요원|안전요원|간병|세탁|주방|배식|급식|바리스타|매점|안내원|계산원|검침|시설경비|보건직")
OTHER_LICENSE = re.compile("간호|조리|의사|사회복지사|보육|상담사|지도사|치료사")
# 직책이나 사무 일을 가리키는 말이라서, 다른 일을 뽑는다는 근거가 되지 않는다
NOT_OTHER = re.compile("실장|처장|팀장|본부장|센터장")
OFFICE_WORDS = re.compile("경영|경제|기획|재무|홍보|감사|노무")
# 사장이나 임원을 뽑는 공고
EXECUTIVE = re.compile(r"임원|사장|대표이사|상임이사|이사장")
ORGANIZATION = re.compile(
    r"[가-힣A-Za-z·]*(?:공단|공사|재단|진흥원|연구원|의료원|기술원|병원|테크노파크|사회서비스원|수련원|지원센터)(?=[^가-힣]|$)"
)

# 계약 기간: "계약기간: 1년", "근무기간 2027.1.1.~12.31."처럼 이름표가 붙었거나 "기간제(6개월)"처럼 바로 옆에 적힌 것만
PERIOD_VALUE = (
    r"(?:(?:채용|임용|계약|근로|근무)\s*(?:일|시작일|개시일)?\s*(?:로?부터|~)\s*)?"
    r"(?:(?:\d{2,4}\s*[.년]\s*)?\d{1,2}\s*[.월]\s*\d{1,2}\s*[.일]?\s*(?:\([가-힣]\))?\s*(?:~|-|부터)\s*"
    r"(?:\d{2,4}\s*[.년]\s*)?\d{1,2}\s*[.월]\s*\d{1,2}\s*[.일]?|\d+\s*개월|\d{1,2}\s*년(?!\s*\d))"
)
PERIODS = [
    re.compile(rf"(?:계약|근로|근무|고용|임용)\s*기간\s*[:：\-)]?\s*({PERIOD_VALUE})"),
    re.compile(r"(?:기간제|계약직)[가-힣]*\s*\(\s*(\d+\s*개월|\d\s*년)\s*\)"),
]

# 자격 칸의 "경력 3년 이상", "3년 이상 경력자"
CAREERS = [
    re.compile(r"경력[^0-9]{0,8}(\d+)\s*(년|개월)\s*이상"),
    re.compile(r"(\d+)\s*(년|개월)\s*이상[^0-9]{0,12}경력"),
]
# 경력 대신 자격증이나 학력으로도 되거나, 우대 사항이거나, 일부 직급만 해당하면 분명하지 않다
OPTIONAL_CAREER = re.compile(
    r"우대|가점|한정|(?:자격증?|면허증?|기사|기능사|학위|졸업자?|소지자?|취득자?)\s*(?:또는|이거나|혹은)|"
    r"(?:또는|이거나|혹은).*(?:자격증|면허|기사|기능사|학위|졸업)"
)


class ShortClient(LocalClient):
    """요청 수를 세면서 조회한다. 연결이 끊기면 잠깐씩만 기다렸다가 다시 시도한다."""

    def get_page(self, page, start, end):
        waits = list(SHORT_WAITS)
        while True:
            if self.requests >= self.max_requests:
                raise base.FetchError(f"요청이 {self.max_requests}번이 돼서 멈췄어요.")
            self.requests += 1
            try:
                return self.send(page, start, end)
            except base.TemporaryError:
                if not waits:
                    raise
                time.sleep(waits.pop(0))


def value(row, name):
    text = " ".join(str(row.get(name) or "").split())
    return "" if text in ("-", "null") else text


def fetch_region(client, code, warnings):
    """한 지역의 공고를 {공고 번호: 줄}로 받는다. 2쪽이 1쪽과 같으면 더하지 않는다."""
    rows = {}
    label = CODES.get(code, code)
    for page in range(1, MAX_PAGES + 1):
        found = {value(row, "NO"): row for row in client.get_page(page, code, "")["rows"]}
        new = {number: row for number, row in found.items() if number not in rows}
        rows.update(new)
        if page == 1 and len(rows) >= FULL_PAGE:
            warnings.append(f"{label} 공고가 {len(rows)}개예요. 한 번에 받을 수 있는 개수를 넘어 빠진 공고가 있을 수 있어요.")
        if not new or len(found) < FULL_PAGE:
            break
    return rows


def fetch_all(client, warnings):
    """(공고 줄 목록, 지역 코드별 받은 개수, 실패한 코드)를 돌려준다."""
    rows = {}
    counts = {}
    failed = []
    failures = 0
    started = time.monotonic()
    for code in [*CODES, *UNKNOWN_CODES]:
        if failures >= MAX_FAILURES or time.monotonic() - started > MAX_SECONDS:
            failed.append(code)
            continue
        try:
            found = fetch_region(client, code, warnings)
        except base.FetchError as error:
            warnings.append(f"{CODES.get(code, code)} 조회 실패: {error}")
            failed.append(code)
            failures += 1
            # 인증키나 활용신청 문제면 다른 지역도 똑같으니 멈춘다
            if not counts and not isinstance(error, base.TemporaryError):
                failures = MAX_FAILURES
            continue
        failures = 0
        counts[code] = len(found)
        rows.update(found)
    return list(rows.values()), counts, failed


def check_rows(rows, warnings):
    """항목 이름이 바뀌면 멈추고, 처음 보는 값이 있으면 짐작하지 않고 알려준다."""
    names = {name for row in rows for name in row}
    missing = [name for name in FIELDS if name not in names]
    if missing:
        raise base.FetchError(f"예상한 항목이 응답에 없어요: {', '.join(missing)}")
    for name, known in (("EMPLOY_GB", KNOWN_ENTRY), ("JOB_TYPE", KNOWN_TYPES), ("SIDO_CD", REGIONS)):
        unknown = sorted({value(row, name) for row in rows} - set(known))
        unknown = [text or "비어 있음" for text in unknown if not text.startswith(EXCLUDED)]
        if unknown:
            warnings.append(f"처음 보는 {name} 값이 있어요: {clean(', '.join(unknown))}")


def hire_types(row):
    """화면에 보여줄 고용형태. 비상임처럼 보여주지 않는 것이면 빈 목록"""
    text = f"{value(row, 'ENT_TITLE')} {value(row, 'POSITION')}"
    job_type = value(row, "JOB_TYPE")
    names = {REGULAR: ["정규직"], PERMANENT: [PERMANENT]}.get(job_type, [])
    is_doctor = re.search("수련의|전공의|레지던트", text)
    if (job_type == "인턴" or re.search(r"(청년|체험형|채용형|채용연계형)\s*인턴|인턴\s*\(", text)) and not is_doctor:
        kinds = []
        if re.search("채용형|채용연계형|정규직\\s*전환", text):
            kinds.append("채용형 인턴")
        if "체험형" in text:
            kinds.append("체험형 인턴")
        names += kinds or [UNKNOWN_INTERN]
    if not names and job_type in CONTRACTS and not is_doctor:
        names = [job_type]
    return names


def is_contract(job):
    return all(name in CONTRACTS for name in job["hireTypes"])


def is_shown(job):
    """기계 화면에 보여줄 공고인지. 기간제·계약직은 기계직이 확실한 것만"""
    return job["mechanical"] == "yes" or job["mechanical"] == "check" and not is_contract(job)


def is_saved(job):
    """화면의 분야 중 하나에라도 보여줄 공고인지. 기간제·계약직은 분야가 확실한 것만"""
    judged = job["fields"].values()
    return "yes" in judged or bool(judged) and not is_contract(job)


def contract_period(row):
    """계약 기간이 분명히 적혀 있으면 그대로, 아니면 빈 글자"""
    for name in ("ENT_TITLE", "POSITION", "DUTY_DETAIL", "JOB_SEEK_ETC"):
        for pattern in PERIODS:
            found = pattern.search(value(row, name))
            if found:
                return found.group(1).strip()
    return ""


def career(row):
    """자격 칸에 필요한 경력이 분명히 적혀 있으면 "경력 3년 이상"처럼, 아니면 빈 글자"""
    found = []
    for number in range(1, 5):
        text = value(row, f"ENT_LICENSE{number}")
        if OPTIONAL_CAREER.search(text):
            continue
        match = next(filter(None, (pattern.search(text) for pattern in CAREERS)), None)
        if match:
            found.append(f"{int(match[1])}{match[2]} 이상")
    return "경력 " + ", ".join(dict.fromkeys(found)) if found else ""


def around(pattern, text):
    """판단한 말의 앞뒤 15글자"""
    found = pattern.search(text)
    return clean(text[max(found.start() - 15, 0):found.end() + 15])


def judge(row):
    """(판단, 이유)를 돌려준다. 판단은 yes(기계직), check(확인 필요), no(다른 분야)"""
    # 기관 이름 속의 "시설관리", "문화", "연구"를 하는 일로 잘못 읽지 않게 먼저 지운다
    name = re.sub(r"재단법인|주식회사|\((재|주)\)|㈜", "", value(row, "ENT_NAME")).strip()

    def without_name(text):
        return ORGANIZATION.sub(" ", text.replace(name, " ") if name else text)

    texts = {
        "제목": without_name(value(row, "ENT_TITLE")),
        "직급": without_name(value(row, "POSITION")),
        "업무 내용": without_name(value(row, "DUTY_DETAIL")),
    }
    licenses = " / ".join(filter(None, (value(row, f"ENT_LICENSE{number}") for number in range(1, 5))))
    recruit = value(row, "ENT_RECRUIT")

    if MECHANICAL.search(recruit):
        return "yes", f"직무 분야: {clean(recruit)}"
    for label, text in texts.items():
        if MECHANICAL.search(text):
            return "yes", f"{label}: {around(MECHANICAL, text)}"
    if MECHANICAL.search(licenses):
        sure = not MIXED_LICENSE.search(licenses)
        return "yes" if sure else "check", f"자격증: {around(MECHANICAL, licenses)}" + ("" if sure else " (다른 분야도 가능)")
    for label, text in {**texts, "자격증": licenses}.items():
        if RELATED.search(text):
            return "check", f"{label}에 시설·설비 관련 말: {around(RELATED, text)}"
    for label, text in texts.items():
        if OTHER_JOB.search(text):
            return "no", f"{label}: {around(OTHER_JOB, text)}"
    # "업무보조 등"처럼 업무 내용이 있어도 어느 분야인지 알 수 없으면 다른 분야로 단정하지 않는다
    return "check", f"제목과 업무 내용으로 분야를 알 수 없음 (직무 분야: {clean(recruit) or '비어 있음'})"


def judge_fields(row):
    """화면의 분야마다 {분야: (판단, 이유)}를 돌려준다. 다른 분야인 것은 넣지 않는다."""
    judged = {}
    mechanical = judge(row)
    if mechanical[0] != "no":
        judged["기계"] = mechanical

    title = value(row, "ENT_TITLE")
    if EXECUTIVE.search(title) and "직원" not in title:
        return judged
    name = re.sub(r"재단법인|주식회사|\((재|주)\)|㈜", "", value(row, "ENT_NAME")).strip()
    raw = [text.replace(name, " ") if name else text for text in (title, value(row, "POSITION"), value(row, "DUTY_DETAIL"))]
    recruit = value(row, "ENT_RECRUIT")
    licenses = " / ".join(filter(None, (value(row, f"ENT_LICENSE{number}") for number in range(1, 5))))

    def texts_for(field):
        """(제목과 직급, 업무 내용)에서 이 분야와 헷갈리는 말을 지운다."""
        if field == "연구":
            texts = raw
        else:
            # "연구직(행정,경제)"의 행정은 행정직이 아니라 연구 주제다
            texts = [ORGANIZATION.sub(" ", re.sub(r"연구직\s*\([^)]*\)", "연구직", text)) for text in raw]
        return " / ".join(texts[:2]), texts[2]

    named = {}
    for field, rule in OTHER_FIELDS.items():
        found = rule["text"].search(texts_for(field)[0])
        if found:
            named[field] = found
    # 제목이나 직급에 분야가 적혀 있으면, 적혀 있지 않은 분야는 다른 분야로 본다
    clear = bool(named) or mechanical[0] == "yes"

    for field, rule in OTHER_FIELDS.items():
        head, duty = texts_for(field)
        # 이 분야의 말을 지우고도 다른 일을 가리키는 말이 남아 있는지
        rest, rest_duty = (NOT_OTHER.sub(" ", rule["text"].sub(" ", text)) for text in (head, duty))
        if field == "사무":
            rest, rest_duty = OFFICE_WORDS.sub(" ", rest), OFFICE_WORDS.sub(" ", rest_duty)
        other = OTHER_JOB.search(rest) or CLEAR_JOB.search(rest)
        other_duty = OTHER_JOB.search(rest_duty) or CLEAR_JOB.search(rest_duty)
        certificate = rule["license"].search(licenses) if "license" in rule else None
        if field in named:
            judged[field] = "yes", f"제목·직급: {around(rule['text'], head)}"
        elif rule["recruit"].search(recruit):
            sure = not other and not RELATED.search(rest) and not clear
            judged[field] = "yes" if sure else "check", f"직무 분야: {clean(recruit)}" + ("" if sure else " (제목은 다른 일일 수 있음)")
        elif rule["text"].search(duty):
            sure = not other and not other_duty and not clear
            judged[field] = "yes" if sure else "check", f"업무 내용: {around(rule['text'], duty)}"
        elif certificate:
            others = [rule2["license"] for name2, rule2 in OTHER_FIELDS.items() if name2 != field and "license" in rule2]
            mixed = re.search("한정|또는", licenses) or any(pattern.search(licenses) for pattern in [*others, MECHANICAL])
            sure = not mixed and not other and not RELATED.search(head)
            judged[field] = "yes" if sure else "check", f"자격증: {around(rule['license'], licenses)}" + ("" if sure else " (다른 분야도 가능)")
        elif clear or other or other_duty or OTHER_LICENSE.search(licenses):
            continue
        elif RELATED.search(" / ".join([head, duty, licenses])):
            if field in FACILITY_FIELDS:
                judged[field] = "check", "시설·설비 관련 일"
        else:
            judged[field] = "check", "제목과 업무 내용으로 분야를 알 수 없음"
    return judged


def saved_row(job):
    """저장해 둔 공고를 judge_fields가 읽는 모양으로 되돌린다."""
    return {
        "ENT_NAME": job["organization"], "ENT_TITLE": job["title"], "ENT_RECRUIT": job["recruit"],
        "POSITION": job["position"], "DUTY_DETAIL": job["duty"],
        **{f"ENT_LICENSE{number}": text for number, text in enumerate(job["licenses"], 1)},
    }


def with_fields(job):
    """분야를 나누기 전에 저장한 공고에 분야를 더한다."""
    if "fields" in job:
        return job
    return {**job, "fields": {field: judged for field, (judged, _) in judge_fields(saved_row(job)).items()}}


def make_job(row, today):
    """화면과 기록에 저장할 모양으로 바꾼다."""
    number = value(row, "NO")
    if not re.fullmatch(r"[0-9]+", number) or not value(row, "ENT_NAME") or not value(row, "ENT_TITLE"):
        raise base.FetchError("공고 번호, 기관명, 제목 중 비어 있거나 모양이 다른 것이 있어요.")
    url = value(row, "URL")
    if not re.match(r"https?://", url, re.IGNORECASE):
        url = ""
    deadline = base.make_date(value(row, "PUB_END_DATE"), "마감일")
    # 9999-12-31처럼 1년 넘게 남은 날짜는 실제 마감일로 보기 어려워서 비워 둔다
    if deadline > (today + timedelta(days=366)).isoformat():
        deadline = ""
    limited = value(row, "LOCAL_YN") == "Y"
    region = value(row, "SIDO_CD")
    judged, reason = judge(row)
    fields = judge_fields(row)
    return {
        "id": int(number),
        "organization": value(row, "ENT_NAME"),
        "title": value(row, "ENT_TITLE"),
        "startDate": base.make_date(value(row, "PUB_DATE"), "시작일"),
        "deadline": deadline,
        "hireTypes": hire_types(row),
        "url": url,
        "region": REGIONS.get(region, region),
        # 거주지 제한이 있다고 나온 공고만 지역을 적는다. 비어 있어도 제한이 없다는 뜻은 아니다
        "residence": (value(row, "LOCAL_NAME") or "지역은 공고문 확인") if limited else "",
        "contractPeriod": contract_period(row),
        "career": career(row),
        "mechanical": judged,
        "reason": reason,
        # 화면의 분야마다 yes(확실) 또는 check(확인 필요). 다른 분야는 적지 않는다
        "fields": {field: result for field, (result, _) in fields.items()},
        # 나중에 다른 분야도 가를 수 있게 원문을 남긴다
        "recruit": value(row, "ENT_RECRUIT"),
        "position": clean(value(row, "POSITION")),
        "duty": clean(value(row, "DUTY_DETAIL")),
        "licenses": [clean(text) for text in (value(row, f"ENT_LICENSE{number}") for number in range(1, 5)) if text],
    }


def load(path):
    try:
        with open(path, encoding="utf-8") as file:
            return {job["id"]: job for job in json.load(file)}
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError):
        raise base.FetchError(f"{path}을 읽지 못했어요. 기록을 지키려고 멈췄어요.") from None


def select(rows, today, warnings):
    """조건을 차례로 적용한다. (조건별 개수, 남은 공고, 빠진 공고)를 돌려준다."""
    steps = []
    rows = [row for row in rows if not value(row, "SIDO_CD").startswith(EXCLUDED)]
    steps.append(("받은 공고 (제주 제외)", len(rows)))
    dropped = {"채용이 아니라고 보고 뺀 글": [], "신입 조건에서 빠진 공고": [], "고용형태에서 빠진 공고": []}

    def keep(rows, test, label, reason):
        dropped[label] = [(row, reason(row)) for row in rows if not test(row)]
        return [row for row in rows if test(row)]

    rows = keep(rows, lambda row: not NOTICE.search(value(row, "ENT_TITLE")), "채용이 아니라고 보고 뺀 글",
                lambda row: "제목: " + around(NOTICE, value(row, "ENT_TITLE")))
    steps.append(("→ 합격자 발표 등 채용이 아닌 글 제외", len(rows)))
    rows = keep(rows, lambda row: value(row, "EMPLOY_GB") in ENTRY, "신입 조건에서 빠진 공고",
                lambda row: "신입/경력: " + (clean(value(row, "EMPLOY_GB")) or "비어 있음"))
    steps.append(("→ 신입 가능", len(rows)))
    rows = keep(rows, hire_types, "고용형태에서 빠진 공고",
                lambda row: "고용형태: " + (clean(value(row, "JOB_TYPE")) or "비어 있음"))
    steps.append(("→ 정규직·무기계약직·인턴·계약직 (기록에 쌓는 기준)", len(rows)))
    jobs = []
    for row in rows:
        try:
            jobs.append(make_job(row, today))
        except base.FetchError as error:
            warnings.append(f"공고 하나를 건너뛰었어요 ({clean(value(row, 'NO'))}): {error}")
    steps += [(f"　· {label}", len(group)) for label, group in split(jobs)]
    return steps, jobs, dropped


def split(jobs):
    """실행 결과에 나눠서 보여줄 묶음"""
    def group(judged, contract):
        return [job for job in jobs if job["mechanical"] == judged and is_contract(job) == contract]

    return [
        ("기계직", group("yes", False)),
        ("기계직 확인 필요", group("check", False)),
        ("다른 분야 (기록에만 저장)", group("no", False)),
        ("계약직: 기계직 (\"계약직 포함\"을 켜면 보임)", group("yes", True)),
        ("계약직: 기계직인지 확실하지 않음 (기록에만 저장)", group("check", True)),
        ("계약직: 다른 분야 (기록에만 저장)", group("no", True)),
    ]


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(escape(str(cell)) for cell in row) + " |" for row in rows] + [""]


def field_lines(jobs):
    """분야마다 몇 개인지와, 분야가 맞는지 살펴볼 수 있게 이유를 보여준다. 기계는 아래에 따로 자세히 나온다"""
    counts = []
    sure = []
    for field in ["기계", *OTHER_FIELDS]:
        groups = [
            [job for job in jobs if job["fields"].get(field) == result and is_contract(job) == contract]
            for result, contract in (("yes", False), ("check", False), ("yes", True))
        ]
        counts.append([field, *map(len, groups)])
        if field != "기계":
            for job in groups[0] + groups[2]:
                reason = judge_fields(saved_row(job)).get(field, ("", ""))[1]
                sure.append([field, job["region"], clean(job["organization"]), clean(job["title"]), ", ".join(job["hireTypes"]), reason])
    return [
        "### 분야별 지방 공고", "",
        *table(["분야", "확실함", "확인 필요", "계약직 (켜면 보임)"], counts),
        "분야를 알 수 없는 공고는 여러 분야의 \"확인 필요\"에 함께 들어가요.", "",
        *folded(f"기계 말고 다른 분야가 확실한 공고: {len(sure)}개", table(["분야", "지역", "기관", "제목", "고용형태", "이유"], sure)),
    ]


def folded(title, lines):
    """길어서 접어 두는 표"""
    return ["<details>", f"<summary>{title}</summary>", "", *lines, "</details>", ""]


def make_report(steps, jobs, dropped, counts, warnings, requests):
    lines = ["## 지방공기업 공고", ""]
    lines += [f"⚠️ {escape(warning)}\n" for warning in warnings]
    lines += table(["조건", "공고 수"], steps)
    types = Counter(name for job in jobs for name in job["hireTypes"])
    lines += ["고용형태: " + (", ".join(f"{name} {count}개" for name, count in types.items()) or "없음"), ""]
    lines += field_lines(jobs)
    for title, group in split(jobs):
        rows = table(["지역", "기관", "제목", "고용형태", "이유", "경력·계약 기간"], [
            (job["region"], clean(job["organization"]), clean(job["title"]), ", ".join(job["hireTypes"]), job["reason"],
             " / ".join(filter(None, (job["career"], job["contractPeriod"]))) or "적혀 있지 않음")
            for job in group
        ])
        title = f"{title}: {len(group)}개"
        # 화면에 안 나오는 공고는 많아서 접어 둔다
        lines += [f"### {title}", "", *rows] if group and is_shown(group[0]) else folded(title, rows)
    for title, group in dropped.items():
        lines += folded(f"{title}: {len(group)}개", table(["지역", "기관", "제목", "이유"], [
            (REGIONS.get(value(row, "SIDO_CD"), clean(value(row, "SIDO_CD"))), clean(value(row, "ENT_NAME")), clean(value(row, "ENT_TITLE")), reason)
            for row, reason in group
        ]))
    lines += [
        "지역별 받은 공고: " + ", ".join(f"{CODES.get(code, code)} {count}" for code, count in counts.items()),
        "",
        f"요청 수: {requests}번 (최대 {MAX_REQUESTS}번)",
    ]
    return "\n".join(lines) + "\n"


def main():
    key = ""
    try:
        key = base.read_key()
        warnings = []
        today = (datetime.now(timezone.utc) + timedelta(hours=9)).date()
        client = ShortClient(key, MAX_REQUESTS)
        rows, counts, failed = fetch_all(client, warnings)
        if not rows:
            raise base.FetchError("받은 공고가 없어요. " + " / ".join(warnings))
        check_rows(rows, warnings)
        steps, jobs, dropped = select(rows, today, warnings)

        # 조회하지 못한 지역은 전에 받아 둔 공고를 그대로 둔다
        lost = [CODES[code] for code in failed if code in CODES]
        kept = [job for job in load(JOBS).values() if job["region"] in lost]
        if lost:
            warnings.append(f"조회하지 못한 지역({', '.join(lost)})은 전에 받은 공고 {len(kept)}개를 그대로 뒀어요.")
        history = {number: with_fields(job) for number, job in load(HISTORY).items()}
        history.update({job["id"]: job for job in jobs})
        shown = {job["id"]: job for job in [*map(with_fields, kept), *jobs] if is_saved(job)}

        def newest(records):
            return sorted(records.values(), key=lambda job: job["id"], reverse=True)

        base.save(HISTORY, newest(history))
        base.save(JOBS, newest(shown))
        if not lost:
            base.save(STATUS, {"checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        report = base.hide_key(make_report(steps, jobs, dropped, counts, warnings, client.requests), key)
        for warning in warnings:
            print("::warning::지방: " + base.hide_key(warning, key).replace("%", "%25"))
        print(report)
        base.add_summary(report)
    except (base.FetchError, OSError) as error:
        reason = base.hide_key(str(error), key)
        print("::warning::지방 공고를 갱신하지 못했어요. 중앙 공고는 그대로 저장돼요. " + reason.replace("%", "%25"))
        base.add_summary(f"## ⚠️ 지방공기업 공고 갱신 실패\n\n{escape(reason)}\n\n전에 저장한 지방 공고는 그대로예요.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
