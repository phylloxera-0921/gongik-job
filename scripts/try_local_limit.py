"""지방공기업 API가 한 번에 100개까지만 주는지, 나눠 받을 방법이 있는지 시험한다. 파일은 저장하지 않는다.

공식 문서에서 확인하지 못한 조건 이름은 맞다고 짐작하지 않는다.
응답에 있는 항목 이름을 조건으로 넣어 보고, 결과가 실제로 달라지는지만 본다.
"""

import sys

import fetch_jobs as base
from fetch_local_jobs import CODES, FULL_PAGE, ShortClient, value
from try_local_jobs import clean
from try_past_jobs import escape

REGION = "007008"  # 공고가 가장 많은 경기
MAX_REQUESTS = 60
FILTERS = ["JOB_TYPE", "EMPLOY_GB", "STATUS", "ENT_GB", "ENT_KIND", "EMPYEAR", "ENT_NAME"]


class ConditionClient(ShortClient):
    """요청 수 세기와 재시도는 그대로 쓰고, start 자리에 조건 묶음을 넣는다."""

    def send(self, page, start, end):
        return self.ask(start)


def numbers(rows):
    return {value(row, "NO") for row in rows}


def camel(name):
    first, *rest = name.lower().split("_")
    return first + "".join(word.capitalize() for word in rest)


def main():
    key = ""
    lines = ["## 지방공기업 한 번에 받는 개수 시험", "", "파일은 저장하지 않았어요.", ""]
    failed = False
    try:
        key = base.read_key()
        client = ConditionClient(key, MAX_REQUESTS)

        def ask(conditions):
            """(공고 줄, 오류). 조건 하나가 거절돼도 다음 시험을 계속한다."""
            try:
                return client.get_page(1, conditions, "")["rows"], ""
            except base.FetchError as error:
                return None, clean(base.hide_key(str(error), key), 100)

        # 1. numOfRows를 바꿔 보기. 5도 넣어서 이 조건이 통하는지부터 본다
        lines += [f"### 1. {CODES[REGION]}에서 numOfRows 바꿔 보기", "", "| numOfRows | 받은 개수 | 100개일 때와 비교 |", "|---|---|---|"]
        results = {}
        for size in (100, 200, 500, 5, None):
            results[size], error = ask({"sidoCd": REGION, **({"pageNo": 1, "numOfRows": size} if size else {})})
            if results[size] is None:
                lines.append(f"| {size or '안 보냄'} | 실패 | {escape(error)} |")
                continue
            first = numbers(results[100] or [])
            now = numbers(results[size])
            lines.append(f"| {size or '안 보냄'} | {len(results[size])} | 새로 온 공고 {len(now - first)}개, 안 온 공고 {len(first - now)}개 |")
        lines.append("")
        full = results[100]
        if not full:
            raise base.FetchError("기준이 되는 첫 조회를 하지 못해서 멈췄어요.")
        most = max(len(rows) for rows in results.values() if rows is not None)
        small = results[5]
        if small is None:
            lines.append("numOfRows=5 조회가 실패해서 이 조건이 통하는지 알 수 없어요.")
        elif len(small) == 5:
            lines.append("numOfRows가 통해요. 5를 보내면 5개만 와요.")
        else:
            lines.append(f"numOfRows=5를 보내도 {len(small)}개가 왔어요. 이 조건은 통하지 않는 것 같아요.")
        if most > FULL_PAGE:
            lines.append(f"한 번에 {most}개까지 왔어요. 100개에서 잘리지 않아요.")
        else:
            lines.append(f"가장 많이 온 것도 {most}개라서, 이 표만으로는 100개에서 잘리는지 알 수 없어요.")
        lines.append("")

        # 2. 여러 지역을 한꺼번에 받아서 100개를 넘는지 보기
        lines += ["### 2. 지역을 넓혀서 100개를 넘는지 보기", "", "| sidoCd | 받은 개수 | 지역 수 |", "|---|---|---|"]
        wide_most = 0
        for label, conditions in (("안 보냄", {}), ("빈 값", {"sidoCd": ""}), ("007", {"sidoCd": "007"}),
                                  ("007008,007014", {"sidoCd": "007008,007014"})):
            rows, error = ask({**conditions, "pageNo": 1, "numOfRows": 500})
            if rows is None:
                lines.append(f"| {label} | 실패: {escape(error)} | - |")
                continue
            wide_most = max(wide_most, len(rows))
            lines.append(f"| {label} | {len(rows)} | {len({value(row, 'SIDO_CD') for row in rows})} |")
        lines += ["", f"한 번에 {wide_most}개까지 왔어요. API가 100개에서 자르지 않아요." if wide_most > FULL_PAGE
                  else "여기서도 100개를 넘게 받지 못했어요.", ""]

        # 3. 다른 조건으로 나눠 받을 수 있는지 보기
        lines += [
            "### 3. 다른 조건으로 나눠 받을 수 있는지 보기", "",
            "조건 이름은 공식 문서에서 확인한 것이 아니라 응답의 항목 이름으로 시험한 거예요.", "",
            "| 조건 | 넣은 값 | 받은 개수 | 맞는 공고 (원래 받은 것 중) | 결과 |", "|---|---|---|---|---|",
        ]
        working = []
        for name in FILTERS:
            values = [value(row, name) for row in full]
            found = sorted({text for text in values if text}, key=lambda text: (values.count(text), text))
            if len(found) < 2:
                lines.append(f"| {name} | - | - | - | 값이 한 가지라 시험할 수 없음 |")
                continue
            wanted = found[0]  # 가장 드문 값이라야 걸러졌는지 잘 보인다
            expected = {value(row, "NO") for row in full if value(row, name) == wanted}
            for parameter in (name, camel(name)):
                rows, error = ask({"sidoCd": REGION, "pageNo": 1, "numOfRows": FULL_PAGE, parameter: wanted})
                if rows is None:
                    result, count = f"실패: {error}", "-"
                else:
                    count = len(rows)
                    if numbers(rows) == expected:
                        result = "✅ 나눠 받을 수 있음"
                        working.append(parameter)
                    elif numbers(rows) == numbers(full):
                        result = "통하지 않음 (결과가 그대로)"
                    else:
                        result = "결과가 달라졌지만 맞는 공고와 다름"
                lines.append(f"| {parameter} | {escape(clean(wanted, 30))} | {count} | {len(expected)} | {escape(result)} |")
        lines += ["", "통한 조건: " + (", ".join(working) or "없음"), ""]
    except (base.FetchError, OSError) as error:
        failed = True
        lines += ["", "❌ " + escape(str(error)), ""]
        print("::error::" + base.hide_key(str(error), key).replace("%", "%25"))
    if key:
        lines.append(f"요청 수: {client.requests}번 (최대 {MAX_REQUESTS}번)")
    report = base.hide_key("\n".join(lines) + "\n", key)
    print(report)
    base.add_summary(report)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
