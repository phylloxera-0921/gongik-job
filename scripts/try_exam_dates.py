"""필기시험 날짜를 API에서 얻을 수 있는지 시험한다. 파일은 저장하지 않는다.

정해 둔 공고를 상세 조회와 목록 조회로 받아서, "필기"가 나오는 문장을 원문 그대로 보여준다.
날짜를 짐작하지 않는다. 표에는 "필기"와 날짜 모양의 숫자가 같은 줄에 있는지만 적고, 판단은 사람이 읽고 한다.
"""

import http.client
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from try_past_jobs import Client, LimitError, escape

MAX_REQUESTS = 30
DETAIL_URL = base.API_URL.rsplit("/", 1)[0] + "/detail"
WORD = "필기"
# 9.13 / 9월 13일 / 2026-09-13 같은 모양. "1.5배수"나 "2.5점"은 뺀다
DATE = re.compile(r"(?<![\d.])(?:20\d\d\s*[.년/-]\s*)?(?:1[0-2]|0?[1-9])\s*[.월/-]\s*(?:3[01]|[12]\d|0?[1-9])(?!\d|\s*(?:배|점|%|명|:))")

# (제목에 들어 있는 기관 이름, 공고 번호, 시작일, 마감일) - data/history.json에 있는 최근 신입 공고
TARGETS = [
    ("남동발전", "308291", "2026-12-22", "2027-01-06"),
    ("남동발전", "303429", "2026-08-03", "2026-08-18"),
    ("동서발전", "307149", "2026-11-17", "2026-12-01"),
    ("동서발전", "298470", "2026-03-25", "2026-04-08"),
    ("남부발전", "304839", "2026-09-11", "2026-09-28"),
    ("남부발전", "297049", "2026-02-23", "2026-03-12"),
    ("석유공사", "303890", "2026-08-13", "2026-08-28"),
    ("석유공사", "285027", "2025-04-24", "2025-05-09"),
    ("에너지공단", "305072", "2026-09-16", "2026-10-01"),
    ("에너지공단", "297748", "2026-03-10", "2026-03-25"),
    ("철도공사", "303642", "2026-08-07", "2026-08-21"),
    ("철도공사", "297210", "2026-02-25", "2026-03-11"),
]


class ExamClient(Client):
    """요청 수 세기와 재시도는 Client를 그대로 쓰고, 주소와 조건만 바꿔서 보낸다."""

    def ask(self, url, conditions):
        self.url = url
        self.conditions = conditions
        return self.get_page(1, "", "")

    def send(self, page, start, end):
        query = urllib.parse.urlencode({"serviceKey": self.key, "resultType": "json", **self.conditions})
        try:
            with urllib.request.urlopen(f"{self.url}?{query}", timeout=30) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            detail = base.read_error(error)
            reason = f"API가 오류를 보냈어요 (HTTP {error.code}): {detail}"
            if error.code >= 500 and not re.search(r"SERVICE[_ ]?KEY", detail, re.IGNORECASE):
                raise base.TemporaryError(reason) from None
            raise base.FetchError(reason) from None
        except (OSError, http.client.HTTPException) as error:
            raise base.TemporaryError(f"API 서버에 연결하지 못했어요: {base.shorten(error)}") from None
        try:
            data = json.loads(body)
        except ValueError:
            raise base.FetchError(f"API가 JSON이 아닌 답을 보냈어요: {base.shorten(body)}") from None
        if not isinstance(data, dict):
            raise base.FetchError("API 응답 모양이 예상과 달라요.")
        return data


def get_detail(client, number):
    """상세 조회로 공고 하나를 받는다."""
    data = client.ask(DETAIL_URL, {"sn": number})
    result = data.get("result")
    if isinstance(result, list):
        result = result[0] if result else None
    if not isinstance(result, dict):
        raise base.FetchError(
            f"상세 조회 답에 공고가 없어요: {base.shorten(data.get('resultCode'))} {base.shorten(data.get('resultMsg'))}"
        )
    if str(result.get("recrutPblntSn")) != number:
        raise base.FetchError(f"다른 공고가 왔어요: {base.shorten(result.get('recrutPblntSn'))}")
    return result


def get_from_list(client, name, targets, ongoing):
    """목록 조회로 같은 기관의 공고를 한 번에 받아 {공고 번호: 공고}로 돌려준다."""
    data = client.ask(base.API_URL, {
        "numOfRows": base.ROWS,
        "pageNo": 1,
        "ongoingYn": ongoing,
        "recrutPbancTtl": name,
        "pbancBgngYmd": min(start for _, _, start, _ in targets),
        "pbancEndYmd": max(end for _, _, _, end in targets),
    })
    items = data.get("result")
    return {str(item.get("recrutPblntSn")): item for item in items} if isinstance(items, list) else {}


def find_texts(item):
    """글로 된 항목만 {항목 이름: 글}로 모은다."""
    return {name: value for name, value in item.items() if isinstance(value, str) and value.strip()}


def find_lines(texts):
    """"필기"가 있는 줄과 바로 다음 두 줄을 원문 그대로 모은다. [(항목 이름, 같은 줄에 날짜가 있는지, 줄들)]"""
    found = []
    for name, value in texts.items():
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            if WORD in line:
                found.append((name, bool(DATE.search(line)), lines[index:index + 3]))
    return found


