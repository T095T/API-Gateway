# Two layers. request_context_middleware is the OUTERMOST one: it gives every
# request an ID and logs one JSON line, including 401/403/429 responses.
# request_auth_middleware sits inside it and checks the API key.

import hashlib
import json
import logging
import re
import time
import uuid
from pathlib import Path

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


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized"},
        status_code=401,
        headers={"WWW-Authenticate": "ApiKey"},
    )


# Must be registered INSIDE request_context_middleware, so 401s get logged.
async def request_auth_middleware(request: Request, call_next):
    key = request.headers.get("x-api-key")
    if not key:
        return _unauthorized()

    record = KEYS.get(hashlib.sha256(key.encode()).hexdigest())
    if record is None:
        return _unauthorized()
    if not record.get("enabled", True):
        return JSONResponse({"error": "forbidden"}, status_code=403)

    request.state.client_id = record["client"]  # later layers use this
    return await call_next(request)
