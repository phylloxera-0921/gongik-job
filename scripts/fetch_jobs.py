"""공공기관 채용정보 API에서 진행 중인 공고를 받아 data/jobs.json에 저장한다.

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

API_URL = "https://apis.data.go.kr/1051000/recruitment/list"
OUTPUT = "data/jobs.json"
ROWS = 100
MAX_PAGES = 100
RETRY_WAIT = 3

# API 응답에 꼭 있어야 하는 항목 이름 (srcUrl은 추정이라 실행할 때 확인)
FIELDS = [
    "recrutPblntSn",
    "instNm",
    "recrutPbancTtl",
    "pbancBgngYmd",
    "pbancEndYmd",
    "srcUrl",
]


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
    return unique


def make_job(item):
    def text(name):
        value = item.get(name)
        return "" if value is None else str(value).strip()

    if not text("recrutPblntSn") or not text("instNm") or not text("recrutPbancTtl"):
        raise FetchError("공고 번호, 기관명, 제목 중 비어 있는 것이 있어요.")

    deadline = text("pbancEndYmd")
    if deadline:
        match = re.fullmatch(r"(\d{4})[-.]?(\d{2})[-.]?(\d{2})", deadline)
        if not match:
            raise FetchError(f"마감일 모양이 예상과 달라요: {shorten(deadline)}")
        deadline = "-".join(match.groups())

    url = text("srcUrl")
    if not re.match(r"https?://", url, re.IGNORECASE):
        url = ""  # 웹 주소가 아니면 링크로 쓰지 않는다

    return {
        "organization": text("instNm"),
        "title": text("recrutPbancTtl"),
        "deadline": deadline,
        "url": url,
    }


def save(jobs):
    temporary = OUTPUT + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(jobs, file, ensure_ascii=False, indent=2)
        file.write("\n")
    os.replace(temporary, OUTPUT)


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
        jobs = [make_job(item) for item in fetch_all(key)]
        no_link = sum(not job["url"] for job in jobs)
        if no_link == len(jobs):
            raise FetchError("srcUrl에 웹 주소가 하나도 없어요. 공고 링크 항목이 아닌 것 같아요.")
        save(jobs)
    except FetchError as error:
        reason = hide_key(str(error), key)
        print("::error::" + reason.replace("%", "%25") + " (기존 공고 파일은 그대로예요)")
        add_summary(f"## ❌ 실패\n\n{reason}\n\n기존 공고 파일은 그대로예요.")
        return 1

    result = f"공고 {len(jobs)}개를 받았어요. (링크가 없는 공고 {no_link}개)"
    print(result)
    add_summary(f"## ✅ 성공\n\n{result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
