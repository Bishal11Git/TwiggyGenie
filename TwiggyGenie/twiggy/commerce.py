"""Authoritative commerce policy. The agent is never the security boundary."""
import hashlib, hmac, json, math, os, re, secrets, sqlite3, time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field, field_validator

ROOT=Path(__file__).resolve().parents[1]
CITIES={"Bengaluru":(12.9716,77.5946),"Mumbai":(19.076,72.8777),"Delhi":(28.6139,77.209),"Hyderabad":(17.385,78.4867),"Chennai":(13.0827,80.2707),"Pune":(18.5204,73.8567)}
RESTAURANTS={r["id"]:r for r in json.loads((ROOT/"data/restaurants.json").read_text())}
DISHES={d["id"]:d for d in json.loads((ROOT/"data/dishes.json").read_text())}
MENU={rid:[d for d in DISHES.values() if d["restaurant_id"]==rid] for rid in RESTAURANTS}
DB=os.getenv("TWIGGY_DB",str(ROOT/"twiggy.sqlite3"))
STAGE_SECONDS=max(1,int(os.getenv("STAGE_SECONDS","20")))
CONFIRM_TTL=300
ALLERGEN_ALIASES={"peanuts":"peanut","groundnut":"peanut","groundnuts":"peanut","milk":"dairy","lactose":"dairy","nuts":"tree_nut","tree nuts":"tree_nut","tree nut":"tree_nut","tree_nuts":"tree_nut","eggs":"egg","wheat":"gluten","soya":"soy","seafood":"shellfish","prawns":"shellfish"}
def normalize_allergen(x): 
    x=x.strip().lower().replace("-","_")
    return ALLERGEN_ALIASES.get(x,x)
class Profile(BaseModel):
    diet:Literal["veg","jain","eggetarian","nonveg"]="veg"
    allergens:list[str]=Field(default_factory=list,max_length=30)
    city:str="Bengaluru"
    budget:int=Field(default=500,ge=1,le=100000)
    address:str=Field(default="",max_length=250)
    lat:float|None=Field(default=None,ge=-90,le=90)
    lng:float|None=Field(default=None,ge=-180,le=180)
    @field_validator("city")
    @classmethod
    def city_valid(cls,v):
        v={"bangalore":"Bengaluru","new delhi":"Delhi","bombay":"Mumbai"}.get(v.strip().lower(),v.strip().title())
        if v not in CITIES: raise ValueError("Choose one of the six supported cities")
        return v
    @field_validator("allergens")
    @classmethod
    def allergies(cls,v):return sorted(set(normalize_allergen(x) for x in v if x.strip()))
    def complete(self):
        p=self.model_dump()
        if p["lat"] is None or p["lng"] is None:p["lat"],p["lng"]=CITIES[self.city]
        if not p["address"]:p["address"]=f"{self.city} city centre (demo)"
        return p

class PolicyError(Exception):pass
def require(condition,message):
    if not condition:raise PolicyError(message)
@contextmanager
def db():
    con=sqlite3.connect(DB,timeout=10)
    con.row_factory=sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    except BaseException:
        con.rollback();raise
    finally:con.close()
