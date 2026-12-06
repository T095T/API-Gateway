from fastapi import FastAPI, Request
from contextlib import asynccontextmanager
import httpx


UPSTREAM_URL = "http://localhost:9000"
app = FastAPI()



@asynccontextmanager
async def lifespan(app:FastAPI):
  app.state.client = httpx.AsyncClient(
    base_url=UPSTREAM_URL,
    timeout=httpx.Timeout(10.0,connect=3.0),
    
  )
  yield
  await app.state.client.aclose()


app = FastAPI(lifespan=lifespan)


@app.api_route("/{path:path}",methods=["GET","POST","PUT","DELETE","PATCH"])
async def gateway(path:str, request:Request):
   client = request.app.state.client
   return {"hello": "from gateway" , "path": path}