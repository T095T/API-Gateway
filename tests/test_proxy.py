import base64
import hashlib
import json
import time

import httpx
import jwt as pyjwt
import pytest

from gateway.main import app


TEST_KEY = "test-key"
TEST_JWT_SECRET = "s" * 40


@pytest.fixture
def make_gateway(monkeypatch):
    """Return a function that builds a client talking to the gateway,
    with a fake upstream defined by `handler(request) -> httpx.Response`.

    ASGITransport does not run `lifespan`, so we put the upstream client
    on app.state ourselves, with a MockTransport instead of the network.
    Requests carry a valid API key by default.
    """
    monkeypatch.setattr("gateway.middleware.KEYS", {
        hashlib.sha256(TEST_KEY.encode()).hexdigest(): {"client": "tester", "enabled": True},
        hashlib.sha256(b"off-key").hexdigest(): {"client": "off", "enabled": False},
    })
    monkeypatch.setattr("gateway.middleware.JWT_SECRET", TEST_JWT_SECRET)

    def _make(handler, api_key=TEST_KEY):
        app.state.client = httpx.AsyncClient(
            base_url="http://upstream",
            transport=httpx.MockTransport(handler),
        )
        headers = {"X-API-Key": api_key} if api_key else {}
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            headers=headers,
        )

    yield _make


async def test_get_is_forwarded_with_method_and_path(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return httpx.Response(200, text="ok")

    async with make_gateway(handler) as gw:
        r = await gw.get("/hello/world")

    assert r.status_code == 200
    assert r.text == "ok"
    assert seen == {"method": "GET", "path": "/hello/world"}


async def test_repeated_query_keys_are_preserved(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["query"] = request.url.params.multi_items()
        return httpx.Response(200)

    async with make_gateway(handler) as gw:
        await gw.get("/x?a=1&a=2&b=3")

    assert seen["query"] == [("a", "1"), ("a", "2"), ("b", "3")]


async def test_host_is_not_forwarded_but_custom_header_is(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = request.headers
        return httpx.Response(200)

    async with make_gateway(handler) as gw:
        await gw.get("/x", headers={"X-Test": "hi"})

    assert seen["headers"]["x-test"] == "hi"
    assert seen["headers"]["host"] == "upstream"  # not the gateway's host


async def test_binary_post_body_arrives_intact(make_gateway):
    seen = {}
    payload = bytes(range(256))  # not valid UTF-8

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = request.content
        return httpx.Response(201)

    async with make_gateway(handler) as gw:
        r = await gw.post("/upload", content=payload)

    assert r.status_code == 201
    assert seen["method"] == "POST"
    assert seen["body"] == payload


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "OPTIONS"])
async def test_other_methods_are_forwarded(make_gateway, method):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        return httpx.Response(204)

    async with make_gateway(handler) as gw:
        r = await gw.request(method, "/x")

    assert r.status_code == 204
    assert seen["method"] == method


async def test_upstream_status_code_is_passed_through(make_gateway):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="nope")

    async with make_gateway(handler) as gw:
        r = await gw.get("/missing")

    assert r.status_code == 404
    assert r.text == "nope"


async def test_upstream_timeout_gives_504(make_gateway):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    async with make_gateway(handler) as gw:
        r = await gw.get("/slow")

    assert r.status_code == 504


async def test_connect_timeout_also_gives_504(make_gateway):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("no answer", request=request)

    async with make_gateway(handler) as gw:
        r = await gw.get("/slow")

    assert r.status_code == 504


async def test_unreachable_upstream_gives_502(make_gateway):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with make_gateway(handler) as gw:
        r = await gw.get("/x")

    assert r.status_code == 502


async def test_error_body_does_not_leak_internal_details(make_gateway):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused by 10.1.2.3:9000", request=request)

    async with make_gateway(handler) as gw:
        r = await gw.get("/x")

    assert "10.1.2.3" not in r.text


