# Outermost layer of the gateway: gives every request an ID and logs one
# JSON line per request. Auth and rate limiting will be added as more layers
# inside this one, so their 401/429 responses get logged too.

import json
import logging
import re
import time
import uuid

from fastapi import Request, Response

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
        # set by the proxy route: upstream's status, or "timeout" / "unreachable"
        "upstream": getattr(request.state, "upstream", None),
        "duration_ms": round(duration_ms, 1),
    }))
    return response
