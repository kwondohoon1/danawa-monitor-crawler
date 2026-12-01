"""다나와 요청용 세션 (모듈 이름을 http 로 하면 표준 라이브러리 http 와 헷갈려서 session).

2026-11-24 무렵부터 다나와(Akamai)가 브라우저가 아닌 TLS 지문을 막는다. python requests·curl 은
www.danawa.com 까지 전부 403 'Access Denied'(server AkamaiGHost)를 받고, 이 PC와 GitHub 러너가 똑같았다
(IP 차단이 아님). curl_cffi 로 크롬의 TLS·HTTP2 지문을 흉내 내면 200 이 온다.

User-Agent·Accept 는 curl_cffi 가 흉내 내는 브라우저 값을 그대로 쓴다. 지문과 다른 User-Agent 를 덮어쓰면
봇으로 보일 수 있다.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

import requests
from curl_cffi import requests as cffi
from curl_cffi.requests.exceptions import RequestException as CffiRequestException

IMPERSONATE = "chrome"
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
MAX_BACKOFF = 60.0
DEFAULT_HEADERS = {
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://prod.danawa.com/",
}

# 요청 오류를 잡는 곳에서 쓰는 예외 묶음 (curl_cffi 예외는 requests 예외의 하위 클래스가 아니다)
RequestException = (requests.RequestException, CffiRequestException)


class Session:
    """curl_cffi 세션 + requests 의 재시도 어댑터(Retry)를 대신하는 재시도.

    retries 번까지 다시 시도한다: 연결 오류·시간 초과, 그리고 RETRY_STATUS_CODES 응답
    (마지막 시도의 응답은 그대로 돌려준다 — raise_for_status 는 부르는 쪽에서).
    대기 시간은 backoff * 2^(시도-1) 초(최대 MAX_BACKOFF), Retry-After 가 있으면 그 값을 따른다.
    """

    def __init__(self, retries: int = 0, backoff: float = 1.0, headers: dict[str, str] | None = None) -> None:
        self.retries = retries
        self.backoff = backoff
        self._session = cffi.Session(impersonate=IMPERSONATE)
        self._session.headers.update(DEFAULT_HEADERS if headers is None else headers)

    @property
    def headers(self):
        return self._session.headers

    def _wait(self, attempt: int, response=None) -> None:
        delay = min(MAX_BACKOFF, self.backoff * (2 ** (attempt - 1)))
        retry_after = response.headers.get("Retry-After") if response is not None else None
        if retry_after and str(retry_after).isdigit():
            delay = min(MAX_BACKOFF, float(retry_after))
        if delay > 0:
            time.sleep(delay)

    def request(self, method: str, url: str, **kwargs):
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._session.request(method, url, **kwargs)
            except CffiRequestException:
                if attempt > self.retries:
                    raise
                self._wait(attempt)
                continue
            if response.status_code in RETRY_STATUS_CODES and attempt <= self.retries:
                self._wait(attempt, response)
                continue
            if not response.encoding:
                response.encoding = "utf-8"
            return response

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def make_session(retries: int = 0, backoff: float = 1.0, headers: dict[str, str] | None = None) -> Session:
    return Session(retries=retries, backoff=backoff, headers=headers)


def per_thread(factory: Callable[[], Session]) -> Callable[[], Session]:
    """스레드마다 따로 쓰는 세션. curl_cffi 세션은 여러 스레드가 함께 쓰면 안 된다
    (requests 세션은 스레드 풀에서 하나를 같이 써도 됐다)."""
    local = threading.local()

    def get() -> Session:
        session = getattr(local, "session", None)
        if session is None:
            session = local.session = factory()
        return session

    return get
