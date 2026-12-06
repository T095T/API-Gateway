from fastapi import FastAPI,Request
import asyncio
import base64

app = FastAPI()


@app.api_route("/sleep/{seconds:int}",methods=["GET","POST","PUT","DELETE","PATCH","OPTIONS","HEAD"])
async def delay_home( seconds:int, request:Request):
    await asyncio.sleep(seconds)
    body  = await request.body()
    return {
        "method": request.method,
        "url": str(request.url),
        "query": request.query_params.multi_items(),
        "headers": dict(request.headers),
        "body": base64.b64encode(body).decode() or None,
    }




@app.api_route("/{path:path}",methods=["GET","POST","PUT","DELETE","PATCH","OPTIONS","HEAD"])
async def home_page(path:str, request:Request):
    body  = await request.body()
    return {
        "method": request.method,
        "url": str(request.url),
        "query": request.query_params.multi_items(),
        "headers": dict(request.headers),
        "body": base64.b64encode(body).decode() or None,
    }


        
    