def check(client, warnings):
    """공고마다 받은 결과를 [(대상, 상세, 목록)]으로 돌려준다. 못 받은 것은 None"""
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
    details = {}
    listed = {}
    try:
        for name, number, _, _ in TARGETS:
            try:
                details[number] = get_detail(client, number)
            except (LimitError, base.TemporaryError):
                raise
            except base.FetchError as error:
                warnings.append(f"{name} {number} 상세 조회 실패: {error}")
        for name in dict.fromkeys(name for name, _, _, _ in TARGETS):
            for ongoing in ("N", "Y"):
                group = [
                    target for target in TARGETS if target[0] == name and (target[3] >= today) == (ongoing == "Y")
                ]
                if not group:
                    continue
                try:
                    listed.update(get_from_list(client, name, group, ongoing))
                except (LimitError, base.TemporaryError):
                    raise
                except base.FetchError as error:
                    warnings.append(f"{name} 목록 조회 실패: {error}")
    except base.FetchError as error:
        warnings.append(f"도중에 멈췄어요. {error}")
    return [(target, details.get(target[1]), listed.get(target[1])) for target in TARGETS]


def print_all(results):
    """사람이 읽고 판단할 수 있게 글 항목 전체를 로그에 남긴다."""
    for (name, number, _, _), detail, item in results:
        for label, source in (("상세", detail), ("목록", item)):
            if source is None:
                print(f"\n===== {name} {number} {label}: 받지 못함")
                continue
            print(f"\n===== {name} {number} {label}: {source.get('recrutPbancTtl')}")
            print("항목 이름: " + ", ".join(sorted(source)))
            if label == "목록" and detail is not None:
                same = find_texts(source).get("scrnprcdrMthdExpln") == find_texts(detail).get("scrnprcdrMthdExpln")
                print("전형 절차 글(scrnprcdrMthdExpln)이 상세 조회와 " + ("같음" if same else "다름"))
                continue
            for field in ("steps", "files"):
                print(f"[{field}] " + json.dumps(source.get(field), ensure_ascii=False))
            for field, value in find_texts(source).items():
                if field == "scrnprcdrMthdExpln" or WORD in value or DATE.search(value):
                    print(f"[{field}]")
                    # 글이 GitHub 명령(::error:: 등)으로 읽히지 않게 앞에 표시를 붙인다
                    print("\n".join("  | " + line for line in value.splitlines()))


def make_report(results, warnings, requests):
    lines = ["## 필기시험 날짜 시험 조회 (저장 안 함)", ""]
    lines += [f"⚠️ {escape(warning)}\n" for warning in warnings]
    lines += [
        "| 기관 | 제목 | 상세 조회 | 목록 조회 | '필기'가 나오는 줄 | 그중 같은 줄에 날짜 모양 숫자 | 첨부파일 |",
        "|---|---|---|---|---|---|---|",
    ]
    quotes = []
    for (name, number, start, _), detail, item in results:
        source = detail or item
        if source is None:
            lines.append(f"| {name} | {number} | 못 받음 | 못 받음 | - | - | - |")
            continue
        title = f"{escape(base.shorten(source.get('recrutPbancTtl')))} ({start} 시작)"
        found = find_lines(find_texts(source))
        files = source.get("files")
        lines.append(
            f"| {name} | {title} | {'됨' if detail else '못 받음'} | {'됨' if item else '못 받음'} "
            f"| {len(found)}줄 | {sum(dated for _, dated, _ in found)}줄 "
            f"| {len(files) if isinstance(files, list) else 0}개 |"
        )
        quotes += [f"### {title}", ""]
        quotes += [
            f"- `{field}`{' 📅' if dated else ''}: " + " ⏎ ".join(escape(line) for line in group)
            for field, dated, group in found
        ] or ["'필기'라는 말이 없어요."]
        quotes.append("")
    lines += [
        "",
        "📅는 같은 줄에 날짜 모양의 숫자가 있다는 뜻이에요. 필기시험 날짜가 맞는지는 문장을 읽어야 알 수 있어요.",
        "",
        "'필기'가 나오는 줄과 바로 다음 두 줄을 원문 그대로 옮겼어요. (⏎는 줄바꿈)",
        "",
        *quotes,
        f"API 요청 수: {requests}번 (최대 {MAX_REQUESTS}번)",
    ]
    return "\n".join(lines) + "\n"


def main():
    key = ""
    try:
        key = base.read_key()
    except base.FetchError as error:
        print("::error::" + str(error))
        base.add_summary(f"## ❌ 실패\n\n{error}")
        return 1

    client = ExamClient(key, MAX_REQUESTS)
    warnings = []
    results = check(client, warnings)
    warnings = [base.hide_key(warning, key) for warning in warnings]
    for warning in warnings:
        print("::warning::" + warning.replace("%", "%25"))
    print_all(results)
    report = base.hide_key(make_report(results, warnings, client.requests), key)
    print("\n" + report)
    base.add_summary(report)
    return 0 if any(detail or item for _, detail, item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
