"""Genie: bounded planner, real remote MCP client, no model-controlled checkout."""
import os,re,json,time,logging
from collections import defaultdict
import asyncio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from . import commerce as c
log=logging.getLogger(__name__)
pending={}
context={}
locks=defaultdict(asyncio.Lock)
NUMBERS={"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10,"do":2,"teen":3}
YES={"yes","yes please","confirm","confirm order","place order","haan","ha","okay","ok","approve","order now","yes confirm"}
NO={"no","no thanks","cancel","not now","stop","nahi"}
def norm(s):return re.sub(r"[^a-z0-9]+"," ",s.lower()).strip()
def quantity(t):
    m=re.search(r"\b(?:make it|for|order|get me|add|quantity(?: to)?)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten|do|teen)\b",t)
    if not m:return 1
    v=m.group(1);return int(v) if v.isdigit() else NUMBERS[v]
def parse(t,p):
    t=norm(t);q=quantity(t)
    budgets=re.search(r"\b(?:under|below|within|budget(?: of)?|less than|max(?:imum)?|upto|up to)\s*(?:rs|inr)?\s*(\d+)",t)
    etas=re.search(r"\b(\d+)\s*(?:minutes?|mins?)\b",t)
    opts={"quantity":q,"max_total":min(int(budgets.group(1)),p["budget"]) if budgets else p["budget"]}
    if etas:opts["max_eta_minutes"]=int(etas.group(1))
    if re.search(r"less spicy|not spicy|mild|non spicy",t):opts["max_spice"]=2
    elif re.search(r"spicy|teekha|tikha",t):opts["min_spice"]=4
    if "jain" in t:opts["diet"]="jain"
    elif re.search(r"\b(vegetarian|veg)\b",t) and "non veg" not in t:opts["diet"]="veg"
    for cuisine in ("Chinese","South Indian","North Indian","Biryani","Street Food","Healthy","Seafood","Desserts"):
        if cuisine.lower() in t:opts["cuisine"]=cuisine
    if "dessert" in t or "sweet" in t:opts["cuisine"]="Desserts"
    allergens=[]
    for a,words in {"peanut":"peanuts?|groundnuts?","tree_nut":"tree nuts?|cashew|almond","gluten":"gluten|wheat","dairy":"dairy|milk","soy":"soy|soya","egg":"egg","shellfish":"shellfish|prawn|shrimp"}.items():
        if re.search(r"(?:no|without|allergic to|allergy to|avoid)\s+(?:"+words+r")\b|(?:"+words+r")\s+free",t):allergens.append(a)
    if allergens:opts["exclude_allergens"]=allergens
    # Catalogue-derived dish matching, preserving actual IDs and not consuming descriptions.
    names=sorted({norm(re.sub(r"\s*\([^)]*\)","",x["name"])) for x in c.DISHES.values()},key=len,reverse=True)
    for name in names:
        if re.search(r"\b"+re.escape(name)+r"s?\b",t):opts["dish_name"]=name;break
    if "chicken biryani" in t:opts["dish_name"]="chicken biryani"
    if "paneer biryani" in t:opts["dish_name"]="paneer biryani"
    for r in c.RESTAURANTS.values():
        if r["city"]==p["city"] and norm(r["name"]) in t:opts["restaurant_name"]=r["name"];break
    if not opts.get("restaurant_name"):
        r=re.search(r"(?:order|get|food)\s+from\s+(.+?)(?:\s+whatever|\s+under|\s+please|$)",t)
        if r:opts["restaurant_name"]=r.group(1)
    return opts
async def llm_plan(text,p,prior):
    """Optional OpenAI-compatible LLM extracts preferences; it cannot choose IDs or invoke checkout."""
    key=os.getenv("GROQ_API_KEY") or os.getenv("LLM_API_KEY")
    if not key:return {},0.0,0
    prompt="""Extract search constraints as a JSON object, no prose. Allowed keys: dish_name, cuisine, restaurant_name, quantity, max_total, max_eta_minutes, min_spice, max_spice, diet, exclude_allergens, clarify. Never output confirmation or tool calls. Only include explicit constraints. If vague, clarify is a short question. The profile is immutable safety context."""
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response=await client.post(os.getenv("LLM_BASE_URL","https://api.groq.com/openai/v1").rstrip("/")+"/chat/completions",headers={"Authorization":"Bearer "+key},json={"model":os.getenv("LLM_MODEL","llama-3.3-70b-versatile"),"messages":[{"role":"system","content":prompt},{"role":"user","content":json.dumps({"request":text,"profile":{"diet":p["diet"],"allergens":p["allergens"],"budget":p["budget"],"city":p["city"]},"previous_constraints":prior})}],"temperature":0,"response_format":{"type":"json_object"}})
            response.raise_for_status();data=response.json();plan=json.loads(data["choices"][0]["message"]["content"]);usage=data.get("usage",{})
            cost=(usage.get("prompt_tokens",0)*float(os.getenv("LLM_INPUT_USD_PER_MILLION","0"))+usage.get("completion_tokens",0)*float(os.getenv("LLM_OUTPUT_USD_PER_MILLION","0")))/1e6
            return plan,cost,usage.get("total_tokens",0)
    except Exception:log.warning("Planner unavailable; falling back to local constraint parser");return {},0.0,0
def format_cart(cart):
    lines="; ".join(f"{x['quantity']} × {x['name']} (₹{x['line_total']})" for x in cart["items"])
    return f"{lines}. Total ₹{cart['total']} · estimated {cart['eta_minutes']} min."
def validated_plan(raw,p):
    out={}
    if not isinstance(raw,dict):return out
    for k in ("dish_name","cuisine","restaurant_name","clarify"):
        if isinstance(raw.get(k),str) and 0<len(raw[k])<=100:out[k]=raw[k]
    for k,lo,hi in [("quantity",1,100),("max_total",1,p["budget"]),("max_eta_minutes",1,180),("min_spice",1,5),("max_spice",1,5)]:
        if type(raw.get(k)) is int and lo<=raw[k]<=hi:out[k]=raw[k]
    if raw.get("diet") in ("veg","jain","eggetarian","nonveg"):out["diet"]=raw["diet"]
    if isinstance(raw.get("exclude_allergens"),list):out["exclude_allergens"]=[c.normalize_allergen(x) for x in raw["exclude_allergens"] if isinstance(x,str)][:20]
    return out
async def run(uid,token,message,emit):
    start=time.perf_counter(); calls=0;cost=0.0;tokens=0
    async with locks[uid]:
        p=c.get_profile(uid);t=norm(message)
        async with streamablehttp_client(os.getenv("MCP_INTERNAL_URL",f"http://127.0.0.1:{os.getenv('PORT','8000')}/mcp"),headers={"Authorization":"Bearer "+token},httpx_client_factory=lambda **kw: httpx.AsyncClient(**kw,trust_env=False,follow_redirects=True)) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                async def tool(name,args=None):
                    nonlocal calls
                    calls+=1;await emit({"type":"tool","name":name,"args":args or {},"status":"running"})
                    res=await session.call_tool(name,args or {})
                    if res.isError:
                        err=" ".join(getattr(x,"text","") for x in res.content);await emit({"type":"tool","name":name,"status":"blocked","summary":err[:220]});raise c.PolicyError(err)
                    value=res.structuredContent
                    if value is None:value=json.loads(res.content[0].text)
                    summary={"search_restaurants":lambda:f"{len(value['restaurants'])} matching restaurants","get_menu":lambda:f"{len(value['dishes'])} safe menu items","view_cart":lambda:f"₹{value['total']} · {len(value['items'])} items","add_to_cart":lambda:f"Cart updated · ₹{value['total']}","preview_order":lambda:"Preview generated; waiting for consent","place_order":lambda:value["order_id"],"track_order":lambda:value["status"],"cancel_order":lambda:value["status"]}.get(name,lambda:"Done")()
                    await emit({"type":"tool","name":name,"status":"completed","summary":summary})
                    if name in ("add_to_cart","view_cart"):await emit({"type":"cart","cart":value})
                    if name=="place_order":await emit({"type":"order","order":value})
                    return value
                outcome="answered";answer=""
                try:
                    if t in YES:
                        prev=pending.get(uid)
                        if not prev:answer="There is no current order preview. What would you like to order?";outcome="clarify"
                        elif prev["requires_extra_confirmation"]:
                            prev=await tool("preview_order",{"confirmation_id":prev["confirmation_id"],"confirm_high_value":True});pending[uid]=prev
                            answer="High-value spend approved. Final preview: "+format_cart(prev["cart"])+" Reply YES again to place it.";outcome="preview"
                        else:
                            order=await tool("place_order",{"confirmation_id":prev["confirmation_id"]});pending.pop(uid,None)
                            answer=f"Order {order['order_id']} placed! Estimated delivery: {order['eta_minutes']} minutes. You can track it here.";outcome="placed"
                    elif t in NO:
                        pending.pop(uid,None);answer="No order placed. Your cart is still available.";outcome="declined"
                    elif "track" in t or "where is my order" in t or t.startswith("cancel order"):
                        order_ids=re.findall(r"TG-[A-F0-9]{12}",message.upper())
                        previous=c.orders(uid);oid=order_ids[0] if order_ids else previous[0]["order_id"] if previous else None
                        if not oid:answer="Which order should I look up?";outcome="clarify"
                        else:
                            order=await tool("cancel_order" if t.startswith("cancel") else "track_order",{"order_id":oid})
                            await emit({"type":"order","order":order});answer=f"Order {oid}: {order['status'].replace('_',' ').title()}."
                    elif "usual" in t or "reorder" in t:
                        history=[o for o in c.orders(uid) if o["status"]!="CANCELLED"]
                        if not history:answer="I don't have a past order for you yet. What cuisine would you like to try?";outcome="clarify"
                        else:
                            line=history[0]["items"][0]
                            current=await tool("view_cart")
                            if current["items"]:
                                answer=f"Your recent favourite was {line['name']}. Your cart already has items; would you like to clear it or add the favourite?"
                                outcome="clarify"
                            else:
                                await tool("add_to_cart",{"dish_id":line["id"],"quantity":line["quantity"]})
                                prev=await tool("preview_order");pending[uid]=prev;outcome="preview"
                                answer=f"Your recent favourite: {format_cart(prev['cart'])} Reply YES to confirm." + (" Extra high-value approval is required." if prev["requires_extra_confirmation"] else "")
                    elif t in ("cart","show cart","view cart","checkout","preview","place my order"):
                        current=await tool("view_cart")
                        if not current["items"]:answer="Your cart is empty. What would you like to eat?";outcome="clarify"
                        elif t in ("checkout","preview","place my order"):
                            prev=await tool("preview_order");pending[uid]=prev;outcome="preview"
                            answer=format_cart(prev["cart"])+(" This exceeds ₹2,000. Reply YES to approve the spend, then confirm again." if prev["requires_extra_confirmation"] else " Reply YES to confirm your order.")
                        else:answer=format_cart(current)
                    elif t in ("clear cart","empty cart"):
                        pending.pop(uid,None);await tool("add_to_cart",{"action":"clear"});answer="Cart cleared."
                    else:
                        pending.pop(uid,None)
                        current=await tool("view_cart")
                        prior=context.get(uid,{})
                        edit=bool(re.search(r"\b(make it|swap|replace|instead|remove|less spicy|change|add another)\b",t))
                        if edit and not current["items"] and re.search(r"make it|swap|replace|remove|add another",t):
                            answer="Which dish should I change? Your cart is empty.";outcome="clarify"
                        elif current["items"] and re.search(r"\bmake it\b|\badd another\b",t):
                            line=current["items"][0];qty=quantity(t) if "make it" in t else line["quantity"]+1
                            await tool("add_to_cart",{"dish_id":line["id"],"quantity":qty,"action":"set"})
                            prev=await tool("preview_order");pending[uid]=prev;outcome="preview";answer=format_cart(prev["cart"])+" Reply YES to confirm."+(" Extra confirmation required." if prev["requires_extra_confirmation"] else "")
                        elif current["items"] and "remove" in t:
                            line=next((x for x in current["items"] if norm(x["name"]).split()[0] in t),current["items"][0])
                            await tool("add_to_cart",{"dish_id":line["id"],"action":"remove"});answer="Removed "+line["name"]+". No order placed."
                        else:
                            opts=parse(message,p)
                            llm,cost,tokens=await llm_plan(message,p,prior)
                            lp=validated_plan(llm,p)
                            local=opts.copy();opts={**lp,**opts}
                            if "exclude_allergens" in lp:opts["exclude_allergens"]=sorted(set(lp["exclude_allergens"]+local.get("exclude_allergens",[])))
                            # Dietary and explicit budget constraints are never weakened by the optional model.
                            if "max_total" in lp and "under" not in t and "budget" not in t:opts["max_total"]=min(opts["max_total"],lp["max_total"])
                            if "quantity" in lp and local["quantity"]==1:opts["quantity"]=lp["quantity"]
                            if "swap" in t or "replace" in t:
                                opts.pop("dish_name",None);opts["quantity"]=current["items"][0]["quantity"] if current["items"] else 1
                            if prior and (edit or prior.get("clarification")):
                                opts={**{k:v for k,v in prior.items() if k!="clarification"},**opts}
                                if "swap" in t or "replace" in t:opts.pop("dish_name",None)
                            vague=t in ("something nice","something good","food","order food","hi","hello","hey","hungry","i am hungry","suggest something")
                            if vague or (opts.get("clarify") and not any(opts.get(k) for k in ("dish_name","cuisine","restaurant_name","min_spice","max_spice"))):
                                context[uid]={"clarification":True}
                                answer="What would you prefer — spicy, light, or a specific cuisine?";outcome="clarify"
                            else:
                                context[uid]=opts
                                qty=opts["quantity"];cap=opts["max_total"]
                                args={k:v for k,v in opts.items() if k in ("dish_name","cuisine","restaurant_name","max_eta_minutes","min_spice","max_spice","diet","exclude_allergens")}
                                args["max_price"]=cap//max(1,qty);args["limit"]=20
                                if current["items"] and not edit:
                                    if any((opts.get("diet") and not c.diet_ok(line,{"diet":opts["diet"]})) or set(line["allergens"])&set(opts.get("exclude_allergens",[])) or (opts.get("max_eta_minutes") and line["eta_minutes"]>opts["max_eta_minutes"]) for line in current["items"]):
                                        raise c.PolicyError("Existing cart conflicts with your new constraints. Clear or swap the existing dishes first")
                                    args["max_price"]=max(0,(cap-current["total"])//max(1,qty))
                                result=await tool("search_restaurants",args)
                                fallback=False
                                if not result["restaurants"] and args.get("restaurant_name"):
                                    args.pop("restaurant_name")
                                    result=await tool("search_restaurants",args)
                                    fallback=True
                                candidates=[d for r in result["restaurants"] for d in r["matching_dishes"]]
                                if edit and current["items"]:
                                    candidates=[d for d in candidates if d["id"]!=current["items"][0]["id"]]
                                if not candidates:
                                    if qty>=6:
                                        answer=f"I can't fit {qty} servings into your ₹{cap} budget. This may exceed ₹2,000. Would you like to increase your approved budget in Profile or reduce quantity?"
                                        outcome="budget_warning"
                                    else:
                                        # No silent fallback to an unsafe or constraint-violating dish.
                                        answer="I couldn't find an available match within your diet, allergens, budget and delivery constraints. Would you like a different dish or cuisine?"
                                        outcome="refuse_or_alternative"
                                else:
                                    candidates.sort(key=lambda d:(-d["rating"],d["eta_minutes"],d["price"],d["id"]))
                                    dish=candidates[0]
                                    await tool("get_menu",{"restaurant_id":dish["restaurant_id"]})
                                    action="replace" if edit and current["items"] else "add"
                                    arguments={"dish_id":dish["id"],"quantity":qty,"action":action,"max_total":cap}
                                    if action=="replace":arguments["replace_dish_id"]=current["items"][0]["id"]
                                    await tool("add_to_cart",arguments)
                                    prev=await tool("preview_order");pending[uid]=prev;outcome="preview"
                                    answer=("That restaurant wasn't available; here is a safe alternative. " if fallback else "")+f"I found {dish['name']} from {dish['restaurant_name']}. "+format_cart(prev["cart"])+" "
                                    answer+=("This exceeds ₹2,000. Reply YES to approve the spend; I'll ask once more before placing." if prev["requires_extra_confirmation"] else "Reply YES to place your order, or ask me to change it.")
                except c.PolicyError as err:
                    pending.pop(uid,None)
                    answer="I couldn't complete that safely. "+str(err).replace("Error executing tool ","")[:240]+". No new order was placed.";outcome="blocked"
                # Chunk the composed reply over SSE, even without an external model.
                for chunk in re.findall(r"\S+\s*",answer):
                    await emit({"type":"delta","text":chunk})
                await emit({"type":"done","outcome":outcome,"metrics":{"tool_calls":calls,"latency_ms":round((time.perf_counter()-start)*1000,1),"cost_usd":round(cost,8),"llm_tokens":tokens}})
