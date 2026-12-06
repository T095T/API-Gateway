# API Gateway with Rate Limiting

A reverse proxy / API gateway written in Python. It sits in front of backend
services and handles the shared concerns in one place: routing, authentication,
rate limiting, and request logging.

Built as a learning project to understand concurrency, middleware design, and
the trade-offs of distributed counting.

## How it works

```
                 ┌──────────────────── GATEWAY ─────────────────────┐
                 │                                                  │
Client ─────────▶│ Logging → Auth → Rate Limit → Router → Proxy     │───▶ users service
                 │                     │                            │───▶ orders service
                 └─────────────────────┼────────────────────────────┘
                                       ▼
                                 Redis (shared counters)
```

Each stage is a middleware. Any stage can stop a request early, for example
`401` from Auth or `429` from the rate limiter, so the upstream never sees it.

## Features

- [ ] Reverse proxy (all HTTP methods, query string and body preserved)
- [ ] Config-driven routing table (YAML, longest-prefix match, hot reload)
- [ ] Middleware chain with request IDs and structured logging
- [ ] Authentication: API keys, then JWT
- [ ] Token bucket rate limiter
- [ ] Sliding window rate limiter
- [ ] Redis-backed limiters (atomic Lua scripts, works across multiple instances)
- [ ] Per-route and per-key limit policies
- [ ] Load test results and write-up

## Tech stack

- Python 3.14
- FastAPI + uvicorn
- httpx (async upstream client)
- Redis (shared rate-limit state)
- PyYAML (config)
- pytest

## Project structure

```
api-gateway/
├── gateway/
│   ├── __init__.py
│   └── proxy.py            # the gateway
├── dummy_upstream.py       # fake backend that echoes requests, for testing
├── tests/
├── requirements.txt
└── README.md
```

## Getting started

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install fastapi "uvicorn[standard]" httpx pyyaml redis pytest pytest-asyncio
```

Start the fake backend (port 9000):

```bash
uvicorn dummy_upstream:app --port 9000
```

Start the gateway (port 8080):

```bash
uvicorn gateway.proxy:app --port 8080
```

Send a request through the gateway:

```bash
curl "localhost:8080/users/42?x=1"
```

Redis is needed from the Redis-backed limiter milestone onward:

```bash
docker run -p 6379:6379 redis
```

## Milestones

1. Plain reverse proxy
2. YAML routing table with hot reload
3. Middleware chain, request IDs, and structured logging
4. Authentication (API keys, then JWT)
5. In-memory token bucket and sliding window limiters
6. Redis-backed limiters with Lua scripts, plus a fail-open vs fail-closed decision
7. Per-route and per-key policies
8. Load testing with 2 gateway instances on 1 Redis

Stretch goals: circuit breaker, load balancing, health checks, Prometheus
metrics, admin API.

## Design notes

Trade-offs this project explores:

- **Token bucket vs sliding window:** bursts allowed vs strict accuracy, and
  O(1) vs O(n) memory per key.
- **Accuracy vs latency:** a shared Redis check costs a network round-trip on
  every request.
- **Atomicity:** a read-then-write on a shared counter is a race condition.
  Lua scripts make the check and update a single atomic step.
- **Fail open vs fail closed:** what the gateway does when Redis is down.

## Testing

```bash
pytest
```

To verify limits across instances: run two gateways on different ports against
one Redis, fire concurrent requests with `k6` or `vegeta`, and check the total
number allowed matches the configured limit.

## License

MIT
