"""Real requests and responses, without a network."""

import json
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import requests
from requests.adapters import BaseAdapter


class FakeHttp(BaseAdapter):
    """Answers every request of its session with the same reply, or fails it."""

    def __init__(
        self,
        reply: Any = None,
        *,
        status_code: int = 200,
        error: requests.RequestException | None = None,
    ) -> None:
        super().__init__()
        self.params: dict[str, str] = {}
        self.session = requests.Session()
        self.session.mount("https://", self)
        self._body = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        self._status_code = status_code
        self._error = error

    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        self.params = dict(parse_qsl(urlsplit(request.url or "").query))
        if self._error:
            raise self._error

        response = requests.Response()
        response.status_code = self._status_code
        response.url = request.url or ""
        response._content = self._body
        return response

    def close(self) -> None:
        """Nothing to close."""
