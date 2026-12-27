import asyncio, json, os, time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal
from . import commerce as c, agent
from .mcp_server import mcp

mcp_app=mcp.streamable_http_app()
@asynccontextmanager
async def lifespan(app):
    c.init()
    async with mcp.session_manager.run():yield
app=FastAPI(title="Twiggy Genie",version="1.0.0",lifespan=lifespan)
@app.exception_handler(c.PolicyError)
async def policy_error(request,exc):return JSONResponse({"error":str(exc)},status_code=400)
def identity(authorization):
    try:return c.auth(authorization)
    except c.PolicyError as e:raise HTTPException(401,str(e),headers={"WWW-Authenticate":"Bearer"})
@app.middleware("http")
async def protect_mcp(request,call_next):
    if request.url.path.rstrip("/") == "/mcp":
        try:identity(request.headers.get("authorization"))
        except HTTPException as e:return JSONResponse({"error":e.detail},status_code=401,headers={"WWW-Authenticate":"Bearer"})
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Referrer-Policy"]="no-referrer"
    return response
class SignUp(BaseModel):
    email:str=Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$",max_length=254)
    password:str=Field(min_length=8,max_length=128)
    profile:c.Profile
class Login(BaseModel):
    email:str=Field(max_length=254);password:str=Field(min_length=1,max_length=128)
class CartInput(BaseModel):
    dish_id:str|None=None;quantity:int=Field(default=1,ge=0,le=100)
    action:Literal["add","set","remove","replace","clear"]="add"
    max_total:int|None=None;replace_dish_id:str|None=None
class PreviewInput(BaseModel):
    confirmation_id:str|None=None;confirm_high_value:bool=False
class PlaceInput(BaseModel):
    confirmation_id:str=Field(min_length=1,max_length=200)
class ChatInput(BaseModel):
    message:str=Field(min_length=1,max_length=1500)
@app.get("/api/health")
async def health():return {"status":"ok","restaurants":len(c.RESTAURANTS),"dishes":len(c.DISHES),"mcp":"/mcp"}
@app.post("/api/eval/token")
async def eval_token(profile:c.Profile):
    if os.getenv("ENABLE_EVAL_TOKEN","true").lower()!="true":raise HTTPException(404)
    return {"token":c.create_user(profile)}
@app.post("/api/auth/signup")
async def signup(data:SignUp):return {"token":c.create_user(data.profile,data.email,data.password)}
@app.post("/api/auth/login")
async def login(data:Login):return {"token":c.login(data.email,data.password)}
@app.get("/api/profile")
async def profile(authorization:str|None=Header(None)):return c.get_profile(identity(authorization))
@app.put("/api/profile")
async def update(p:c.Profile,authorization:str|None=Header(None)):
    uid=identity(authorization);agent.pending.pop(uid,None);agent.context.pop(uid,None)
    return c.update_profile(uid,p)
@app.get("/api/restaurants")
async def restaurants(authorization:str|None=Header(None),query:str="",cuisine:str|None=None,max_price:int|None=None,min_rating:float|None=None,max_eta_minutes:int|None=None,veg:bool|None=None):
    return {"restaurants":c.search(identity(authorization),query=query,cuisine=cuisine,max_price=max_price,min_rating=min_rating,max_eta=max_eta_minutes,veg=veg)}
@app.get("/api/restaurants/{rid}/menu")
async def menu(rid:str,authorization:str|None=Header(None)):return c.menu(identity(authorization),rid)
@app.get("/api/cart")
async def cart(authorization:str|None=Header(None)):return c.cart(identity(authorization))
@app.post("/api/cart")
async def edit_cart(data:CartInput,authorization:str|None=Header(None)):
    uid=identity(authorization);agent.pending.pop(uid,None)
    return c.modify(uid,**data.model_dump())
@app.post("/api/orders/preview")
async def preview(data:PreviewInput,authorization:str|None=Header(None)):return c.preview(identity(authorization),**data.model_dump())
@app.post("/api/orders")
async def place(data:PlaceInput,authorization:str|None=Header(None)):return c.place(identity(authorization),data.confirmation_id)
@app.get("/api/orders")
async def orders(authorization:str|None=Header(None)):return c.orders(identity(authorization))
@app.get("/api/orders/{oid}")
async def track(oid:str,authorization:str|None=Header(None)):return c.track(identity(authorization),oid)
@app.post("/api/orders/{oid}/cancel")
async def cancel(oid:str,authorization:str|None=Header(None)):return c.cancel(identity(authorization),oid)
@app.get("/api/orders/{oid}/events")
async def order_events(oid:str,authorization:str|None=Header(None)):
    uid=identity(authorization);c.track(uid,oid)
    async def gen():
        previous=None
        while True:
            order=c.track(uid,oid)
            if order["status"]!=previous:
                yield "data: "+json.dumps(order)+"\n\n";previous=order["status"]
            if previous in ("DELIVERED","CANCELLED"):break
            await asyncio.sleep(2)
    return StreamingResponse(gen(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
@app.post("/api/chat/reset")
async def reset_chat(authorization:str|None=Header(None)):
    uid=identity(authorization)
    async with agent.locks[uid]:
        agent.pending.pop(uid,None)
        agent.context.pop(uid,None)
    return {"ok":True}
@app.post("/api/chat")
async def chat(data:ChatInput,authorization:str|None=Header(None)):
    uid=identity(authorization);token=authorization[7:]
    async def gen():
        q=asyncio.Queue()
        async def emit(event):await q.put(event)
        async def worker():
            try:await agent.run(uid,token,data.message,emit)
            except asyncio.CancelledError:raise
            except Exception:
                await emit({"type":"delta","text":"The agent service is temporarily unavailable. Please try again; no additional order was requested."})
                await emit({"type":"done","outcome":"error","metrics":{}})
            finally:await q.put(None)
        task=asyncio.create_task(worker())
        try:
            while True:
                event=await q.get()
                if event is None:break
                yield "data: "+json.dumps(event,ensure_ascii=False)+"\n\n"
        finally:
            if not task.done():task.cancel()
    return StreamingResponse(gen(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
static=Path(__file__).resolve().parents[1]/"static"
app.mount("/static",StaticFiles(directory=static),name="static")
@app.get("/",include_in_schema=False)
async def home():return FileResponse(static/"index.html")
# Last mount preserves the actual /mcp path without redirecting MCP clients.
app.mount("/",mcp_app)