async def test_response_headers_are_filtered_and_repeats_kept(make_gateway):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers=[
                ("x-custom", "1"),
                ("connection", "close"),
                ("keep-alive", "timeout=5"),
                ("set-cookie", "a=1"),
                ("set-cookie", "b=2"),
            ],
            text="body",
        )

    async with make_gateway(handler) as gw:
        r = await gw.get("/x")

    assert r.headers["x-custom"] == "1"
    assert "connection" not in r.headers
    assert "keep-alive" not in r.headers
    assert r.headers.get_list("set-cookie") == ["a=1", "b=2"]


# ---- Milestone 3: request IDs and structured logging ----

async def test_request_id_is_generated_returned_and_forwarded(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["id"] = request.headers.get("x-request-id")
        return httpx.Response(200)

    async with make_gateway(handler) as gw:
        r = await gw.get("/x")

    assert r.headers["x-request-id"]
    assert seen["id"] == r.headers["x-request-id"]


async def test_client_request_id_is_reused_and_not_duplicated(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["ids"] = request.headers.get_list("x-request-id")
        return httpx.Response(200)

    async with make_gateway(handler) as gw:
        r = await gw.get("/x", headers={"X-Request-ID": "abc-123"})

    assert r.headers["x-request-id"] == "abc-123"
    assert seen["ids"] == ["abc-123"]  # exactly one copy reaches the upstream


@pytest.mark.parametrize("bad", ["x" * 65, "has space", "semi;colon", "naïve"])
async def test_unsafe_request_id_is_replaced(make_gateway, bad):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    async with make_gateway(handler) as gw:
        r = await gw.get("/x", headers={"X-Request-ID": bad.encode("utf-8")})

    assert r.headers["x-request-id"] != bad


async def test_one_json_log_line_per_request(make_gateway, caplog):
    import json
    import logging

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201)

    with caplog.at_level(logging.INFO, logger="gateway"):
        async with make_gateway(handler) as gw:
            r = await gw.get("/hello?secret=1")

    records = [json.loads(rec.getMessage()) for rec in caplog.records if rec.name == "gateway"]
    assert len(records) == 1
    log = records[0]
    assert log["request_id"] == r.headers["x-request-id"]
    assert log["method"] == "GET"
    assert log["path"] == "/hello"          # query string is not logged
    assert log["status"] == 201
    assert log["upstream"] == 201
    assert log["duration_ms"] >= 0


@pytest.mark.parametrize("exc, status, upstream", [
    (httpx.ReadTimeout("slow"), 504, "timeout"),
    (httpx.ConnectError("refused"), 502, "unreachable"),
])
async def test_failures_are_logged_too(make_gateway, caplog, exc, status, upstream):
    import json
    import logging

    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    with caplog.at_level(logging.INFO, logger="gateway"):
        async with make_gateway(handler) as gw:
            await gw.get("/x")

    log = json.loads([r for r in caplog.records if r.name == "gateway"][-1].getMessage())
    assert log["status"] == status
    assert log["upstream"] == upstream


async def test_unhandled_crash_gives_500_with_request_id_and_is_logged(make_gateway, caplog):
    import json
    import logging

    def handler(request: httpx.Request) -> httpx.Response:
        # not an httpx error, so the route does not catch it
        raise RuntimeError("boom")

    with caplog.at_level(logging.INFO, logger="gateway"):
        async with make_gateway(handler) as gw:
            r = await gw.get("/x")

    assert r.status_code == 500
    assert r.headers["x-request-id"]
    assert "boom" not in r.text  # internal details are not leaked

    gateway_logs = [rec for rec in caplog.records if rec.name == "gateway"]
    # the crash itself (with traceback), then the normal per-request line
    assert any(rec.exc_info for rec in gateway_logs)
    last = json.loads(gateway_logs[-1].getMessage())
    assert last["status"] == 500
    assert last["request_id"] == r.headers["x-request-id"]


# ---- Milestone 4: API keys ----

def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200)


async def test_missing_key_gives_401(make_gateway):
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x")
    assert r.status_code == 401
    assert r.headers["www-authenticate"]


async def test_wrong_key_gives_401(make_gateway):
    async with make_gateway(_ok, api_key="nope") as gw:
        r = await gw.get("/x")
    assert r.status_code == 401


async def test_disabled_client_gives_403(make_gateway):
    async with make_gateway(_ok, api_key="off-key") as gw:
        r = await gw.get("/x")
    assert r.status_code == 403


