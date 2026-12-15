# Two layers. request_context_middleware is the OUTERMOST one: it gives every
# request an ID and logs one JSON line, including 401/403/429 responses.
# request_auth_middleware sits inside it and checks an API key or a JWT.

import hashlib
import json
import logging
import re
import time
import uuid
from pathlib import Path
import jwt
import os

import yaml
from fastapi import Request, Response
from fastapi.responses import JSONResponse

logger = logging.getLogger("gateway")

# Accept a client-supplied ID only if it is short and made of safe characters.
# Anything else is replaced, so odd values never reach our logs or the upstream.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


async def request_context_middleware(request: Request, call_next):
    incoming = request.headers.get("x-request-id", "")
    request_id = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex

    # the proxy route reads this and forwards it to the upstream
    request.state.request_id = request_id

    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # an unhandled crash: log it, and still answer with our request ID
        logger.exception(json.dumps({"event": "unhandled_exception", "request_id": request_id}))
        response = Response("Internal Server Error", status_code=500)
    duration_ms = (time.perf_counter() - start) * 1000

    response.headers["X-Request-ID"] = request_id

    logger.info(json.dumps({
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,  # no query string: it may hold secrets
        "status": response.status_code,
        # set by the auth layer; None if the request never got that far
        "client_id": getattr(request.state, "client_id", None),
        # set by the proxy route: upstream's status, or "timeout" / "unreachable"
        "upstream": getattr(request.state, "upstream", None),
        "duration_ms": round(duration_ms, 1),
    }))
    return response


KEYS_FILE = Path(__file__).resolve().parent.parent / "config" / "api_keys.yaml"


def load_keys(path=KEYS_FILE) -> dict:
    with open(path) as f:
        return (yaml.safe_load(f) or {}).get("keys") or {}


KEYS = load_keys()  # {sha256 hex of key: {"client": ..., "enabled": ...}}


JWT_SECRET = os.environ.get("GATEWAY_JWT_SECRET")  # None -> JWT auth is disabled
if JWT_SECRET is not None and len(JWT_SECRET) < 32:
    raise RuntimeError("GATEWAY_JWT_SECRET must be at least 32 characters")
JWT_ALGORITHMS = ["HS256"]  # pinned here; never taken from the token itself


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized"},
        status_code=401,
        headers={"WWW-Authenticate": "Bearer, ApiKey"},
    )


def _bearer_token(request: Request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


# Must be registered INSIDE request_context_middleware, so 401s get logged.
# Rule: a request must use exactly one credential. Both at once is rejected.
async def request_auth_middleware(request: Request, call_next):
    api_key = request.headers.get("x-api-key")
    token = _bearer_token(request)

    if api_key and token:
        return _unauthorized()

    if token:
        if not JWT_SECRET:
            return _unauthorized()
        try:
            payload = jwt.decode(
                token,
                JWT_SECRET,
                algorithms=JWT_ALGORITHMS,
                options={"require": ["exp", "sub"]},
            )
        except jwt.InvalidTokenError:  # bad signature, expired, malformed, alg none...
            return _unauthorized()
        request.state.client_id = str(payload["sub"])
        return await call_next(request)

    if api_key:
        record = KEYS.get(hashlib.sha256(api_key.encode()).hexdigest())
        if record is None:
            return _unauthorized()
        if not record.get("enabled", True):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        request.state.client_id = record["client"]  # later layers use this
        return await call_next(request)

    return _unauthorized()
