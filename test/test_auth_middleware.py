import asyncio
import logging
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.requests import Request
from starlette.responses import Response

from app import auth_middleware
from app.tenant_context import TenantContext


def _make_request(
    path="/api/v1/test",
    *,
    headers=(),
    session_factory=None,
):
    app = SimpleNamespace(
        state=SimpleNamespace(
            session_factory=session_factory,
            frontend_origins=[],
        )
    )
    raw_path = path.encode()
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": raw_path,
            "query_string": b"",
            "headers": list(headers),
            "server": ("test", 80),
            "client": ("test", 1234),
            "root_path": "",
            "app": app,
        }
    )


def test_token_database_lookup_runs_off_the_event_loop(monkeypatch):
    event_loop_thread_id = threading.get_ident()
    validation_thread_ids = []
    context = TenantContext(
        organization_id=uuid4(),
        user_id=uuid4(),
        email="user@example.test",
        role="user",
    )

    class SessionContext:
        info = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def connection(self):
            return self

    def fake_validate_access_token(_token, _db):
        validation_thread_ids.append(threading.get_ident())
        return context

    monkeypatch.setattr(
        auth_middleware,
        "validate_access_token",
        fake_validate_access_token,
    )
    request = _make_request(
        headers=[
            (b"cookie", b"lead_intelligence_access=test-token"),
        ],
        session_factory=lambda: SessionContext(),
    )

    async def call_next(_request):
        return Response(status_code=200)

    response = asyncio.run(
        auth_middleware.authenticate_request(request, call_next)
    )

    assert response.status_code == 200
    assert validation_thread_ids
    assert validation_thread_ids[0] != event_loop_thread_id
    assert "auth;dur=" in response.headers["server-timing"]
    assert "db-checkout;dur=" in response.headers["server-timing"]
    assert "db;dur=" in response.headers["server-timing"]
    assert response.headers["x-request-id"] == request.state.request_id


def test_unauthenticated_api_request_is_logged(caplog):
    caplog.set_level(logging.INFO, logger="app.auth_middleware")
    request = _make_request()

    async def call_next(_request):
        raise AssertionError("Unauthenticated request should not reach the route.")

    response = asyncio.run(
        auth_middleware.authenticate_request(request, call_next)
    )

    assert response.status_code == 401
    assert response.headers["x-request-id"] == request.state.request_id
    assert "status=401" in caplog.text
    assert request.state.request_id in caplog.text


def test_unhandled_api_exception_is_logged_and_reraised(caplog):
    caplog.set_level(logging.INFO, logger="app.auth_middleware")
    request = _make_request(path="/api/v1/auth/test")

    async def call_next(_request):
        raise RuntimeError("internal detail")

    with pytest.raises(RuntimeError, match="internal detail"):
        asyncio.run(auth_middleware.authenticate_request(request, call_next))

    assert "status=500" in caplog.text
    assert "exception_type=RuntimeError" in caplog.text
    assert "internal detail" not in caplog.text


def test_non_api_request_still_reaches_the_route():
    request = _make_request(path="/health")

    async def call_next(_request):
        return Response(status_code=200)

    response = asyncio.run(
        auth_middleware.authenticate_request(request, call_next)
    )

    assert response.status_code == 200
    assert "x-request-id" not in response.headers
