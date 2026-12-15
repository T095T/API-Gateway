from fastapi import FastAPI, Request,Response
from contextlib import asynccontextmanager
import logging
import httpx
from gateway.middleware import request_context_middleware, request_auth_middleware

# one JSON object per line, so keep the log format bare
logging.basicConfig(level=logging.INFO, format="%(message)s")


UPSTREAM_URL = "http://localhost:9000"

HOP_BY_HOP = {
    "host", "content-length", "connection", "keep-alive",
    "transfer-encoding", "te", "trailer", "upgrade",
    "proxy-authenticate", "proxy-authorization","content-encoding"
}

# uvicorn adds its own date/server, so drop the upstream's to avoid duplicates
RESPONSE_DROP = HOP_BY_HOP | {"date", "server"}

@asynccontextmanager
async def lifespan(app:FastAPI):
  app.state.client = httpx.AsyncClient(
    base_url=UPSTREAM_URL,
    timeout=httpx.Timeout(10.0,connect=3.0),
    
  )
  yield
  await app.state.client.aclose()


app = FastAPI(lifespan=lifespan)

#Define middleware
app.middleware("http")(request_auth_middleware)       # inner: runs second
app.middleware("http")(request_context_middleware)    # outer: runs first, logs everything


@app.api_route("/{path:path}",methods=["GET","POST","PUT","DELETE","PATCH","OPTIONS","HEAD"])
async def gateway(path:str, request:Request):
   client = request.app.state.client

   fwd_headers = [
      (k,v) for k,v in request.headers.items()
      if k.lower() not in HOP_BY_HOP and k.lower() not in ("x-request-id", "x-api-key", "authorization")
   ]
   # send our (validated) ID instead of whatever the client supplied
   fwd_headers.append(("x-request-id", request.state.request_id))
   try:
      upstream = await client.request(
         method=request.method,
         url=path,
         headers=fwd_headers,
         params=request.query_params.multi_items(),
         content=await request.body(),
      )
   except httpx.TimeoutException:
      request.state.upstream = "timeout"
      return Response(
         content = "Gateway Timeout: upstream took too long",
         status_code = 504,
      )
   except httpx.TransportError:
      request.state.upstream = "unreachable"
      return Response(
         content = "Bad Gateway: could not reach upstream",
         status_code = 502,
      )
   request.state.upstream = upstream.status_code
   response = Response(
      content = upstream.content,
      status_code = upstream.status_code,
   )
   # multi_items() keeps repeated headers (e.g. Set-Cookie) separate
   for name, value in upstream.headers.multi_items():
      if name.lower() not in RESPONSE_DROP:
         response.raw_headers.append(
            (name.lower().encode("latin-1"), value.encode("latin-1"))
         )
   return response
