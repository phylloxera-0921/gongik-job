"""이 컴퓨터에서 API 서버에 접속되는지만 확인한다. 공고를 요청하지 않아서 하루 한도를 쓰지 않는다.

접속이 막힌 컴퓨터에서는 다시 해도 계속 안 됐다. 시간 초과면 종료 코드 75로 알려서 새 컴퓨터로 옮기게 한다.
"""

import http.client
import sys
import urllib.parse

import fetch_jobs as base


def main():
    connection = http.client.HTTPSConnection(urllib.parse.urlsplit(base.API_URL).hostname, timeout=30)
    try:
        connection.connect()
    except TimeoutError:
        message = "이 컴퓨터에서는 API 서버에 접속되지 않아서 다른 컴퓨터로 옮길게요."
        print("::warning::" + message)
        base.add_summary(f"## 🔁 {message}")
        return base.MOVE_CODE
    except OSError as error:
        # 잠깐 끊긴 것은 뒤의 작업이 다시 시도하면 된다
        print(f"접속이 끊겼지만 막힌 것은 아니라서 계속해요. ({base.shorten(error)})")
        return 0
    finally:
        connection.close()
    print("API 서버에 접속돼요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
