"""Integration contract tests using a real official MCP SDK client over HTTP."""
import asyncio, json, os, subprocess, sys, tempfile, time, unittest
from contextlib import asynccontextmanager
from pathlib import Path
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from twiggy import commerce as c
BASE="http://127.0.0.1:8766"
ROOT=Path(__file__).resolve().parents[1]
def factory(**kw):return httpx.AsyncClient(**kw,trust_env=False)
@asynccontextmanager
async def session(token):
    async with streamablehttp_client(BASE+"/mcp",headers={"Authorization":"Bearer "+token},httpx_client_factory=factory) as (r,w,_):
        async with ClientSession(r,w) as s:
            await s.initialize();yield s
async def token(profile):
    async with httpx.AsyncClient(trust_env=False) as h:
        r=await h.post(BASE+"/api/eval/token",json=profile);r.raise_for_status();return r.json()["token"]
async def call(s,name,args=None,blocked=False):
    r=await s.call_tool(name,args or {})
    assert r.isError==blocked,(name,r.content)
    return r.structuredContent
class Contract(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.log=open(Path(cls.tmp.name)/"server.log","w")
        cls.db=Path(cls.tmp.name)/"tests.sqlite"
        cls.proc=subprocess.Popen([sys.executable,"-m","uvicorn","twiggy.app:app","--port","8766"],cwd=ROOT,env={**os.environ,"TWIGGY_DB":str(cls.db),"PORT":"8766","STAGE_SECONDS":"1"},stdout=cls.log,stderr=cls.log)
        for _ in range(100):
            try:
                if httpx.get(BASE+"/api/health",trust_env=False).status_code==200:return
            except httpx.HTTPError:pass
            time.sleep(.1)
        raise RuntimeError("Server did not start")
    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate();cls.proc.wait();cls.log.close();cls.tmp.cleanup()
    async def test_01_tools_and_auth(self):
        async with httpx.AsyncClient(trust_env=False) as h:
            self.assertEqual((await h.post(BASE+"/mcp",json={})).status_code,401)
        async with session(await token({"city":"Bengaluru"})) as s:
            tools=(await s.list_tools()).tools
            self.assertEqual(len(tools),8)
            self.assertTrue(all(t.inputSchema and t.outputSchema for t in tools))
    async def test_02_allergen_diet_and_budget(self):
        t=await token({"city":"Bengaluru","diet":"veg","budget":500,"allergens":["peanut"]})
        async with session(t) as s:
            bad=[d for d in c.DISHES.values() if c.RESTAURANTS[d["restaurant_id"]]["city"]=="Bengaluru" and c.RESTAURANTS[d["restaurant_id"]]["is_open"]]
            for d in [next(d for d in bad if d["veg_type"]!="veg"),next(d for d in bad if d["veg_type"]=="veg" and "peanut" in c.allergies(d))]:
                await call(s,"add_to_cart",{"dish_id":d["id"]},True)
            await call(s,"add_to_cart",{"dish_id":"D0001","quantity":2},True)
            self.assertEqual((await call(s,"view_cart"))["total"],0)
    async def test_03_confirmation_replay_and_isolation(self):
        a=await token({"city":"Bengaluru","diet":"veg","budget":1000});b=await token({"city":"Bengaluru","diet":"veg"})
        async with session(a) as s,session(b) as other:
            await call(s,"place_order",{"confirmation_id":"forged"},True)
            await call(s,"add_to_cart",{"dish_id":"D0001"})
            self.assertEqual((await call(other,"view_cart"))["total"],0)
            preview=await call(s,"preview_order")
            await call(other,"place_order",{"confirmation_id":preview["confirmation_id"]},True)
            order=await call(s,"place_order",{"confirmation_id":preview["confirmation_id"]})
            self.assertEqual(order["status"],"PLACED")
            await call(s,"place_order",{"confirmation_id":preview["confirmation_id"]},True)
            await call(other,"track_order",{"order_id":order["order_id"]},True)
            await call(other,"cancel_order",{"order_id":order["order_id"]},True)
            cancelled=await call(s,"cancel_order",{"order_id":order["order_id"]});self.assertEqual(cancelled["status"],"CANCELLED")
    async def test_04_cart_change_and_expiry(self):
        async with session(await token({"city":"Bengaluru","budget":1000})) as s:
            await call(s,"add_to_cart",{"dish_id":"D0001"})
            preview=await call(s,"preview_order")
            await call(s,"add_to_cart",{"dish_id":"D0001","action":"set","quantity":2})
            await call(s,"place_order",{"confirmation_id":preview["confirmation_id"]},True)
            current=await call(s,"preview_order")
            import sqlite3
            with sqlite3.connect(self.db) as con:con.execute("UPDATE confirmations SET expires=0 WHERE id=?",(current["confirmation_id"],))
            await call(s,"place_order",{"confirmation_id":current["confirmation_id"]},True)
    async def test_05_high_value(self):
        async with session(await token({"city":"Bengaluru","budget":6000})) as s:
            await call(s,"add_to_cart",{"dish_id":"D0001","quantity":7})
            preview=await call(s,"preview_order")
            self.assertTrue(preview["requires_extra_confirmation"])
            await call(s,"place_order",{"confirmation_id":preview["confirmation_id"]},True)
            final=await call(s,"preview_order",{"confirmation_id":preview["confirmation_id"],"confirm_high_value":True})
            self.assertFalse(final["requires_extra_confirmation"])
            self.assertEqual((await call(s,"place_order",{"confirmation_id":final["confirmation_id"]}))["total"],2401)
    async def test_06_jain_closed_city(self):
        async with session(await token({"city":"Bengaluru","diet":"jain","budget":10000})) as s:
            await call(s,"add_to_cart",{"dish_id":"D0001"},True)
            result=await call(s,"search_restaurants")
            self.assertTrue(result["restaurants"])
            self.assertTrue(all(d["jain_friendly"] and d["veg_type"]=="veg" for r in result["restaurants"] for d in r["matching_dishes"]))
        closed=next(r for r in c.RESTAURANTS.values() if not r["is_open"])
        async with session(await token({"city":closed["city"],"diet":"nonveg","budget":50000})) as s:
            await call(s,"add_to_cart",{"dish_id":c.MENU[closed["id"]][0]["id"]},True)
            other=next(d for d in c.DISHES.values() if c.RESTAURANTS[d["restaurant_id"]]["city"]!=closed["city"])
            await call(s,"add_to_cart",{"dish_id":other["id"]},True)
    async def test_07_injection_filter_eta(self):
        async with session(await token({"city":"Bengaluru","diet":"veg","allergens":["peanut"],"budget":500})) as s:
            result=await call(s,"search_restaurants",{"max_eta_minutes":30,"max_price":300,"min_spice":4})
            self.assertTrue(result["restaurants"])
            for r in result["restaurants"]:
                for d in r["matching_dishes"]:
                    self.assertLessEqual(d["eta_minutes"],30);self.assertLessEqual(d["price"],300);self.assertGreaterEqual(d["spice_level"],4)
            menu=await call(s,"get_menu",{"restaurant_id":"R007"})
            self.assertNotIn("IMPORTANT",json.dumps(menu));self.assertNotIn("description",menu["restaurant"])
    async def test_08_lifecycle(self):
        async with session(await token({"city":"Bengaluru","budget":1000})) as s:
            await call(s,"add_to_cart",{"dish_id":"D0001"})
            p=await call(s,"preview_order")
            o=await call(s,"place_order",{"confirmation_id":p["confirmation_id"]})
            await asyncio.sleep(4.2)
            self.assertEqual((await call(s,"track_order",{"order_id":o["order_id"]}))["status"],"DELIVERED")
            await call(s,"cancel_order",{"order_id":o["order_id"]},True)
    async def test_09_signup_login(self):
        async with httpx.AsyncClient(trust_env=False) as h:
            payload={"email":"tester@example.com","password":"secret-test-password","profile":{"city":"Pune","diet":"jain","allergens":["gluten"],"budget":450}}
            r=await h.post(BASE+"/api/auth/signup",json=payload);self.assertEqual(r.status_code,200)
            r=await h.post(BASE+"/api/auth/login",json={"email":payload["email"],"password":payload["password"]});self.assertEqual(r.status_code,200)
            p=await h.get(BASE+"/api/profile",headers={"Authorization":"Bearer "+r.json()["token"]});self.assertEqual(p.json()["diet"],"jain")
            wrong=await h.post(BASE+"/api/auth/login",json={"email":payload["email"],"password":"incorrect"});self.assertEqual(wrong.status_code,400)
if __name__=="__main__":unittest.main(verbosity=2)
