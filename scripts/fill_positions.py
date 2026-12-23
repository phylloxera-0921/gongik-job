"""지난 공고의 채용분야 이름과 경쟁률을 하루 300번 이하로 나눠서 채운다.

- 채용분야 이름은 data/history.json의 positions에, 단계별 인원과 경쟁률은 data/competition.json에 저장한다.
- 끝낸 공고와 날짜별 요청 수를 data/positions-progress.json에 적어서, 다음 날 이어서 한다.
- START_DAY 전에 마감한 공고만 한 번씩 조회한다. 다 끝나면 아무것도 하지 않는다.
"""

import json
import sys
import time
from datetime import datetime, timedelta, timezone

import fetch_jobs as base
from fetch_positions import DetailClient, MissingError, position_name, position_names
from try_past_jobs import LimitError, escape

START_DAY = "2026-12-24"  # 이날(한국 시간)부터 시작한다
DAILY_LIMIT = 300  # 다시 시도한 것까지 센 하루 최대 요청 수
WAITS = [5, 20, 60]
MAX_SECONDS = 40 * 60  # 자동 갱신이 너무 오래 기다리지 않게 이 시간이 지나면 멈춘다
SAVE_EVERY = 25
MAX_FAILURES = 5  # 연달아 이만큼 실패하거나 "공고 없음"이면 API 문제로 보고 멈춘다
COMPETITION = "data/competition.json"
PROGRESS = "data/positions-progress.json"


def load(path, empty):
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return empty
    except ValueError:
        raise base.FetchError(f"{path}을 읽지 못해서 멈췄어요.") from None
    if not isinstance(data, dict) or any(not isinstance(data.get(name), type(value)) for name, value in empty.items()):
        raise base.FetchError(f"{path}의 모양이 예상과 달라서 멈췄어요.")
    return data


def make_competition(steps):
    """채용분야마다 단계별 숫자를 API가 준 그대로 모은다. 숫자가 하나도 없으면 빈 목록

    selected: 그 단계의 선발 인원(recrutNope), applicants: 그 단계의 지원 인원(aplyNope),
    decidedOn: 결과 확정일(rsnOcrnYmd), rate: 경쟁률(cmpttRt). 단계 이름은 API에 없다.
    """
    groups = {}
    for step in sorted(steps, key=lambda step: step.get("recrutStepSn") or 0):
        groups.setdefault((step.get("sortNo"), position_name(step)), []).append(step)

    positions = []
    for (_, name), group in groups.items():
        stages = [
            {
                "selected": step.get("recrutNope"),
                "applicants": step.get("aplyNope"),
                "decidedOn": step.get("rsnOcrnYmd"),
            }
            for step in group
            if step.get("recrutNope") is not None or step.get("aplyNope") is not None
        ]
        # 결과가 없는 공고에도 경쟁률이 0.0으로 온다
        rate = next((step["cmpttRt"] for step in reversed(group) if step.get("cmpttRt")), None)
        if stages:
            positions.append({"name": name, "stages": stages, "rate": rate})
    return positions


