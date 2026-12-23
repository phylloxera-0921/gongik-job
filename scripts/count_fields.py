"""접수 중인 공고가 직무 분야마다 몇 개인지 세어서 보여준다. 아무것도 저장하지 않는다.

- 조건은 자동 갱신(fetch_jobs.py)과 똑같다: 신입 가능, 정규직 또는 인턴
- 실제 응답에 있는 분야 이름을 모두 세고, 사무가 다른 분야와 얼마나 겹치는지도 센다.
"""

import sys

import fetch_jobs as base

# 넓히려는 분야: (화면 이름, 실제 이름에서 찾을 낱말)
CONFIRMED = {
    "기계": "기계",
    "전기·전자": "전기",
    "화학": "화학",
    "건설": "건설",
    "전산·IT": "정보통신",
    "사무": "사무",
    "환경·안전": "환경",
    "보건·의료": "보건",
}
CANDIDATES = {"운전·운송": "운전", "연구": "연구", "금융·보험": "금융"}
OFFICE = "사무"
FEWEST = 5  # 후보가 이보다 적으면 빼자고 제안한다


def names_of(item):
    return set(base.split_list(item, "ncsCdNmLst"))


def count_types(group):
    """정규직, 채용형, 체험형 공고 수. 한 공고가 둘 이상을 뽑으면 각각 센다."""
    return [sum(base.has_hire_type(item, [code]) for item in group) for code in base.HIRE_LABELS]


def make_report(items, total):
    entry = [item for item in items if base.is_entry(item)]
    kept = [item for item in entry if base.has_hire_type(item, base.HIRE_LABELS)]
    permanent = [
        item for item in entry
        if base.has_hire_type(item, ["R1030"]) and not base.has_hire_type(item, base.HIRE_LABELS)
    ]
    names = sorted({name for item in items for name in names_of(item)})
    words = {**CONFIRMED, **CANDIDATES}
    linked = {field: [name for name in names if word in name] for field, word in words.items()}

    def pick(group, wanted):
        return [item for item in group if names_of(item) & set(wanted)]

    header = "| 정규직·인턴 | 정규직 | 채용형 | 체험형 | 무기계약직만 |"
    lines = [
        f"## 접수 중 {len(items)}개 중 조건에 맞는 공고는 {len(kept)}개예요",
        "",
        f"API가 알려준 전체 개수 {total}개, 받은 개수 {len(items)}개. 저장한 것은 없어요.",
        "조건: 신입 가능, 정규직 또는 인턴. 여러 분야를 뽑는 공고는 분야마다 한 번씩 세요.",
        "",
        "### 넓히려는 분야",
        "",
        "| 분야 | 구분 | 실제 이름 " + header,
        "|---" * 8 + "|",
    ]
    for field in words:
        group = pick(kept, linked[field])
        kind = "확정" if field in CONFIRMED else "후보"
        if kind == "후보" and len(group) < FEWEST:
            kind = f"후보 ({FEWEST}개 미만이라 빼기 제안)"
        cells = [field, kind, ", ".join(linked[field]) or "응답에 없음", len(group), *count_types(group)]
        cells.append(len(pick(permanent, linked[field])))
        lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")

    known = {name for group in linked.values() for name in group}
    planned = pick(kept, known)
    # "새로 보이는 공고"는 위의 어느 분야에도 들어가지 않아서, 이 분야를 더해야만 보이는 공고다
    others = [(pick(kept, [name]), name) for name in names if name not in known]
    others.sort(key=lambda row: -len(row[0]))
    lines += [
        "",
        "### 나머지 분야",
        "",
        f"위의 분야를 모두 더하면 겹치는 것을 빼고 {len(planned)}개예요. 어디에도 안 들어가는 공고는 {len(kept) - len(planned)}개예요.",
        "",
        "| 실제 이름 | 이 분야를 더해야 새로 보이는 공고 " + header,
        "|---" * 7 + "|",
    ]
    for group, name in others:
        fresh = sum(not names_of(item) & known for item in group)
        cells = [name, fresh, len(group), *count_types(group), len(pick(permanent, [name]))]
        lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")

    office = pick(kept, linked[OFFICE])
    alone = sum(names_of(item) <= set(linked[OFFICE]) for item in office)
    lines += [
        "",
        f"### 사무와 겹치는 공고 (사무 {len(office)}개)",
        "",
        f"사무만 뽑는 공고 {alone}개, 다른 분야도 함께 뽑는 공고 {len(office) - alone}개",
        "",
        "| 분야 | 전체 | 그중 사무도 뽑는 공고 |",
        "|---|---|---|",
    ]
    for field in words:
        if field != OFFICE:
            group = pick(kept, linked[field])
            lines.append(f"| {field} | {len(group)} | {len(pick(group, linked[OFFICE]))} |")
    return "\n".join(lines)


def main():
    key = ""
    try:
        key = base.read_key()
        (items, total, _), _ = base.fetch_with_retry(key)
        base.check_codes(items)
        text = make_report(items, total)
        if len(items) != total:
            text = f"⚠️ **전체 {total}개 중 {len(items)}개만 받아서 실제보다 적을 수 있어요.**\n\n" + text
        text = base.hide_key(text, key)
    except base.FetchError as error:
        reason = base.hide_key(str(error), key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 세지 못했어요\n\n{reason}\n\n바뀐 파일은 없어요.")
        return 1
    print(text)
    base.add_summary(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
