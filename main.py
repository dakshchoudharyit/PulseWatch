import asyncio
import hmac
import logging
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response, Header, HTTPException, Depends
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from auth import hash_password, verify_password, new_token, token_hash
from monitor import probe, validate_url, DEFAULT_HOSTS
from mailer import configured, send_email

ROOT = Path(__file__).resolve().parent
DB = Path(os.getenv("DB_PATH", str(ROOT / "pulsewatch_v2.db")))
COOKIE = "pulsewatch_session"
SESSION_TTL = 7 * 86400
locks = {}
rate_lock = threading.Lock()
rates = defaultdict(deque)
log = logging.getLogger("pulsewatch")
DUMMY_HASH = hash_password("dummy-password-not-used")

@contextmanager
def database():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def initialize():
    with database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0,
            verification_hash TEXT, verification_expires INTEGER,
            last_verification INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS monitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL, url TEXT NOT NULL, interval_seconds INTEGER NOT NULL,
            alerts_enabled INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL, UNIQUE(owner_id, url)
        );
        CREATE TABLE IF NOT EXISTS checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
            checked_at INTEGER NOT NULL, ok INTEGER NOT NULL, status_code INTEGER,
            latency_ms INTEGER NOT NULL, error TEXT
        );
        CREATE INDEX IF NOT EXISTS check_monitor_id ON checks(monitor_id,id DESC);
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
            kind TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL,
            created_at INTEGER NOT NULL, detail TEXT
        );
        CREATE INDEX IF NOT EXISTS alert_queue ON alerts(status,next_attempt);
        """)

def now():
    return int(time.time())

def production():
    return os.getenv("APP_ENV", "").lower() == "production"

def registration_open():
    return (not production() or bool(os.getenv("REGISTRATION_KEY"))) and os.getenv("ALLOW_REGISTRATION", "true").lower() == "true"

def rate_limit(key, maximum, window):
    timestamp = time.monotonic()
    with rate_lock:
        if len(rates) > 4096:
            for k in list(rates):
                if not rates[k] or timestamp - rates[k][-1] > 3600:
                    rates.pop(k, None)
            if len(rates) > 4096 and key not in rates:
                raise HTTPException(429, "Server is busy. Try again later.")
        history = rates[key]
        while history and timestamp - history[0] >= window:
            history.popleft()
        if len(history) >= maximum:
            raise HTTPException(429, "Too many requests. Try again later.")
        history.append(timestamp)

def source(request):
    return request.client.host if request.client else "unknown"

def csrf(x_pulsewatch_request: str = Header(default="")):
    # Custom header cannot be sent by a cross-origin HTML form; CORS is not enabled.
    if x_pulsewatch_request != "1":
        raise HTTPException(403, "Missing request header.")

def require_user(request: Request):
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 128:
        raise HTTPException(401, "Sign in to continue.")
    with database() as db:
        user = db.execute("""SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id
                       WHERE s.token_hash=? AND s.expires>?""", (token_hash(token), now())).fetchone()
    if not user:
        raise HTTPException(401, "Session expired. Sign in again.")
    return dict(user)

def public_user(user):
    return {"id":user["id"], "email":user["email"], "verified":bool(user["verified"]), "smtp_configured":configured()}

def start_session(response, uid):
    token = new_token()
    with database() as db:
        db.execute("DELETE FROM sessions WHERE expires<=?", (now(),))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (token_hash(token), uid, now()+SESSION_TTL))
    response.set_cookie(COOKIE, token, max_age=SESSION_TTL, httponly=True, secure=production(), samesite="strict", path="/")

class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    registration_key: str = Field(default="", max_length=256)

class Verification(BaseModel):
    token: str = Field(min_length=1, max_length=128)

class MonitorInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2048)
    interval_seconds: int = Field(default=60, ge=60, le=3600)
    alerts_enabled: bool = True

def normalize_email(value):
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", value):
        raise HTTPException(400, "Enter a valid email address.")
    return value

def owned(db, mid, uid):
    row = db.execute("SELECT * FROM monitors WHERE id=? AND owner_id=?", (mid,uid)).fetchone()
    if not row:
        raise HTTPException(404, "Monitor not found.")
    return row

def validated(data):
    if not data.name.strip():
        raise HTTPException(400, "Enter a monitor name.")
    try:
        validate_url(data.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

def record_alert(db, item, previous, result, timestamp):
    if previous is None and result["ok"]:
        return
    if previous is not None and bool(previous["ok"]) == bool(result["ok"]):
        return
    kind = "recovery" if result["ok"] else "outage"
    message = f"{item['name']} is {'operational again' if result['ok'] else 'offline'}."
    user = db.execute("SELECT verified FROM users WHERE id=?", (item["owner_id"],)).fetchone()
    status, detail = "queued", None
    if not item["alerts_enabled"]:
        status, detail = "skipped", "Email alerts disabled"
    elif not user["verified"]:
        status, detail = "skipped", "Email address not verified"
    elif not configured():
        status, detail = "skipped", "SMTP is not configured"
    elif db.execute("""SELECT COUNT(*) FROM alerts a JOIN monitors m ON a.monitor_id=m.id
          WHERE m.owner_id=? AND a.created_at>=? AND a.status!='skipped'""",
          (item["owner_id"], timestamp-3600)).fetchone()[0] >= 10:
        status, detail = "skipped", "Hourly email limit reached"
    db.execute("INSERT INTO alerts(monitor_id,kind,message,status,next_attempt,created_at,detail) VALUES(?,?,?,?,?,?,?)",
               (item["id"],kind,message,status,timestamp,timestamp,detail))
    db.execute("DELETE FROM alerts WHERE monitor_id=? AND status!='queued' AND id NOT IN (SELECT id FROM alerts WHERE monitor_id=? ORDER BY id DESC LIMIT 100)",(item["id"],item["id"]))

async def run_check(mid, scheduled=False, uid=None):
    lock = locks.setdefault(mid, asyncio.Lock())
    if lock.locked():
        if scheduled:
            return None
        raise HTTPException(409, "Check already running.")
    async with lock:
        with database() as db:
            item = db.execute("SELECT * FROM monitors WHERE id=?", (mid,)).fetchone()
            previous = db.execute("SELECT * FROM checks WHERE monitor_id=? ORDER BY id DESC LIMIT 1", (mid,)).fetchone()
        if item is None or (uid is not None and item["owner_id"] != uid):
            if scheduled:
                return None
            raise HTTPException(404, "Monitor not found.")
        if previous and now() - previous["checked_at"] < (item["interval_seconds"] if scheduled else 15):
            if scheduled:
                return None
            raise HTTPException(429, "Wait at least 15 seconds between checks.")
        result = await asyncio.to_thread(probe, item["url"])
        timestamp = now()
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM monitors WHERE id=?", (mid,)).fetchone()
            if not current or current["revision"] != item["revision"]:
                if scheduled:
                    return None
                raise HTTPException(409, "Monitor changed during the check. Retry.")
            db.execute("INSERT INTO checks(monitor_id,checked_at,ok,status_code,latency_ms,error) VALUES(?,?,?,?,?,?)",
                       (mid,timestamp,result["ok"],result["status_code"],result["latency_ms"],result["error"]))
            record_alert(db,current,previous,result,timestamp)
            db.execute("DELETE FROM checks WHERE monitor_id=? AND id NOT IN (SELECT id FROM checks WHERE monitor_id=? ORDER BY id DESC LIMIT 500)", (mid,mid))
        return dict(result, checked_at=timestamp)

async def scheduler():
    while True:
        try:
            with database() as db:
                due = db.execute("""SELECT m.id FROM monitors m LEFT JOIN checks c ON c.monitor_id=m.id
                        GROUP BY m.id HAVING MAX(c.checked_at) IS NULL OR ?-MAX(c.checked_at)>=m.interval_seconds
                        ORDER BY MAX(c.checked_at)""",(now(),)).fetchall()
            for i in range(0,len(due),5):
                results = await asyncio.gather(*(run_check(row["id"],True) for row in due[i:i+5]),return_exceptions=True)
                for result in results:
                    if isinstance(result,Exception):
                        log.error("Scheduled check failed: %s", type(result).__name__)
        except Exception:
            log.exception("Scheduler error")
        await asyncio.sleep(5)

async def deliver_alerts_once():
    with database() as db:
        queue = db.execute("""SELECT a.*,m.name,m.url,m.alerts_enabled,u.email,u.verified
            FROM alerts a JOIN monitors m ON m.id=a.monitor_id JOIN users u ON u.id=m.owner_id
            WHERE a.status='queued' AND a.next_attempt<=? ORDER BY a.id LIMIT 5""",(now(),)).fetchall()
    for alert in queue:
        status, detail, retry = "sent", None, now()
        attempts = alert["attempts"]+1
        if not configured() or not alert["alerts_enabled"] or not alert["verified"]:
            status, detail = "skipped", "Email unavailable or disabled"
        else:
            try:
                await asyncio.to_thread(send_email, alert["email"], "PulseWatch: "+alert["kind"].capitalize(),
                    alert["message"]+"\nEndpoint: "+alert["url"]+"\n")
            except Exception as exc:
                status = "failed" if attempts >= 3 else "queued"
                detail = "SMTP delivery error ("+type(exc).__name__+")"
                retry = now()+60*2**(attempts-1)
        with database() as db:
            db.execute("UPDATE alerts SET status=?,detail=?,attempts=?,next_attempt=? WHERE id=?",
                       (status,detail,attempts,retry,alert["id"]))

async def alert_worker():
    while True:
        try:
            await deliver_alerts_once()
        except Exception:
            log.exception("Alert worker error")
        await asyncio.sleep(5)

@asynccontextmanager
async def lifespan(app):
    initialize()
    tasks = [asyncio.create_task(scheduler()),asyncio.create_task(alert_worker())]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)

app = FastAPI(title="PulseWatch API",version="2.0.0",lifespan=lifespan)

@app.middleware("http")
async def response_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/api/health")
def health():
    return {"status":"ok"}

@app.get("/api/config")
def config():
    return {"registration_open":registration_open(),"invite_required":bool(os.getenv("REGISTRATION_KEY"))}

@app.get("/api/auth/me")
def me(user=Depends(require_user)):
    return public_user(user)

@app.post("/api/auth/register",status_code=201,dependencies=[Depends(csrf)])
def register(data: Credentials, request: Request, response: Response):
    rate_limit(("register",source(request)),5,3600)
    if not registration_open():
        raise HTTPException(403,"Registration is closed.")
    invite = os.getenv("REGISTRATION_KEY","")
    if invite and not hmac.compare_digest(invite.encode(),data.registration_key.encode()):
        raise HTTPException(403,"Invalid registration key.")
    email=normalize_email(data.email)
    password_hash=hash_password(data.password)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0]>=100:
            raise HTTPException(403,"Account limit reached.")
        try:
            cursor=db.execute("INSERT INTO users(email,password_hash,created_at) VALUES(?,?,?)",(email,password_hash,now()))
        except sqlite3.IntegrityError:
            raise HTTPException(409,"An account with that email already exists.")
        uid=cursor.lastrowid
    start_session(response,uid)
    return {"id":uid,"email":email,"verified":False,"smtp_configured":configured()}

@app.post("/api/auth/login",dependencies=[Depends(csrf)])
def login(data: Credentials, request: Request, response: Response):
    email=normalize_email(data.email)
    rate_limit(("login-ip",source(request)),30,300)
    rate_limit(("login-email",email),10,300)
    with database() as db:
        user=db.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
    valid=verify_password(data.password,user["password_hash"] if user else DUMMY_HASH)
    if not user or not valid:
        raise HTTPException(401,"Incorrect email or password.")
    old=request.cookies.get(COOKIE,"")
    if old:
        with database() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?",(token_hash(old),))
    start_session(response,user["id"])
    return public_user(user)

@app.post("/api/auth/logout",dependencies=[Depends(csrf)])
def logout(request:Request,response:Response):
    token=request.cookies.get(COOKIE,"")
    if token:
        with database() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?",(token_hash(token),))
    response.delete_cookie(COOKIE,path="/",secure=production(),httponly=True,samesite="strict")
    return {"ok":True}

@app.post("/api/auth/send-verification",dependencies=[Depends(csrf)])
def send_verification(user=Depends(require_user)):
    if not configured():
        raise HTTPException(503,"SMTP is not configured.")
    if user["verified"]:
        return {"verified":True}
    rate_limit(("verify-send",user["id"]),3,3600)
    token=new_token()
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        latest=db.execute("SELECT last_verification FROM users WHERE id=?",(user["id"],)).fetchone()
        if now()-latest["last_verification"]<60:
            raise HTTPException(429,"Wait one minute before resending.")
        db.execute("UPDATE users SET verification_hash=?,verification_expires=?,last_verification=? WHERE id=?",
                   (token_hash(token),now()+900,now(),user["id"]))
    try:
        send_email(user["email"],"Verify your PulseWatch email",
                   "Paste this verification code into PulseWatch within 15 minutes:\n\n"+token)
    except Exception:
        raise HTTPException(503,"Unable to deliver verification email. Check SMTP settings.")
    return {"sent":True}

@app.post("/api/auth/verify",dependencies=[Depends(csrf)])
def verify(data: Verification,user=Depends(require_user)):
    rate_limit(("verify",user["id"]),10,900)
    with database() as db:
        updated=db.execute("""UPDATE users SET verified=1,verification_hash=NULL,verification_expires=NULL
          WHERE id=? AND verification_hash=? AND verification_expires>?""",(user["id"],token_hash(data.token.strip()),now())).rowcount
        if not updated:
            raise HTTPException(400,"Verification code is incorrect or expired.")
    return {"verified":True}

@app.get("/api/monitors")
def list_monitors(user=Depends(require_user)):
    with database() as db:
        monitors=db.execute("SELECT * FROM monitors WHERE owner_id=? ORDER BY id DESC",(user["id"],)).fetchall()
        response=[]
        for m in monitors:
            checks=[dict(c) for c in db.execute("SELECT * FROM checks WHERE monitor_id=? ORDER BY id DESC",(m["id"],))]
            successful=[c["latency_ms"] for c in checks if c["ok"]]
            response.append(dict(m,latest=checks[0] if checks else None,check_count=len(checks),
                uptime=round(len(successful)/len(checks)*100,2) if checks else None,
                avg_latency=round(sum(successful)/len(successful)) if successful else None,history=list(reversed(checks[:48]))))
        return response

@app.post("/api/monitors",status_code=201,dependencies=[Depends(csrf)])
def create_monitor(data:MonitorInput,user=Depends(require_user)):
    validated(data)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT COUNT(*) FROM monitors WHERE owner_id=?",(user["id"],)).fetchone()[0]>=10 or db.execute("SELECT COUNT(*) FROM monitors").fetchone()[0]>=50:
            raise HTTPException(400,"Monitor limit reached.")
        try:
            cursor=db.execute("INSERT INTO monitors(owner_id,name,url,interval_seconds,alerts_enabled,created_at) VALUES(?,?,?,?,?,?)",
                              (user["id"],data.name.strip(),data.url,data.interval_seconds,data.alerts_enabled,now()))
        except sqlite3.IntegrityError:
            raise HTTPException(409,"This URL is already monitored.")
        return {"id":cursor.lastrowid}

@app.put("/api/monitors/{mid}",dependencies=[Depends(csrf)])
def edit_monitor(mid:int,data:MonitorInput,user=Depends(require_user)):
    validated(data)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        old=owned(db,mid,user["id"])
        changed=data.url!=old["url"]
        try:
            db.execute("UPDATE monitors SET name=?,url=?,interval_seconds=?,alerts_enabled=?,revision=revision+? WHERE id=?",
                       (data.name.strip(),data.url,data.interval_seconds,data.alerts_enabled,int(changed),mid))
        except sqlite3.IntegrityError:
            raise HTTPException(409,"This URL is already monitored.")
        if changed:
            db.execute("DELETE FROM checks WHERE monitor_id=?",(mid,))
            db.execute("DELETE FROM alerts WHERE monitor_id=?",(mid,))
        return {"id":mid,"history_reset":changed}

@app.post("/api/monitors/{mid}/check",dependencies=[Depends(csrf)])
async def manual_check(mid:int,user=Depends(require_user)):
    with database() as db:
        owned(db,mid,user["id"])
    return await run_check(mid,uid=user["id"])

@app.delete("/api/monitors/{mid}",dependencies=[Depends(csrf)])
def delete_monitor(mid:int,user=Depends(require_user)):
    with database() as db:
        if not db.execute("DELETE FROM monitors WHERE id=? AND owner_id=?",(mid,user["id"])).rowcount:
            raise HTTPException(404,"Monitor not found.")
    return {"deleted":True}

@app.get("/api/alerts")
def alerts(user=Depends(require_user)):
    with database() as db:
        return [dict(row) for row in db.execute("""SELECT a.*,m.name FROM alerts a JOIN monitors m ON a.monitor_id=m.id
            WHERE m.owner_id=? ORDER BY a.id DESC LIMIT 100""",(user["id"],))]

@app.get("/api/allowed-hosts")
def allowed_hosts(user=Depends(require_user)):
    return {"hosts":sorted({h.strip() for h in os.getenv("ALLOWED_HOSTS",DEFAULT_HOSTS).split(",") if h.strip()})}

app.mount("/",StaticFiles(directory=ROOT/"static",html=True),name="dashboard")