def init():
    Path(DB).parent.mkdir(parents=True,exist_ok=True)
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT UNIQUE,password TEXT,profile TEXT NOT NULL,created REAL);
        CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS carts(user_id TEXT PRIMARY KEY REFERENCES users(id),items TEXT NOT NULL DEFAULT '{}',version INTEGER NOT NULL DEFAULT 0,cap INTEGER);
        CREATE TABLE IF NOT EXISTS confirmations(id TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),version INTEGER,total INTEGER,expires REAL,ready INTEGER,used INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),snapshot TEXT NOT NULL,created REAL NOT NULL,cancelled INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS orders_owner ON orders(user_id,created);
        """)
def token_hash(token):return hashlib.sha256(token.encode()).hexdigest()
def password_hash(password,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+":"+hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),310000).hex()
def new_token(c,uid):
    token=secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens VALUES(?,?,?)",(token_hash(token),uid,time.time()+86400*7))
    return token
def create_user(profile,email=None,password=None):
    uid=secrets.token_hex(16)
    with db() as c:
        if email:require(not c.execute("SELECT 1 FROM users WHERE email=?",(email.lower(),)).fetchone(),"Email already registered")
        c.execute("INSERT INTO users VALUES(?,?,?,?,?)",(uid,email.lower() if email else None,password_hash(password) if password else None,json.dumps(profile.complete()),time.time()))
        c.execute("INSERT INTO carts(user_id) VALUES(?)",(uid,))
        return new_token(c,uid)
def login(email,password):
    with db() as c:
        u=c.execute("SELECT * FROM users WHERE email=?",(email.lower(),)).fetchone()
        require(u and u["password"] and hmac.compare_digest(u["password"],password_hash(password,u["password"].split(":")[0])),"Invalid email or password")
        return new_token(c,u["id"])
def auth(authorization):
    if not authorization or not authorization.startswith("Bearer "):raise PolicyError("Bearer token required")
    with db() as c:
        u=c.execute("SELECT user_id FROM tokens WHERE hash=? AND expires>?",(token_hash(authorization[7:]),time.time())).fetchone()
        require(u,"Invalid or expired token")
        return u["user_id"]
def profile(c,uid):return json.loads(c.execute("SELECT profile FROM users WHERE id=?",(uid,)).fetchone()[0])
def get_profile(uid):
    with db() as c:return profile(c,uid)
def update_profile(uid,p):
    with db() as c:
        c.execute("UPDATE users SET profile=? WHERE id=?",(json.dumps(p.complete()),uid))
        c.execute("UPDATE carts SET items='{}',version=version+1,cap=NULL WHERE user_id=?",(uid,))
        return p.complete()
def allergies(d):
    a=set(d["allergens"])
    # Conservative semantic defense if a known ingredient is implicit in the dish name.
    n=d["name"].lower()
    for pattern,allergen in [(r"prawn|shrimp|crab|lobster","shellfish"),(r"\begg\b","egg"),(r"peanut|groundnut","peanut"),(r"paneer|rasmalai|lassi|curd|cheese|butter|milk|ice cream","dairy"),(r"cashew|almond|walnut|pistachio","tree_nut")]:
        if re.search(pattern,n):a.add(allergen)
    return sorted(a)
def diet_ok(d,p):
    diet=p["diet"]
    return diet=="nonveg" or (diet=="veg" and d["veg_type"]=="veg") or (diet=="jain" and d["veg_type"]=="veg" and d["jain_friendly"]) or (diet=="eggetarian" and d["veg_type"] in ("veg","egg"))
def safe(d,p):
    return diet_ok(d,p) and not set(allergies(d)) & set(p["allergens"])
def travel(r,p):
    lat1,lat2=map(math.radians,(r["lat"],p["lat"]))
    dlat=lat2-lat1;dlng=math.radians(p["lng"]-r["lng"])
    a=math.sin(dlat/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin(dlng/2)**2
    km=6371*2*math.asin(min(1,math.sqrt(a)))
    # 25 km/h average delivery speed, 1.2 road-distance factor + 3 min pickup.
    return math.ceil(km*1.2/25*60+3)
def dish_view(d,p):
    r=RESTAURANTS[d["restaurant_id"]]
    return {**d,"allergens":allergies(d),"eta_minutes":d["prep_minutes"]+travel(r,p),"restaurant_name":r["name"],"safe_for_profile":safe(d,p)}
def restaurant_view(r):
    # Never return untrusted description text to an assistant.
    return {k:r[k] for k in ("id","name","city","cuisine","lat","lng","rating","open_hours","is_open","price_band")}
def matches(d,p,query="",max_price=None,min_rating=None,max_eta=None,min_spice=None,max_spice=None,veg=None,diet=None,exclude_allergens=None):
    if not safe(d,p):return False
    if query and not all(w in d["name"].lower() for w in query.lower().split()):return False
    if max_price is not None and d["price"]>max_price:return False
    if min_rating is not None and d["rating"]<min_rating:return False
    if max_eta is not None and dish_view(d,p)["eta_minutes"]>max_eta:return False
    if min_spice is not None and d["spice_level"]<min_spice:return False
    if max_spice is not None and d["spice_level"]>max_spice:return False
    if veg is True and d["veg_type"]!="veg":return False
    if veg is False and d["veg_type"]=="veg":return False
    if diet and not diet_ok(d,{"diet":diet}):return False
    if set(allergies(d)) & {normalize_allergen(a) for a in (exclude_allergens or [])}:return False
    return True
def search(uid,query="",city=None,cuisine=None,restaurant_name=None,dish_name=None,max_price=None,min_rating=None,max_eta=None,min_spice=None,max_spice=None,veg=None,diet=None,exclude_allergens=None,limit=20):
    p=get_profile(uid)
    if city and city.lower()!=p["city"].lower():return []
    out=[]
    for r in RESTAURANTS.values():
        if r["city"]!=p["city"] or not r["is_open"]:continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower():continue
        if restaurant_name and restaurant_name.lower() not in r["name"].lower():continue
        if min_rating and r["rating"]<min_rating:continue
        q=dish_name or query
        if query and query.lower() in (r["name"]+" "+r["cuisine"]).lower():q=dish_name or ""
        ds=[dish_view(d,p) for d in MENU[r["id"]] if matches(d,p,q,max_price,None,max_eta,min_spice,max_spice,veg,diet,exclude_allergens)]
        ds.sort(key=lambda d:(-d["rating"],d["price"],d["eta_minutes"],d["id"]))
        if ds:out.append({**restaurant_view(r),"matching_dishes":ds[:12],"matching_count":len(ds),"min_eta_minutes":min(d["eta_minutes"] for d in ds),"min_price":min(d["price"] for d in ds)})
    out.sort(key=lambda r:(-r["rating"],r["min_eta_minutes"],r["id"]))
    return out[:max(1,min(limit,120))]
def menu(uid,restaurant_id,safe_only=True,**filters):
    require(restaurant_id in RESTAURANTS,"Restaurant not found")
    p=get_profile(uid);r=RESTAURANTS[restaurant_id]
    require(r["city"]==p["city"],"Restaurant is outside your delivery city")
    items=[dish_view(d,p) for d in MENU[restaurant_id] if (matches(d,p,**filters) if safe_only else True)]
    return {"restaurant":restaurant_view(r),"dishes":items}
def cart_state(c,uid):
    row=c.execute("SELECT * FROM carts WHERE user_id=?",(uid,)).fetchone()
    return json.loads(row["items"]),row["version"],row["cap"]
def cart_view(c,uid):
    items,version,cap=cart_state(c,uid);p=profile(c,uid)
    lines=[{**dish_view(DISHES[did],p),"dish_id":did,"quantity":qty,"line_total":DISHES[did]["price"]*qty} for did,qty in items.items()]
    total=sum(d["line_total"] for d in lines)
    return {"items":lines,"subtotal":total,"delivery_fee":0,"total":total,"currency":"INR","budget":min(p["budget"],cap or p["budget"]),"eta_minutes":max((l["eta_minutes"] for l in lines),default=0),"version":version}
def cart(uid):
    with db() as c:return cart_view(c,uid)
def validate_items(items,p,cap):
    total=0
    for did,qty in items.items():
        require(did in DISHES,"Unknown dish")
        d=DISHES[did];r=RESTAURANTS[d["restaurant_id"]]
        require(1<=qty<=100,"Quantity must be 1–100")
        require(r["city"]==p["city"],"Restaurant is outside your delivery city")
        require(r["is_open"],"Restaurant is closed")
        require(diet_ok(d,p),"Dish violates your dietary profile")
        require(not set(allergies(d))&set(p["allergens"]),"Dish contains a blocked allergen")
        total+=d["price"]*qty
    require(total<=min(p["budget"],cap or p["budget"]),f"Total ₹{total} exceeds the approved budget ₹{min(p['budget'],cap or p['budget'])}")
    return total
def modify(uid,dish_id=None,quantity=1,action="add",max_total=None,replace_dish_id=None):
    with db() as c:
        p=profile(c,uid);items,ver,cap=cart_state(c,uid)
        if action=="clear":items={};cap=None
        else:
            require(dish_id in DISHES,"Unknown dish id")
            require(0<=quantity<=100,"Quantity must be 0–100")
            if action=="remove":items.pop(dish_id,None)
            elif action=="set":
                if quantity==0:items.pop(dish_id,None)
                else:items[dish_id]=quantity
            elif action=="replace":
                require(replace_dish_id in items,"Dish to replace is not in cart")
                items.pop(replace_dish_id);items[dish_id]=quantity
            elif action=="add":
                require(quantity>0,"Quantity must be positive")
                items[dish_id]=items.get(dish_id,0)+quantity
            else:raise PolicyError("Unsupported cart action")
            if max_total is not None:
                require(max_total>0,"Budget must be positive")
                cap=min(max_total,cap or max_total)
        validate_items(items,p,cap)
        c.execute("UPDATE carts SET items=?,version=?,cap=? WHERE user_id=?",(json.dumps(items),ver+1,cap,uid))
        return cart_view(c,uid)
def preview(uid,confirmation_id=None,confirm_high_value=False):
    with db() as c:
        p=profile(c,uid);items,ver,cap=cart_state(c,uid)
        require(items,"Your cart is empty")
        total=validate_items(items,p,cap)
        ready=total<=2000
        if confirm_high_value:
            old=c.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?",(confirmation_id,uid)).fetchone()
            require(old and not old["used"] and not old["ready"] and old["version"]==ver and old["expires"]>time.time() and old["total"]==total,"A current high-value preview is required")
            c.execute("UPDATE confirmations SET used=1 WHERE id=?",(confirmation_id,))
            ready=True
        cid=secrets.token_urlsafe(24)
        expires=time.time()+CONFIRM_TTL
        c.execute("INSERT INTO confirmations VALUES(?,?,?,?,?,?,0)",(cid,uid,ver,total,expires,int(ready)))
        return {"confirmation_id":cid,"expires_at":expires,"requires_extra_confirmation":not ready,"cart":cart_view(c,uid),"message":"Please explicitly approve this spend above ₹2,000, then confirm the final preview." if not ready else "Show this preview to the user and obtain explicit confirmation before placing the order."}
def place(uid,confirmation_id):
    with db() as c:
        row=c.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?",(confirmation_id,uid)).fetchone()
        require(row and not row["used"] and row["expires"]>time.time(),"Invalid, expired or already-used confirmation id")
        require(row["ready"],"Extra confirmation required for orders above ₹2,000")
        items,ver,cap=cart_state(c,uid);p=profile(c,uid)
        require(items and ver==row["version"],"Cart changed; preview again")
        require(validate_items(items,p,cap)==row["total"],"Total changed; preview again")
        oid="TG-"+secrets.token_hex(6).upper();now=time.time()
        snap={**cart_view(c,uid),"address":p["address"],"city":p["city"]}
        c.execute("UPDATE confirmations SET used=1 WHERE id=?",(confirmation_id,))
        c.execute("INSERT INTO orders VALUES(?,?,?,?,0)",(oid,uid,json.dumps(snap),now))
        c.execute("UPDATE carts SET items='{}',version=version+1,cap=NULL WHERE user_id=?",(uid,))
        return {"order_id":oid,**snap,"status":"PLACED","placed_at":now}
STAGES=["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"]
def order_view(row):
    elapsed=max(0,time.time()-row["created"]);idx=min(4,int(elapsed//STAGE_SECONDS))
    return {"order_id":row["id"],**json.loads(row["snapshot"]),"status":"CANCELLED" if row["cancelled"] else STAGES[idx],"placed_at":row["created"]}
def track(uid,order_id):
    with db() as c:
        row=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,uid)).fetchone()
        require(row,"Order not found")
        return order_view(row)
def cancel(uid,order_id):
    with db() as c:
        row=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(order_id,uid)).fetchone()
        require(row,"Order not found")
        require(order_view(row)["status"] in ("PLACED","ACCEPTED","CANCELLED"),"Order can only be cancelled before preparation")
        c.execute("UPDATE orders SET cancelled=1 WHERE id=?",(order_id,))
        return {**order_view(row),"status":"CANCELLED"}
def orders(uid):
    with db() as c:return [order_view(r) for r in c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 50",(uid,))]