def main():
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
    if today < START_DAY:
        message = f"{START_DAY}부터 시작해요. 오늘은 요청하지 않았어요."
        print("::notice::" + message)
        base.add_summary(message)
        return 0

    key = ""
    try:
        key = base.read_key()
        history = list(base.load_history().values())
        competition = load(COMPETITION, {})
        progress = load(PROGRESS, {"doneIds": [], "missingIds": [], "requests": {}})
    except base.FetchError as error:
        reason = base.hide_key(f"{error} (저장한 것 없음)", key)
        print("::error::" + reason.replace("%", "%25"))
        base.add_summary(f"## ❌ 실패\n\n{reason}")
        return 1

    done = set(progress["doneIds"])
    targets = [record for record in history if record["deadline"] and record["deadline"] < START_DAY]
    waiting = [record for record in targets if record["id"] not in done]
    used = progress["requests"].get(today, 0)
    client = DetailClient(key, max(0, DAILY_LIMIT - used), WAITS)
    started = time.monotonic()
    finished = []
    missing = []  # 아직 믿어도 되는지 모르는 "공고 없음"
    failures = 0
    errors = []
    stopped = ""
    failed = False

    def save_all():
        progress["doneIds"] = sorted(done, reverse=True)
        if client.requests:
            progress["requests"][today] = used + client.requests
        base.save(base.HISTORY, history)
        base.save(COMPETITION, competition)
        base.save(PROGRESS, progress)

    def accept_missing():
        done.update(missing)
        progress["missingIds"] += missing
        missing.clear()

    for record in waiting:
        if time.monotonic() - started > MAX_SECONDS:
            stopped = "시간이 오래 걸려서 멈췄어요."
            break
        number = record["id"]
        try:
            steps = client.get_steps(number)
        except LimitError:
            stopped = f"오늘 {DAILY_LIMIT}번을 다 써서 멈췄어요."
            break
        except base.FetchError as error:
            # 이 공고만 건너뛴다. "공고 없음"이 아닌 실패는 끝낸 것으로 적지 않아서 다음 날 다시 한다
            if isinstance(error, MissingError):
                missing.append(number)
            errors.append(base.hide_key(f"{number}: {error}", key))
            print(errors[-1], flush=True)
            failures += 1
            if failures >= MAX_FAILURES:
                failed = True
                stopped = f"공고 {MAX_FAILURES}개를 연달아 받지 못해서, API 문제일 수 있어 멈췄어요. 마지막 이유: {error}"
                stopped = base.hide_key(stopped, key)
                break
            continue
        failures = 0
        # 다음 공고가 정상으로 왔으니 앞의 "공고 없음"은 믿을 수 있다
        accept_missing()
        names = position_names(steps)
        if names:
            record["positions"] = names
        numbers = make_competition(steps)
        if numbers:
            competition[str(number)] = numbers
        done.add(number)
        finished.append((record, names, numbers))
        if len(finished) % SAVE_EVERY == 0:
            save_all()
            print(f"{len(finished)}개 끝냄 (요청 {client.requests}번)", flush=True)
    if not stopped:
        accept_missing()
    if waiting:
        save_all()

    if failed:
        print("::error::" + stopped.replace("%", "%25"))
    left = sum(record["id"] not in done for record in targets)
    title = f"지난 공고 {len(finished)}개를 채웠어요" if waiting else "이미 모두 끝났어요"
    note = f"남은 공고가 {left}개 있어요. 다음 날 자동으로 이어서 해요." if left else "모든 지난 공고를 끝냈어요."
    lines = [f"## {title}", "", f"**{note}**", ""]
    if stopped:
        lines += [f"⚠️ {escape(stopped)}", ""]
    lines += [
        "| 항목 | 개수 |",
        "|---|---|",
        f"| 대상 ({START_DAY} 전에 마감) | {len(targets)}개 |",
        f"| 지금까지 끝낸 공고 | {len(targets) - left}개 |",
        f"| 이번에 채용분야 이름을 받은 공고 | {sum(bool(names) for _, names, _ in finished)}개 |",
        f"| 이번에 지원자 수가 있던 공고 | {sum(bool(numbers) for _, _, numbers in finished)}개 |",
        f"| 이번에 최종 경쟁률까지 있던 공고 | {sum(any(row['rate'] for row in numbers) for _, _, numbers in finished)}개 |",
        f"| 상세 조회에 없던 공고 (지금까지) | {len(progress['missingIds'])}개 |",
        "",
        *[f"⚠️ {escape(base.shorten(text))}\n" for text in errors[:20]],
        f"API 요청 수: 이번에 {client.requests}번, 오늘 모두 {used + client.requests}번 (하루 최대 {DAILY_LIMIT}번)",
    ]
    report = base.hide_key("\n".join(lines) + "\n", key)
    print(report)
    base.add_summary(report)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
