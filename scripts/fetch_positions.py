"""접수 중인 공고 중 채용분야 이름(positions)이 없는 것만 상세 조회해서 채운다.

- fetch_jobs.py가 공고를 저장한 다음에 실행한다. 실패해도 저장된 공고는 그대로이고, 다음 갱신 때 다시 시도한다.
- jobs*.json(계약직 파일 포함)과 history.json에 positions 항목만 더한다. 다른 항목은 바꾸지 않는다.
"""

import json
import sys
import time

import fetch_jobs as base
from try_exam_dates import DETAIL_URL, ExamClient
from try_past_jobs import LimitError, escape

MAX_REQUESTS = 30  # 한 번 갱신할 때 상세 조회에 쓸 최대 요청 수
SHORT_WAITS = [5, 15]  # 연결이 끊기면 기다릴 시간(초). 자동 갱신이 늦어지지 않게 짧게
MAX_FAILURES = 2  # 연달아 이만큼 실패하면 멈춘다
MAX_SECONDS = 150  # 이 시간이 지나면 새로 조회하지 않는다. 단계의 제한 시간(5분) 전에 저장까지 끝내려고


class MissingError(base.FetchError):
    """상세 조회는 됐지만 그 공고가 없음"""


class DetailClient(ExamClient):
    """요청 수를 세면서 상세 조회한다. 연결이 끊기면 잠깐씩만 기다렸다가 다시 시도한다."""

    def __init__(self, key, max_requests, waits):
        super().__init__(key, max_requests)
        self.waits = waits

    def get_steps(self, number):
        """공고의 전형 단계(steps)를 목록으로 돌려준다."""
        self.url = DETAIL_URL
        self.conditions = {"sn": number}
        waits = list(self.waits)
        while True:
            if self.requests >= self.max_requests:
                raise LimitError(f"요청이 {self.max_requests}번이 돼서 멈췄어요.")
            self.requests += 1
            try:
                data = self.send(1, "", "")
                break
            except base.TemporaryError:
                if not waits:
                    raise
                time.sleep(waits.pop(0))

        # 인증키나 요청 한도 문제를 "공고 없음"으로 잘못 알지 않게 먼저 본다
        if "OpenAPI_ServiceResponse" in data:
            raise base.FetchError(f"API가 오류를 보냈어요: {base.shorten(data)}")
        result = data.get("result")
        if isinstance(result, list):
            result = result[0] if result else None
        if not result:
            raise MissingError(
                f"상세 조회에 공고가 없어요. ({base.shorten(data.get('resultCode'))} {base.shorten(data.get('resultMsg'))})"
            )
        if not isinstance(result, dict) or str(result.get("recrutPblntSn")) != str(number):
            raise base.FetchError("상세 조회 답의 공고 번호가 달라요.")
        steps = result.get("steps") or []
        if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
            raise base.FetchError("상세 조회의 전형 단계(steps) 모양이 예상과 달라요.")
        # {"step": {...}}로 한 번 더 감싸서 오는 경우도 읽는다
        return [step["step"] if isinstance(step.get("step"), dict) else step for step in steps]


def position_name(step):
    return " ".join(str(step.get("recrutPbancTtl") or "").split())


def position_names(steps):
    """채용분야 이름을 원문 그대로, 겹치지 않게 순서대로 모은다."""
    return list(dict.fromkeys(name for name in map(position_name, steps) if name))


def load_files():
    """{파일: 공고 목록}. 접수 중인 공고 파일을 읽는다. 아직 만들어지지 않은 파일은 건너뛴다."""
    files = {}
    for path in [*(path for _, path in base.FIELD_FILES.values()), base.CONTRACT]:
        try:
            with open(path, encoding="utf-8") as file:
                files[path] = json.load(file)
        except FileNotFoundError:
            continue
    return files


def main():
    key = ""
    client = None
    found = {}
    warnings = []
    try:
        key = base.read_key()
        files = load_files()
        history = list(base.load_history().values())
        titles = {
            job["id"]: job["title"] for jobs in files.values() for job in jobs if not job.get("positions")
        }
        # 요청 수가 모자라면 계약직 공고는 다음 갱신 때 받게 뒤로 미룬다
        contract = {job["id"] for job in files.get(base.CONTRACT, [])}
        client = DetailClient(key, MAX_REQUESTS, SHORT_WAITS)
        started = time.monotonic()
        failures = 0
        for number in sorted(titles, key=lambda number: (number in contract, -number)):
            if failures >= MAX_FAILURES or time.monotonic() - started > MAX_SECONDS:
                warnings.append("채용분야 이름을 다 받지 못했어요. 다음 갱신 때 다시 시도해요.")
                break
            try:
                names = position_names(client.get_steps(number))
            except LimitError:
                raise
            except base.FetchError as error:
                warnings.append(f"{number}: {error}")
                # 공고 하나가 없는 것은 연결 문제가 아니니 다음 공고로 넘어간다
                failures += not isinstance(error, MissingError)
                continue
            failures = 0
            if names:
                found[number] = names
            else:
                warnings.append(f"{number}: 채용분야 이름이 아직 없어요.")
    except (base.FetchError, OSError, ValueError, KeyError, TypeError) as error:
        warnings.append(f"채용분야 이름을 다 받지 못했어요. 다음 갱신 때 다시 시도해요. ({error})")

    if found:
        # 이름을 받은 공고에 positions만 더한다
        for path, records in [*files.items(), (base.HISTORY, history)]:
            if any(record["id"] in found for record in records):
                for record in records:
                    if record["id"] in found:
                        record["positions"] = found[record["id"]]
                base.save(path, records)

    lines = [f"## 채용분야 이름을 새로 받은 공고: {len(found)}개", ""]
    lines += [f"⚠️ {escape(base.shorten(warning))}\n" for warning in warnings]
    lines += [f"- {escape(base.shorten(titles[number]))}: {escape(', '.join(names))}" for number, names in found.items()]
    lines += ["", f"상세 조회 요청 수: {client.requests if client else 0}번 (최대 {MAX_REQUESTS}번)"]
    report = base.hide_key("\n".join(lines) + "\n", key)
    for warning in warnings:
        print("::warning::" + base.shorten(warning).replace("%", "%25"))
    print(report)
    base.add_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