async def test_valid_key_passes_and_is_not_forwarded(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200)

    async with make_gateway(handler) as gw:
        r = await gw.get("/x")

    assert r.status_code == 200
    assert seen["key"] is None  # the upstream never sees the client's key


async def test_rejected_request_never_reaches_upstream(make_gateway):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    async with make_gateway(handler, api_key="nope") as gw:
        await gw.get("/x")

    assert calls == []


async def test_401_is_logged_with_request_id_and_without_the_key(make_gateway, caplog):
    import json
    import logging

    with caplog.at_level(logging.INFO, logger="gateway"):
        async with make_gateway(_ok, api_key="super-secret-wrong-key") as gw:
            r = await gw.get("/x")

    logs = [rec.getMessage() for rec in caplog.records if rec.name == "gateway"]
    assert json.loads(logs[-1])["status"] == 401
    assert json.loads(logs[-1])["request_id"] == r.headers["x-request-id"]
    assert all("super-secret-wrong-key" not in line for line in logs)


async def test_client_id_is_logged_for_valid_key(make_gateway, caplog):
    import json
    import logging

    with caplog.at_level(logging.INFO, logger="gateway"):
        async with make_gateway(_ok) as gw:
            await gw.get("/x")

    log = json.loads([r for r in caplog.records if r.name == "gateway"][-1].getMessage())
    assert log["client_id"] == "tester"


# ---- Milestone 4: JWT ----

def _token(secret=TEST_JWT_SECRET, **overrides):
    now = int(time.time())
    claims = {"sub": "tester", "iat": now, "exp": now + 3600, **overrides}
    return pyjwt.encode(claims, secret, algorithm="HS256")


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def test_valid_token_passes(make_gateway):
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(_token()))
    assert r.status_code == 200


async def test_expired_token_gives_401(make_gateway):
    token = _token(exp=int(time.time()) - 10)
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(token))
    assert r.status_code == 401


async def test_token_signed_with_other_secret_gives_401(make_gateway):
    token = _token(secret="x" * 40)
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(token))
    assert r.status_code == 401


async def test_tampered_token_gives_401(make_gateway):
    header, _, signature = _token().split(".")
    evil = base64.urlsafe_b64encode(
        json.dumps({"sub": "admin", "exp": int(time.time()) + 3600}).encode()
    ).rstrip(b"=").decode()
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(f"{header}.{evil}.{signature}"))
    assert r.status_code == 401


async def test_alg_none_token_gives_401(make_gateway):
    token = pyjwt.encode(
        {"sub": "admin", "exp": int(time.time()) + 3600}, None, algorithm="none"
    )
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(token))
    assert r.status_code == 401


async def test_token_without_exp_gives_401(make_gateway):
    token = pyjwt.encode({"sub": "tester"}, TEST_JWT_SECRET, algorithm="HS256")
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(token))
    assert r.status_code == 401


async def test_token_and_api_key_together_is_rejected(make_gateway):
    async with make_gateway(_ok) as gw:  # default client already sends a valid key
        r = await gw.get("/x", headers=_bearer(_token()))
    assert r.status_code == 401


async def test_jwt_disabled_without_secret(make_gateway, monkeypatch):
    monkeypatch.setattr("gateway.middleware.JWT_SECRET", None)
    async with make_gateway(_ok, api_key=None) as gw:
        r = await gw.get("/x", headers=_bearer(_token()))
    assert r.status_code == 401


async def test_authorization_header_is_not_forwarded(make_gateway):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200)

    async with make_gateway(handler, api_key=None) as gw:
        await gw.get("/x", headers=_bearer(_token()))
    assert seen["auth"] is None


async def test_token_is_never_logged_and_sub_becomes_client_id(make_gateway, caplog):
    import logging

    token = _token()
    with caplog.at_level(logging.INFO, logger="gateway"):
        async with make_gateway(_ok, api_key=None) as gw:
            await gw.get("/x", headers=_bearer(token))

    logs = [r.getMessage() for r in caplog.records if r.name == "gateway"]
    assert json.loads(logs[-1])["client_id"] == "tester"
    assert all(token not in line for line in logs)
