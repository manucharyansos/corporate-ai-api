import os, sqlite3, secrets, hashlib, time, getpass
from datetime import date
from pathlib import Path
from contextlib import closing
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

app = FastAPI()
def db():
    c = sqlite3.connect(os.getenv("DB","team.db"), isolation_level=None)
    c.row_factory = sqlite3.Row
    return c

with closing(db()) as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT UNIQUE,pw TEXT,admin INTEGER);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid INTEGER,expires INTEGER);
    CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY,title TEXT,uid INTEGER,due TEXT,done INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,uid INTEGER,provider TEXT,q TEXT,a TEXT);
    """)

def digest(p,s):
    return s+hashlib.scrypt(p.encode(),salt=s.encode(),n=32768,r=8,p=1,maxmem=67108864).hex()

class Login(BaseModel):
    name: str = Field(min_length=1,max_length=60)
    password: str = Field(min_length=12,max_length=256)

def add(c,x,admin=0):
    if not x.name.strip():
        raise HTTPException(422)
    try:
        c.execute("INSERT INTO users(name,pw,admin) VALUES(?,?,?)",(x.name.strip(),digest(x.password,secrets.token_hex(16)),admin))
    except sqlite3.IntegrityError:
        raise HTTPException(409)

@app.middleware("http")
async def guard(req:Request,next):
    if req.method!="GET" and req.headers.get("x-team")!="1":
        return JSONResponse({},403)
    res=await next(req)
    res.headers["Cache-Control"]="no-store"
    return res

@app.post("/api/login")
def login(x:Login):
    with closing(db()) as c:
        u=c.execute("SELECT * FROM users WHERE name=?",(x.name.strip(),)).fetchone()
        pw=u["pw"] if u else "0"*160
        if not secrets.compare_digest(digest(x.password,pw[:32]),pw) or not u:
            raise HTTPException(401)
        t=secrets.token_urlsafe(32)
        c.execute("DELETE FROM sessions WHERE expires<?",(time.time(),))
        c.execute("INSERT INTO sessions VALUES(?,?,?)",(t,u["id"],time.time()+28800))
        r=JSONResponse({})
        r.set_cookie("sid",t,httponly=True,samesite="strict",secure=os.getenv("HTTPS")=="1",max_age=28800)
        return r

def user(c,r,admin=False):
    u=c.execute("SELECT id,name,admin FROM users JOIN sessions ON uid=id WHERE token=? AND expires>?",(r.cookies.get("sid"),time.time())).fetchone()
    if not u: raise HTTPException(401)
    if admin and not u["admin"]: raise HTTPException(403)
    return dict(u)

@app.post("/api/logout")
def logout(r:Request):
    with closing(db()) as c:
        c.execute("DELETE FROM sessions WHERE token=?",(r.cookies.get("sid"),))
    res=JSONResponse({})
    res.delete_cookie("sid")
    return res

@app.post("/api/users")
def create(x:Login,r:Request):
    with closing(db()) as c:
        user(c,r,True)
        add(c,x)

providers={"OpenAI":"OPENAI","Claude":"ANTHROPIC"}
def enabled(p):
    return all(os.getenv(providers[p]+k) for k in ("_API_KEY","_MODEL"))

@app.get("/api/state")
def state(r:Request):
    with closing(db()) as c:
        u=user(c,r)
        def rows(query,*args): return list(map(dict,c.execute(query,args)))
        return dict(me=u,people=rows("SELECT id,name FROM users WHERE id=? OR ?",u["id"],u["admin"]),
            tasks=rows("SELECT * FROM tasks WHERE uid=? OR ? ORDER BY done,due,id DESC",u["id"],u["admin"]),
            history=rows("SELECT provider,q,a FROM messages WHERE uid=? ORDER BY id DESC LIMIT 20",u["id"]),
            models=[p for p in providers if enabled(p)])

class Task(BaseModel):
    title:str=Field(min_length=1,max_length=300)
    uid:int
    due:date

@app.post("/api/tasks")
def task(x:Task,r:Request):
    with closing(db()) as c:
        u=user(c,r)
        if not u["admin"] and x.uid!=u["id"]: raise HTTPException(403)
        if not x.title.strip() or not c.execute("SELECT id FROM users WHERE id=?",(x.uid,)).fetchone(): raise HTTPException(422)
        c.execute("INSERT INTO tasks(title,uid,due) VALUES(?,?,?)",(x.title.strip(),x.uid,x.due.isoformat()))

@app.post("/api/tasks/{tid}/{done}")
def change(tid:int,done:bool,r:Request):
    with closing(db()) as c:
        u=user(c,r)
        if not c.execute("UPDATE tasks SET done=? WHERE id=? AND (uid=? OR ?)",(done,tid,u["id"],u["admin"])).rowcount: raise HTTPException(404)

class Prompt(BaseModel):
    provider:str
    text:str=Field(min_length=1,max_length=6000)

@app.post("/api/ask")
def ask(x:Prompt,r:Request):
    with closing(db()) as c: u=user(c,r)
    p=x.provider
    if p not in providers or not enabled(p): raise HTTPException(503)
    key=os.environ[providers[p]+"_API_KEY"]
    body=dict(model=os.environ[providers[p]+"_MODEL"],messages=[dict(role="user",content=x.text)])
    try:
        if p=="OpenAI":
            resp=httpx.post("https://api.openai.com/v1/chat/completions",headers={"Authorization":"Bearer "+key},json=dict(**body,max_completion_tokens=2048),timeout=60)
            a=resp.raise_for_status().json()["choices"][0]["message"]["content"]
        else:
            resp=httpx.post("https://api.anthropic.com/v1/messages",headers={"x-api-key":key,"anthropic-version":"2023-06-01"},json=dict(**body,max_tokens=2048),timeout=60)
            a="".join(b["text"] for b in resp.raise_for_status().json()["content"] if b["type"]=="text")
        if not a: raise ValueError()
    except (httpx.HTTPError,KeyError,IndexError,TypeError,ValueError):
        raise HTTPException(502)
    with closing(db()) as c:
        c.execute("INSERT INTO messages(uid,provider,q,a) VALUES(?,?,?,?)",(u["id"],p,x.text,a))

web=Path(os.getenv("WEB","../corporate-ai-web/dist"))
if web.is_dir(): app.mount("/",StaticFiles(directory=web,html=True))

if __name__=="__main__":
    with closing(db()) as c:
        if c.execute("SELECT 1 FROM users").fetchone(): raise SystemExit("Already initialized")
        add(c,Login(name=input("Admin name: "),password=getpass.getpass("Password (12+): ")),1)
