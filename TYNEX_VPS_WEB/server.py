#!/usr/bin/env python3
"""
TYNEX VPS CREATOR — ওয়েবসাইট ভার্সন (একসাথে অনেকে ব্যবহার করতে পারবে)
চালাতে:  python server.py          (শুধু Python লাগে, কোনো লাইব্রেরি না)
হোস্ট করতে: Railway/Render-এ এই ফোল্ডার ডিপ্লয় দিন (এটাও একটা ওয়েবসাইট)।

নিরাপত্তা:
- প্রতিটা ভিজিটরের session আলাদা; কারো টোকেন বা লগ অন্য কারো কাছে যায় না।
- কোনো টোকেন ডিস্কে সেভ হয় না; কাজ শেষ হলে মেমোরি থেকেও মুছে যায়।
- কোনো অ্যানালিটিক্স বা থার্ড-পার্টি ট্র্যাকার নেই; শুধু Railway/Render-এর নিজস্ব API কল হয়।
"""
import hashlib
import hmac
import html
import sqlite3
import io
import json
import os
import re
import secrets
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RAILWAY_API = "https://backboard.railway.com"
RENDER_API = "https://api.render.com/v1"
RENDER_IMAGE = "ghcr.io/tynex-ofc/tynex-vps:latest"   # publish-image.yml যা পাবলিশ করে, সেটার সাথে মিলিয়ে রাখুন
CHANNEL = "https://t.me/TYNEXxTY"
BOT = Path(__file__).resolve().parent / "bot"
PORT = int(os.getenv("PORT", "8000"))

DATA = Path(os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.getenv("DATA_DIR") or "data")
CONF = Path(__file__).resolve().parent / "config.env"
if CONF.exists():
    for line in CONF.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            os.environ.setdefault(*[x.strip() for x in line.split("=", 1)])
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
SITE_URL = os.getenv("SITE_URL", "")
VERIFY_TOKEN = os.getenv("VERIFY_BOT_TOKEN", "").strip()
VERIFY_BOT = ""
SESSION_TTL = 604800          # ৩০ মিনিট পর অকার্যকর session মুছে যাবে
RATE_LIMIT = (5, 600)       # প্রতি IP-তে ১০ মিনিটে সর্বোচ্চ ৫টা ডিপ্লয়ের চেষ্টা
SESSIONS = {}               # sid -> {"created": t, "busy": bool, "log": [...], "touched": t}
HITS = {}                   # ip -> [timestamps]
LOCK = threading.RLock()


def new_session():
    sid = secrets.token_urlsafe(24)
    with LOCK:
        SESSIONS[sid] = {"created": time.time(), "touched": time.time(), "busy": False, "log": [], "done": False,
                         "code": secrets.token_urlsafe(9), "joined": False, "user": None, "bot": "", "name": "", "t0": 0, "t1": 0}
    return sid


def cleanup_loop():
    while True:
        time.sleep(300)
        now = time.time()
        with LOCK:
            for sid in [s for s, v in SESSIONS.items() if now - v["touched"] > (SESSION_TTL if v["user"] else 1800) and not v["busy"]]:
                SESSIONS.pop(sid, None)


def rate_ok(ip, limit=RATE_LIMIT[0]):
    now = time.time()
    with LOCK:
        hits = [t for t in HITS.get(ip, []) if now - t < RATE_LIMIT[1]]
        if len(hits) >= limit:
            HITS[ip] = hits
            return False
        hits.append(now)
        HITS[ip] = hits
        return True


# =============================== API হেল্পার ===============================
def call(url, token, data, ctype):
    req = urllib.request.Request(url, data=data, headers={
        "Authorization": f"Bearer {token}", "Content-Type": ctype, "User-Agent": "TYNEX-VPS-Creator/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"API {e.code}: {e.read().decode(errors='replace')[:300]}")


def gql(token, query, **variables):
    res = call(RAILWAY_API + "/graphql/v2", token, json.dumps({"query": query, "variables": variables}).encode(), "application/json")
    if res.get("errors"):
        raise RuntimeError(res["errors"][0].get("message", "Railway error"))
    return res["data"]


def bundle():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for f in sorted(BOT.iterdir()):
            if f.is_file():
                tar.add(f, arcname=f.name)
    return buf.getvalue()


def step(sid, text):
    with LOCK:
        s = SESSIONS.get(sid)
        if s:
            s["log"].append(text)
            s["touched"] = time.time()


def deploy_railway(sid, token, bot_token, admin):
    step(sid, "Railway টোকেন যাচাই হচ্ছে")
    spaces = gql(token, "query{apiToken{workspaces{id name}}}")["apiToken"]["workspaces"]
    step(sid, "প্রজেক্ট তৈরি হচ্ছে")
    info = {"name": "tynex-vps-" + secrets.token_hex(2)}
    if spaces:
        info["workspaceId"] = spaces[0]["id"]
    project = gql(token, "mutation($i:ProjectCreateInput!){projectCreate(input:$i){id environments{edges{node{id name}}}}}", i=info)["projectCreate"]
    pid, env = project["id"], project["environments"]["edges"][0]["node"]["id"]
    svc = gql(token, "mutation($i:ServiceCreateInput!){serviceCreate(input:$i){id}}",
              i={"projectId": pid, "name": "tynex-bot"})["serviceCreate"]["id"]
    step(sid, "Variables বসানো হচ্ছে")
    gql(token, "mutation($i:VariableCollectionUpsertInput!){variableCollectionUpsert(input:$i)}",
        i={"projectId": pid, "environmentId": env, "serviceId": svc, "skipDeploys": True,
           "variables": {"BOT_TOKEN": bot_token, "OWNER_CHAT_ID": admin, "PORT": "8080", "BOT_NAME": SESSIONS[sid]["name"]}})
    step(sid, "Volume তৈরি হচ্ছে")
    gql(token, "mutation($i:VolumeCreateInput!){volumeCreate(input:$i){id}}",
        i={"projectId": pid, "environmentId": env, "serviceId": svc, "mountPath": "/data"})
    step(sid, "Domain তৈরি হচ্ছে")
    gql(token, "mutation($i:ServiceDomainCreateInput!){serviceDomainCreate(input:$i){domain}}",
        i={"environmentId": env, "serviceId": svc, "targetPort": 8080})
    step(sid, "বটের কোড আপলোড হচ্ছে")
    up = call(f"{RAILWAY_API}/project/{pid}/environment/{env}/up?serviceId={svc}", token, bundle(), "application/gzip")
    step(sid, "Build হচ্ছে")
    last = None
    for _ in range(240):
        status = gql(token, "query($id:String!){deployment(id:$id){status}}", id=up["deploymentId"])["deployment"]["status"]
        if status != last:
            step(sid, "• " + status)
            last = status
        if status == "SUCCESS":
            return step(sid, "সম্পন্ন: হয়ে গেছে! টেলিগ্রামে বটে /start দিন")
        if status in ("FAILED", "CRASHED", "REMOVED", "SKIPPED"):
            raise RuntimeError(f"Deploy {status}. Railway ড্যাশবোর্ডে লগ দেখুন")
        time.sleep(5)
    step(sid, "⏳ Build এখনো চলছে, Railway ড্যাশবোর্ডে দেখুন")


def deploy_render(sid, token, bot_token, admin):
    step(sid, "Render API Key যাচাই হচ্ছে")
    owner = call(RENDER_API + "/owners", token, None, "application/json")[0]["owner"]["id"]
    step(sid, "Service তৈরি হচ্ছে (পাবলিক ইমেজ থেকে, কোনো রিপো অ্যাক্সেস লাগে না)")
    body = {"type": "web_service", "name": "tynex-vps-" + secrets.token_hex(2), "ownerId": owner,
            "image": {"ownerId": owner, "imagePath": RENDER_IMAGE},
            "envVars": [{"key": "BOT_TOKEN", "value": bot_token}, {"key": "OWNER_CHAT_ID", "value": admin}, {"key": "BOT_NAME", "value": SESSIONS[sid]["name"]}],
            "serviceDetails": {"plan": "free", "healthCheckPath": "/health"}}
    res = call(RENDER_API + "/services", token, json.dumps(body).encode(), "application/json")
    url = f"{RENDER_API}/services/{res['service']['id']}/deploys/{res['deployId']}"
    step(sid, "Build হচ্ছে")
    last = None
    for _ in range(240):
        status = call(url, token, None, "application/json")["status"]
        if status != last:
            step(sid, "• " + status)
            last = status
        if status == "live":
            return step(sid, "সম্পন্ন: হয়ে গেছে! টেলিগ্রামে বটে /start দিন")
        if status.endswith("failed") or status in ("canceled", "deactivated"):
            raise RuntimeError(f"Deploy {status}. Render ড্যাশবোর্ডে লগ দেখুন")
        time.sleep(5)
    step(sid, "⏳ Build এখনো চলছে, Render ড্যাশবোর্ডে দেখুন")


def bot_username(bot):
    if not re.fullmatch(r"\d+:[\w-]{30,}", bot):
        return ""
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{bot}/getMe", timeout=20) as r:
            return json.loads(r.read())["result"]["username"]
    except Exception:
        return ""


def check_host(platform, token):
    try:
        if platform == "render":
            call(RENDER_API + "/owners", token, None, "application/json")
        else:
            gql(token, "query{apiToken{workspaces{id}}}")
        return True
    except Exception:
        return False


def job(sid, platform, token, bot_token, admin):
    try:
        (deploy_render if platform == "render" else deploy_railway)(sid, token, bot_token, admin)
    except Exception as e:
        msg = str(e).replace(token, "***").replace(bot_token, "***")
        if "Not Authorized" in msg or "API 401" in msg:
            msg = "টোকেনটি গ্রহণ হয়নি। নতুন Account টোকেন বানান (Workspace: No workspace), Project টোকেন দেবেন না।"
        step(sid, "ব্যর্থ: " + msg)
        step(sid, "প্রজেক্ট আধা তৈরি হয়ে থাকলে আবার চেষ্টার আগে ড্যাশবোর্ড থেকে মুছে দিন")
    finally:
        with LOCK:
            s = SESSIONS.get(sid)
            if s:
                s.update(busy=False, done=True, t1=time.time())
        # টোকেন নিজে কখনো মেমোরিতে সেভ হয়নি; এই থ্রেড শেষ হলেই রেফারেন্স মুছে যায়


# =============================== পেজ ===============================
STYLE = """
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}[hidden]{display:none!important}
html{touch-action:pan-x pan-y;overscroll-behavior:none}
body{margin:0;min-height:100vh;color:#eef6f3;font:15px/1.6 system-ui,'Noto Sans Bengali',sans-serif;background:#070d0f;user-select:none}
input,pre{user-select:text}canvas{display:none}
main{max-width:480px;margin:auto;padding:0 18px calc(100px + env(safe-area-inset-bottom))}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:12px;margin:0 -18px 10px;padding:calc(12px + env(safe-area-inset-top)) 18px 12px;background:#070d0ff2;border-bottom:1px solid #ffffff0f}
.logo{width:40px;height:40px;border-radius:12px;display:grid;place-items:center;overflow:hidden;background:#10251f;color:#3df5a7}.logo img{width:100%;height:100%;object-fit:cover}
h1{font-size:17px;margin:0;line-height:1.3}h2{font-size:22px;line-height:1.35;margin:6px 0 8px}p{margin:6px 0 12px}
.mute{display:block;color:#8ba39d;font-size:13px}
.box{background:#0f191c;border:1px solid #ffffff12;border-radius:20px;padding:20px;margin:14px 0}
input,select{width:100%;padding:16px;margin-top:12px;border-radius:14px;border:1px solid #ffffff17;background:#070d0f;color:#fff;font:inherit;font-size:16px}
input:focus,select:focus{outline:0;border-color:#3df5a7;box-shadow:0 0 0 3px #3df5a72b}
.btn{display:block;width:100%;padding:16px;margin-top:14px;border-radius:14px;border:0;background:#3df5a7;color:#032317;font-family:inherit;font-size:15px;font-weight:750;text-align:center;text-decoration:none;cursor:pointer}
.btn.alt{background:#17262a;color:#cdeee2}.btn:disabled{opacity:.35}.btn:active{transform:scale(.97)}
:focus-visible{outline:2px solid #3df5a7;outline-offset:2px}
.hero{text-align:center;padding:12px 0 0}.vps{display:block;width:62%;max-width:220px;margin:0 auto;filter:drop-shadow(0 18px 30px #1fd99a33)}
.orbit{animation:o 7s linear infinite}@keyframes o{to{stroke-dashoffset:-216}}.led{animation:l 1.4s infinite}@keyframes l{50%{opacity:.2}}
section{animation:in .3s ease}@keyframes in{from{opacity:0;transform:translateX(20px)}}
.track{display:flex;gap:6px;margin-top:6px}.track i{flex:1;height:4px;border-radius:4px;background:#ffffff14}.track i.on{background:#3df5a7}
.res{min-height:24px;margin-top:10px;color:#6fe3ff;font-size:14px}
nav{position:fixed;z-index:6;bottom:0;left:0;right:0;display:flex;background:#0c1417f7;border-top:1px solid #ffffff12;padding:8px 6px calc(8px + env(safe-area-inset-bottom))}
nav button{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;background:none;border:0;color:#748c86;font-family:inherit;font-size:12px}
nav i{display:grid;place-items:center;width:56px;height:30px;border-radius:16px}nav button.on{color:#3df5a7}nav button.on i{background:#3df5a71f}
.clock{font:700 46px ui-monospace,monospace;text-align:center;color:#3df5a7}
.meter{height:8px;border-radius:8px;background:#ffffff12;overflow:hidden}.meter b{display:block;height:100%;width:0;background:#3df5a7;transition:width .8s}
pre{margin:14px 0 0;padding:14px;background:#03080a;border-radius:14px;font:12px/1.8 ui-monospace,monospace;white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto}
#code{height:130px;overflow:hidden;color:#6fe3ff}
summary{cursor:pointer;font-weight:700}
.splash{position:fixed;inset:0;z-index:20;display:grid;place-items:center;background:#070d0f;pointer-events:none;animation:bye .4s .7s forwards}
.splash img{width:110px;border-radius:28px}@keyframes bye{to{opacity:0;visibility:hidden}}
@media(prefers-reduced-motion){*{animation-duration:0s!important;animation-delay:0s!important}}
"""

HEAD = ('<!doctype html><html lang=bn><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover,maximum-scale=1,user-scalable=no"><meta name=theme-color content="#070d0f"><link rel=manifest href=/manifest.json><link rel=icon href=/icon-192.png>'
        '<title>TYNEX VPS CREATOR</title><style>' + STYLE + '</style>')

SERVER_ART = '''<svg class=vps viewBox="0 0 220 240" role=img aria-label="VPS সার্ভার"><defs><linearGradient id=m x1=0 y1=0 x2=1 y2=1><stop stop-color="#3b5568"/><stop offset=.45 stop-color="#142838"/><stop offset=1 stop-color="#0a1621"/></linearGradient><filter id=g x="-200%" y="-200%" width="500%" height="500%"><feGaussianBlur stdDeviation="3" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs><g fill="none" stroke="#27d3ff" filter="url(#g)"><ellipse class=orbit cx="112" cy="212" rx="96" ry="22" stroke-dasharray="40 14"/><ellipse class=orbit cx="112" cy="212" rx="66" ry="14" stroke="#2dff8f" stroke-dasharray="8 10"/></g><path d="M52 50l28-14h94l-28 14z" fill="#2a4a5e" stroke="#7ff5d0" stroke-opacity=".6"/><path d="M52 50h94v164H52z" fill="#050d14" stroke="#7ff5d0" stroke-opacity=".5"/><path d="M146 50l28-14v164l-28 14z" fill="#040a10" stroke="#27d3ff" stroke-opacity=".35"/><path d="M58 58h82v22H58z" fill="url(#m)" stroke="#7ff5d0" stroke-opacity=".35"/><path d="M140 58l28-14v22l-28 14z" fill="#071521" stroke="#2dff8f" stroke-opacity=".18"/><path d="M66 66h34M66 72h34" stroke="#02080d" stroke-width="3"/><g filter="url(#g)"><circle class=led style="animation-delay:0.0s" cx="116" cy="69" r="2.6" fill="#2dff8f"/><circle cx="126" cy="69" r="2.6" fill="#27d3ff"/></g><path d="M58 88h82v22H58z" fill="url(#m)" stroke="#7ff5d0" stroke-opacity=".35"/><path d="M140 88l28-14v22l-28 14z" fill="#071521" stroke="#2dff8f" stroke-opacity=".18"/><path d="M66 96h34M66 102h34" stroke="#02080d" stroke-width="3"/><g filter="url(#g)"><circle class=led style="animation-delay:0.3s" cx="116" cy="99" r="2.6" fill="#2dff8f"/><circle cx="126" cy="99" r="2.6" fill="#27d3ff"/></g><path d="M58 118h82v22H58z" fill="url(#m)" stroke="#7ff5d0" stroke-opacity=".35"/><path d="M140 118l28-14v22l-28 14z" fill="#071521" stroke="#2dff8f" stroke-opacity=".18"/><path d="M66 126h34M66 132h34" stroke="#02080d" stroke-width="3"/><g filter="url(#g)"><circle class=led style="animation-delay:0.6s" cx="116" cy="129" r="2.6" fill="#2dff8f"/><circle cx="126" cy="129" r="2.6" fill="#27d3ff"/></g><path d="M58 148h82v22H58z" fill="url(#m)" stroke="#7ff5d0" stroke-opacity=".35"/><path d="M140 148l28-14v22l-28 14z" fill="#071521" stroke="#2dff8f" stroke-opacity=".18"/><path d="M66 156h34M66 162h34" stroke="#02080d" stroke-width="3"/><g filter="url(#g)"><circle class=led style="animation-delay:0.8999999999999999s" cx="116" cy="159" r="2.6" fill="#2dff8f"/><circle cx="126" cy="159" r="2.6" fill="#27d3ff"/></g><path d="M58 178h82v22H58z" fill="url(#m)" stroke="#7ff5d0" stroke-opacity=".35"/><path d="M140 178l28-14v22l-28 14z" fill="#071521" stroke="#2dff8f" stroke-opacity=".18"/><path d="M66 186h34M66 192h34" stroke="#02080d" stroke-width="3"/><g filter="url(#g)"><circle class=led style="animation-delay:1.2s" cx="116" cy="189" r="2.6" fill="#2dff8f"/><circle cx="126" cy="189" r="2.6" fill="#27d3ff"/></g></svg>'''
BRAND = '''<div class=splash><img src=/icon-192.png alt></div><header><div class=logo><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg></div><h1>TYNEX VPS</h1></header>'''


def gate_page(code):
    if VERIFY_TOKEN:
        action = f'<a class=btn target=_blank rel=noopener href="https://t.me/{VERIFY_BOT}?start={code}">Verify your account</a><p class=mute>Telegram বটে ধাপ শেষ করে অ্যাপে ফিরে আসুন। স্ক্রিন নিজে খুলে যাবে।</p>'
        js = "setInterval(async()=>{if((await(await fetch('/verify')).json()).ok)location.reload()},2500)"
    else:
        action = '<button class=btn id=next>Verify your account</button>'
        js = "document.getElementById('next').onclick=async()=>{await fetch('/joined',{method:'POST'});location.reload()}"
    return (HEAD + '<main>' + BRAND + '<div class=hero><svg class=vps viewBox="0 0 24 24" fill="none" stroke="#3df5a7" stroke-width="1" stroke-linejoin="round" aria-hidden=true><path d="M12 2 4 5v6c0 5 3.4 9 8 11 4.600-2 8-6 8-11V5z" fill="#3df5a714"/><path d="m8 12 3 3 5-6"/></svg><h2>আপনার অ্যাকাউন্ট ভেরিফাই করুন</h2><p class=mute>অ্যাপ ব্যবহার করতে একবার ভেরিফাই করতে হবে।</p></div>' + action + '</main><script>' + js + '</script>')


AUTH = HEAD + '<main>' + BRAND + SERVER_ART + """<div class=box><h2 id=h>অ্যাকাউন্ট খুলুন</h2>
<input id=e type=email placeholder="ইমেইল (Gmail)" autocomplete=email>
<input id=u placeholder="টেলিগ্রাম ইউজারনেম" autocomplete=username>
<input id=w type=password placeholder="এই সাইটের জন্য নতুন পাসওয়ার্ড" autocomplete=new-password>
<p class=mute>আপনার Gmail-এর পাসওয়ার্ড দেবেন না। শুধু এই সাইটের জন্য আলাদা পাসওয়ার্ড বানান (কমপক্ষে ৮ অক্ষর)।</p>
<button class=btn id=ok>অ্যাকাউন্ট তৈরি করুন</button><button class="btn alt" id=sw>আগে থেকে অ্যাকাউন্ট আছে</button><p id=msg role=alert></p></div></main>
<script>const $=i=>document.getElementById(i);let login=false
$('sw').onclick=()=>{login=!login;$('u').hidden=login;$('h').textContent=$('ok').textContent=login?'লগইন করুন':'অ্যাকাউন্ট খুলুন';$('sw').textContent=login?'নতুন অ্যাকাউন্ট খুলুন':'আগে থেকে অ্যাকাউন্ট আছে'}
$('ok').onclick=async()=>{const r=await fetch('/auth',{method:'POST',body:new URLSearchParams({m:login?'in':'up',e:$('e').value,u:$('u').value,w:$('w').value})})
 if(r.ok)location.href='/app';else $('msg').textContent=await r.text()}</script>"""


def db():
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DATA / "users.db")
    c.execute("CREATE TABLE IF NOT EXISTS users(email TEXT PRIMARY KEY, tg TEXT, salt BLOB, hash BLOB)")
    if "uid" not in [r[1] for r in c.execute("PRAGMA table_info(users)")]:
        c.execute("ALTER TABLE users ADD COLUMN uid INTEGER")
    return c


def digest(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 310_000)


def account(mode, email, tg, pw):
    email, tg = email.strip().lower(), tg.strip().lstrip("@")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", email) or len(pw) < 8:
        return "সঠিক ইমেইল ও কমপক্ষে ৮ অক্ষরের পাসওয়ার্ড দিন"
    c = db()
    try:
        row = c.execute("SELECT salt, hash FROM users WHERE email=?", (email,)).fetchone()
        if mode == "in":
            return None if row and hmac.compare_digest(row[1], digest(pw, row[0])) else "ইমেইল বা পাসওয়ার্ড মেলেনি"
        if row:
            return "এই ইমেইলে অ্যাকাউন্ট আছে, লগইন করুন"
        if not re.fullmatch(r"\w{5,32}", tg, re.ASCII):
            return "সঠিক টেলিগ্রাম ইউজারনেম দিন"
        salt = secrets.token_bytes(16)
        with c:
            c.execute("INSERT INTO users(email,tg,salt,hash) VALUES(?,?,?,?)", (email, tg, salt, digest(pw, salt)))
    finally:
        c.close()


def tg(method, **data):
    data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in data.items()}
    req = urllib.request.Request(f"https://api.telegram.org/bot{VERIFY_TOKEN}/{method}", data=urllib.parse.urlencode(data).encode())
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read())["result"]


def sql(query, *args):
    c = db()
    try:
        with c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='chats'").fetchone():
                c.execute("CREATE TABLE chats(name TEXT PRIMARY KEY)")
                c.executemany("INSERT INTO chats VALUES(?)", [("TYNEXxTY",), ("TYNEX_OFFICIAL_GROUP",)])
            c.execute("CREATE TABLE IF NOT EXISTS botusers(id INTEGER PRIMARY KEY)")
            return c.execute(query, args).fetchall()
    finally:
        c.close()


def required():
    return [r[0] for r in sql("SELECT name FROM chats ORDER BY rowid")]


def member(chat, uid):
    try:
        m = tg("getChatMember", chat_id="@" + chat, user_id=uid)
    except Exception:
        return False
    return m["status"] in ("creator", "administrator", "member") or bool(m.get("is_member"))


def btn(text, style="primary", **kw):
    return {"text": text, "style": style, **kw}


PENDING, CODES = {}, {}


def join_keys(uid, checked=False):
    state = {c: member(c, uid) for c in required()}
    rows = [[btn(("\u2713 " if ok else "") + "@" + c, "success" if ok else "danger" if checked else "primary",
                 url="https://t.me/" + c)] for c, ok in state.items()]
    done = checked and all(state.values())
    if done:
        rows.append([btn("Verified", "success", callback_data="verify")])
        if SITE_URL.startswith("https://"):
            rows.append([btn("ভিতরে প্রবেশ করুন", "success", url=SITE_URL)])
    else:
        rows.append([btn("Verify", callback_data="verify")])
    return done, {"inline_keyboard": rows}


def panel(chat, text="অ্যাডমিন প্যানেল\nনিচ থেকে বেছে নিন।"):
    rows = [[btn("চ্যানেল যোগ", "success", callback_data="add"), btn("চ্যানেল রিমুভ", "danger", callback_data="del")],
            [btn("পরিসংখ্যান", callback_data="stats"), btn("ইউজার তালিকা", callback_data="users")],
            [btn("সবাইকে মেসেজ", callback_data="cast"), btn("বাতিল", "danger", callback_data="cancel")]]
    tg("sendMessage", chat_id=chat, text=text, reply_markup={"inline_keyboard": rows})


def admin_action(data):
    if data == "add":
        PENDING[ADMIN_ID] = "add"
        tg("sendMessage", chat_id=ADMIN_ID, text="বটকে আগে ওই চ্যানেল/গ্রুপের অ্যাডমিন করুন, তারপর @username বা পাবলিক লিংক পাঠান।")
    elif data == "cast":
        PENDING[ADMIN_ID] = "cast"
        tg("sendMessage", chat_id=ADMIN_ID, text="যে মেসেজটি সবাইকে পাঠাবেন সেটি লিখুন।")
    elif data == "del":
        rows = [[btn("রিমুভ @" + c, "danger", callback_data="rm:" + c)] for c in required()]
        tg("sendMessage", chat_id=ADMIN_ID, text="কোনটি রিমুভ করবেন?" if rows else "তালিকা খালি।", reply_markup={"inline_keyboard": rows})
    elif data.startswith("rm:"):
        sql("DELETE FROM chats WHERE name=?", data[3:])
        panel(ADMIN_ID, "রিমুভ হয়েছে: @" + data[3:])
    elif data == "stats":
        web, bots = sql("SELECT (SELECT count(*) FROM users),(SELECT count(*) FROM botusers)")[0]
        panel(ADMIN_ID, f"ওয়েব অ্যাকাউন্ট: {web}\nবট ইউজার: {bots}\nবাধ্যতামূলক: " + " ".join("@" + c for c in required()))
    elif data == "users":
        rows = sql("SELECT email, tg FROM users ORDER BY rowid DESC LIMIT 30")
        panel(ADMIN_ID, "\n".join(f"{e}  @{u}" for e, u in rows) or "এখনো কোনো অ্যাকাউন্ট নেই।")
    elif data == "cancel":
        PENDING.pop(ADMIN_ID, None)
        panel(ADMIN_ID)


def handle(up):
    q = up.get("callback_query")
    if q:
        uid = q["from"]["id"]
        tg("answerCallbackQuery", callback_query_id=q["id"])
        if q["data"] == "verify":
            done, keys = join_keys(uid, True)
            if done:
                with LOCK:
                    for v in SESSIONS.values():
                        if v.get("code") == CODES.get(uid):
                            v["joined"] = True
                            if v["user"]:
                                sql("UPDATE users SET uid=? WHERE email=?", uid, v["user"])
            try:
                tg("editMessageText", chat_id=uid, message_id=q["message"]["message_id"], reply_markup=keys,
                   text="যাচাই সম্পন্ন। ব্রাউজারে ফিরে যান, পেজ নিজে খুলবে।" if done else "লাল বাটনগুলোতে জয়েন করে আবার Verify চাপুন।")
            except urllib.error.HTTPError:
                pass  # কিছু না বদলালে Telegram edit ফিরিয়ে দেয়
        elif uid == ADMIN_ID:
            admin_action(q["data"])
        return
    msg = up.get("message") or {}
    if msg.get("chat", {}).get("type") != "private":
        return
    uid, text = msg["from"]["id"], msg.get("text", "").strip()
    parts = text.split()
    sql("INSERT OR IGNORE INTO botusers VALUES(?)", uid)
    if len(parts) == 2 and parts[0] == "/start":
        CODES[uid] = parts[1]
        tg("sendMessage", chat_id=uid, text="সবগুলোতে জয়েন করে Verify চাপুন।", reply_markup=join_keys(uid)[1])
    elif uid != ADMIN_ID:
        tg("sendMessage", chat_id=uid, text="এই বট শুধু ওয়েবসাইট থেকে কাজ করে। ওয়েবসাইটের যাচাই বাটন চেপে আসুন।")
    elif text == "/start":
        PENDING.pop(uid, None)
        panel(uid)
    elif PENDING.get(uid) == "add":
        name = text.rstrip("/").split("/")[-1].lstrip("@")
        me = tg("getMe")["id"]
        try:
            ok = re.fullmatch(r"\w{5,32}", name, re.ASCII) and tg("getChatMember", chat_id="@" + name, user_id=me)["status"] == "administrator"
        except Exception:
            ok = False
        if not ok:
            return panel(uid, "যোগ হয়নি। username ঠিক আছে কিনা এবং বট অ্যাডমিন কিনা দেখুন।")
        PENDING.pop(uid)
        sql("INSERT OR IGNORE INTO chats VALUES(?)", name)
        panel(uid, "যোগ হয়েছে: @" + name)
    elif PENDING.get(uid) == "cast":
        PENDING.pop(uid)
        sent = 0
        for (user,) in sql("SELECT id FROM botusers WHERE id!=?", ADMIN_ID):
            try:
                tg("copyMessage", chat_id=user, from_chat_id=uid, message_id=msg["message_id"])
                sent += 1
            except Exception:
                pass
            time.sleep(0.05)
        panel(uid, f"পাঠানো হয়েছে: {sent} জনকে")
    else:
        panel(uid)


def still_member(email):
    row = sql("SELECT uid FROM users WHERE email=?", email)
    return bool(VERIFY_TOKEN and row and row[0][0]) and all(member(c, row[0][0]) for c in required())


def verify_loop():
    global VERIFY_BOT
    offset = 0
    while True:
        try:
            if not VERIFY_BOT:
                tg("deleteWebhook")
                VERIFY_BOT = tg("getMe")["username"]
                print("যাচাই বট চালু: @" + VERIFY_BOT, flush=True)
            for up in tg("getUpdates", offset=offset, timeout=25, allowed_updates=["message", "callback_query"]):
                offset = up["update_id"] + 1
                try:
                    handle(up)
                except Exception as e:
                    print("বট আপডেট ব্যর্থ:", type(e).__name__, flush=True)
        except Exception as e:
            print("বট সংযোগ ব্যর্থ:", type(e).__name__, flush=True)
            time.sleep(5)


PAGE = HEAD + r"""<canvas id=rain></canvas><main><header><div class=logo id=av><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg></div><div><h1>TYNEX VPS</h1><span class=mute>VPS Creator</span></div></header>
<section id=home><div class=box>""" + SERVER_ART + r"""<h2>আপনার বট সার্ভার বানান</h2><p class=mute>চারটি ছোট ধাপ, তারপর বট অনলাইন।</p><button class=btn id=start>নতুন VPS তৈরি করুন</button></div>
<div class=box><b>নোটিফিকেশন</b><p class=mute>টোকেন কখনো কাউকে পাঠাবেন না। ডিপ্লয়ের সময় পেজ খোলা রাখুন।</p></div></section>
<div class=track id=track hidden><i></i><i></i><i></i><i></i></div>
<section id=s1 hidden><div class=box><span class=mute>ধাপ ১ / ৪</span><h2>হোস্টিং টোকেন</h2><select id=p><option value=railway>Railway</option><option value=render>Render</option></select><input id=r type=password autocomplete=off placeholder="টোকেন পেস্ট করুন"><a class="btn alt" id=get target=_blank rel=noopener href="https://railway.com/account/tokens">Get Railway Token</a><div class=res id=m1 role=status></div><button class=btn id=v1>যাচাই করুন</button><button class=btn id=n1 disabled>Next</button></div></section>
<section id=s2 hidden><div class=box><span class=mute>ধাপ ২ / ৪</span><h2>টেলিগ্রাম বট টোকেন</h2><input id=b type=password autocomplete=off placeholder="123456789:AA..."><a class="btn alt" id=gb target=_blank rel=noopener href="https://t.me/BotFather">Get Telegram Bot Token</a><div class=res id=m2 role=status></div><button class=btn id=v2>যাচাই করুন</button><button class=btn id=n2 disabled>Next</button></div></section>
<section id=s3 hidden><div class=box><span class=mute>ধাপ ৩ / ৪</span><h2>বটের নাম কী হবে?</h2><input id=nm maxlength=64 placeholder="আপনার পছন্দের নাম"><div class=res id=m3 role=status></div><button class=btn id=n3>Next</button><button class="btn alt" id=skip>Skip (নাম হবে TYNEX VPS)</button></div></section>
<section id=s4 hidden><div class=box><span class=mute>ধাপ ৪ / ৪</span><h2>অ্যাডমিন আইডি</h2><input id=a inputmode=numeric placeholder="শুধু সংখ্যা"><a class="btn alt" id=gi target=_blank rel=noopener href="https://t.me/userinfobot">Get Admin ID</a><div class=res id=m4 role=status></div><button class=btn id=go disabled>Run</button></div></section>
<section id=run hidden><div class=box><h2 id=title>সার্ভার তৈরি হচ্ছে</h2><div class=clock id=clock>00:00</div><div class=meter><b id=bar></b></div>
<pre id=code aria-hidden=true></pre><pre id=log></pre><a class=btn id=open target=_blank rel=noopener hidden>Direct Open</a><button class="btn alt" id=retry hidden>আবার চেষ্টা করুন</button></div></section>
<section id=help hidden><h2>গাইডলাইন</h2>
<details class=box open><summary>১. Railway টোকেন</summary><p>Tokens পেজে নাম দিন, Workspace-এ No workspace রাখুন, Create চেপে কপি করুন।</p></details>
<details class=box><summary>২. বট টোকেন</summary><p>BotFather-এ /newbot দিন, নাম ও bot দিয়ে শেষ হওয়া username দিন, টোকেন কপি করুন।</p></details>
<details class=box><summary>৩. বটের নাম</summary><p>ইচ্ছামতো নাম দিন, অথবা Skip করুন।</p></details>
<details class=box><summary>৪. অ্যাডমিন আইডি</summary><p>userinfobot-এ Start দিন, Id-এর সংখ্যাটি কপি করুন।</p></details>
<details class=box><summary>বট অনলাইন হওয়ার পর</summary><p>Direct Open চেপে বটে Start দিন।</p></details></section>
<section id=me hidden><div class=box><h2>অ্যাকাউন্ট</h2><span class=mute>লোগো হিসেবে নিজের ছবি বসান (এই ফোনেই সেভ থাকে)</span><label class="btn alt" for=pic>প্রোফাইল ছবি বদলান</label><input id=pic type=file accept="image/*" hidden><a class="btn alt" target=_blank rel=noopener href="__CH__">সাপোর্ট চ্যানেল</a><button class=btn id=out>লগআউট</button></div></section></main>
<nav><button data-go=home class=on><i><svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="M3 11 12 3l9 8M5 10v10h14V10"/></svg></i>হোম</button><button data-go=s1><i><svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg></i>তৈরি</button><button data-go=help><i><svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="M4 5h7v15H4zM13 5h7v15h-7z"/></svg></i>গাইড</button><button data-go=me><i><svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8M4 21c1-8 15-8 16 0"/></svg></i>অ্যাকাউন্ট</button></nav><script>
const $=i=>document.getElementById(i),all=q=>document.querySelectorAll(q)
let timer,started=0,running=false
function view(v){all('section').forEach(x=>x.hidden=x.id!==v);const n=+(v.match(/^s(\d)$/)||[])[1]
 $('track').hidden=!n;all('#track i').forEach((x,i)=>x.classList.toggle('on',i<n));all('nav button').forEach(x=>x.classList.toggle('on',x.dataset.go===(n||v==='run'?'s1':v)));scrollTo(0,0)}
all('[data-go]').forEach(x=>x.onclick=()=>view(running&&x.dataset.go==='s1'?'run':x.dataset.go))
$('start').onclick=()=>view(running?'run':'s1')
const post=(u,d)=>fetch(u,{method:'POST',body:new URLSearchParams(d)})
async function check(n,d){const m=$('m'+n);m.textContent='যাচাই হচ্ছে...';$('n'+n).disabled=true
 try{const r=await post('/check',d),t=await r.text();m.textContent=r.ok?'[OK] '+t:'[ERROR] '+t;$('n'+n).disabled=!r.ok}catch(e){m.textContent='[ERROR] সংযোগ নেই'}}
$('v1').onclick=()=>check(1,{k:'host',p:$('p').value,v:$('r').value})
$('v2').onclick=()=>check(2,{k:'bot',v:$('b').value})
$('r').oninput=()=>{$('n1').disabled=true;$('m1').textContent=''};$('b').oninput=()=>{$('n2').disabled=true;$('m2').textContent=''}
$('p').onchange=()=>{const x=$('p').value==='render';$('get').textContent=x?'Get Render API Key':'Get Railway Token';$('get').href=x?'https://dashboard.render.com/u/settings#api-keys':'https://railway.com/account/tokens';$('r').value='';$('r').oninput()}
$('n1').onclick=()=>view('s2');$('n2').onclick=()=>view('s3');$('n3').onclick=()=>view('s4');$('skip').onclick=()=>{$('nm').value='';view('s4')}
$('a').oninput=()=>$('go').disabled=!/^\d{5,15}$/.test($('a').value.trim())
const lines=['$ ssh root@tynex-vps','import asyncio, telegram','loading modules ...','def boot_server(port=8080):','mounting /data volume','pip install -r requirements.txt','app.run_polling()','compiling bot.py ...']
let li=0;setInterval(()=>{if(running){$('code').textContent+=lines[li++%lines.length]+'\n';$('code').scrollTop=1e9}},600)
function tick(){const t=Math.max(0,Math.floor((Date.now()-started)/1000));$('clock').textContent=String(t/60|0).padStart(2,'0')+':'+String(t%60).padStart(2,'0')}
async function poll(first){try{const s=await(await fetch('/status')).json();if(!s.ok){location.reload();return}
 if(first&&!s.log.length&&!s.busy)return
 if(first)view('run')
 const t=s.log.join('\n'),ok=t.includes('সম্পন্ন:'),bad=t.includes('ব্যর্থ:')
 running=s.busy;started=Date.now()-s.secs*1000;tick();clearInterval(timer);if(running)timer=setInterval(tick,1000)
 $('log').textContent=t;$('bar').style.width=(ok?100:Math.min(95,s.log.length*11))+'%'
 $('title').textContent=ok?'বট অনলাইন':bad?'ডিপ্লয় ব্যর্থ':s.busy?'সার্ভার তৈরি হচ্ছে':'Build এখনো চলছে'
 $('open').hidden=!ok;if(s.bot)$('open').href='https://t.me/'+s.bot;$('retry').hidden=s.busy||ok;$('code').hidden=!s.busy
 if(s.busy)setTimeout(poll,2000)}catch(e){setTimeout(()=>poll(first),4000)}}
$('go').onclick=async()=>{$('go').disabled=true;view('run');$('log').textContent='শুরু হচ্ছে...'
 const r=await post('/deploy',{r:$('r').value,b:$('b').value,a:$('a').value,p:$('p').value,n:$('nm').value})
 if(r.ok){running=true;poll()}else{$('log').textContent=await r.text();$('retry').hidden=false}$('go').disabled=false}
$('retry').onclick=()=>view('s1')
$('out').onclick=async()=>{await post('/logout',{});location.href='/'}
function logo(u){if(u){const i=new Image();i.src=u;$('av').replaceChildren(i)}}
try{logo(localStorage.av)}catch(e){}
$('pic').onchange=()=>{const f=$('pic').files[0];if(!f)return;const r=new FileReader();r.onload=()=>{const i=new Image();i.onload=()=>{const c=document.createElement('canvas');c.width=c.height=96;c.getContext('2d').drawImage(i,0,0,96,96);const u=c.toDataURL();logo(u);try{localStorage.av=u}catch(e){}};i.src=r.result};r.readAsDataURL(f)}
const cv=$('rain'),g=cv.getContext('2d');cv.width=innerWidth;cv.height=innerHeight;const y=Array(Math.ceil(cv.width/16)).fill(0)
if(0)setInterval(()=>{g.fillStyle='#02070a22';g.fillRect(0,0,cv.width,cv.height);g.fillStyle='#2dff8f';y.forEach((v,i)=>{g.fillText(Math.random()*2|0,i*16,v);y[i]=v>cv.height&&Math.random()>.97?0:v+16})},90)
poll(true)
</script>"""


PAGE = PAGE.replace("__CH__", CHANNEL)


# =============================== সার্ভার ===============================
class Handler(BaseHTTPRequestHandler):
    def ip(self):
        return self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()

    def sid(self):
        for part in self.headers.get("Cookie", "").split(";"):
            if part.strip().startswith("sid="):
                sid = part.strip()[4:]
                if sid in SESSIONS:
                    return sid
        return None

    def secure_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
        self.send_header("Strict-Transport-Security", "max-age=63072000")

    def send(self, code, body, ctype="text/plain", cookie=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.secure_headers()
        if cookie:
            https = self.headers.get("X-Forwarded-Proto", "").lower() == "https"
            flag = "; Secure" if https else ""
            self.send_header("Set-Cookie", f"sid={cookie}; HttpOnly{flag}; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/manifest.json":
            return self.send(200, json.dumps({"name": "TYNEX VPS", "short_name": "TYNEX", "start_url": "/", "display": "standalone",
                                              "orientation": "portrait", "background_color": "#070d0f", "theme_color": "#070d0f",
                                              "icons": [{"src": f"/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)]}), "application/manifest+json")
        if url.path in ("/icon-192.png", "/icon-512.png"):
            data = (Path(__file__).resolve().parent / "static" / url.path[1:]).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if url.path in ("/health", "/healthz"):
            return self.send(200, '{"status":"ok"}', "application/json")
        if url.path in ("/", "/app"):
            sid = self.sid() or new_session()
            v = SESSIONS[sid]
            page = AUTH if not v["user"] else gate_page(v["code"]) if not v["joined"] else PAGE
            return self.send(200, page, "text/html", cookie=sid)
        if url.path == "/verify":
            sid = self.sid()
            return self.send(200, json.dumps({"ok": bool(sid and SESSIONS[sid]["joined"])}), "application/json")
        if url.path == "/status":
            sid = self.sid()
            if not sid or not SESSIONS[sid]["user"] or not SESSIONS[sid]["joined"]:
                return self.send(200, '{"ok":false}', "application/json")
            with LOCK:
                s = SESSIONS[sid]
                s["touched"] = time.time()
                return self.send(200, json.dumps({"ok": True, "busy": s["busy"], "log": s["log"], "bot": s["bot"],
                                                  "secs": int((time.time() if s["busy"] else s["t1"]) - s["t0"])}), "application/json")
        self.send(404, "not found")

    def do_POST(self):
        sid = self.sid()
        if self.path == "/joined" and sid and not VERIFY_TOKEN:
            SESSIONS[sid]["joined"] = True
            return self.send(200, "ok")
        if self.path == "/auth" and sid:
            if not rate_ok("auth" + self.ip()):
                return self.send(429, "কিছুক্ষণ পর আবার চেষ্টা করুন")
            size = min(int(self.headers.get("Content-Length", 0)), 4096)
            f = dict(urllib.parse.parse_qsl(self.rfile.read(size).decode()))
            error = account(f.get("m"), f.get("e", ""), f.get("u", ""), f.get("w", ""))
            if error:
                return self.send(400, error)
            SESSIONS[sid]["user"] = f["e"].strip().lower()
            SESSIONS[sid]["joined"] = still_member(SESSIONS[sid]["user"])
            return self.send(200, "ok")
        if self.path == "/logout" and sid:
            SESSIONS[sid].update(user=None, joined=False)
            return self.send(200, "ok")
        if self.path == "/check" and sid and SESSIONS[sid]["user"] and SESSIONS[sid]["joined"]:
            if not rate_ok("check" + self.ip(), 30):
                return self.send(429, "কিছুক্ষণ পর আবার চেষ্টা করুন")
            f = dict(urllib.parse.parse_qsl(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)).decode()))
            value = f.get("v", "").strip().removeprefix("Bearer ")
            if f.get("k") == "bot":
                name = bot_username(value)
                return self.send(200, "বট পাওয়া গেছে: @" + name) if name else self.send(400, "বট টোকেন সঠিক নয়")
            if value and check_host(f.get("p"), value):
                return self.send(200, "টোকেন সঠিক")
            return self.send(400, "টোকেন গ্রহণ হয়নি। নতুন টোকেন বানিয়ে দিন।")
        if self.path != "/deploy":
            return self.send(404, "not found")
        if not sid or not SESSIONS[sid]["user"] or not SESSIONS[sid]["joined"]:
            return self.send(401, "সেশন মেয়াদ শেষ, পাতাটি আবার খুলুন")
        if not rate_ok(self.ip()):
            return self.send(429, "⏳ অনেকবার চেষ্টা হয়েছে, কিছুক্ষণ পর আবার চেষ্টা করুন")
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()))
        token, bot, admin = (form.get(x, "").strip() for x in "rba")
        token = token.removeprefix("Bearer ").strip()
        platform = form.get("p", "railway")
        if not token or not re.fullmatch(r"\d+:[\w-]{30,}", bot) or not re.fullmatch(r"\d{5,15}", admin):
            return self.send(400, "ব্যর্থ: Platform টোকেন, সঠিক Bot Token ও সংখ্যার Admin ID দিন")
        with LOCK:
            s = SESSIONS.get(sid)
            if not s:
                return self.send(401, "সেশন মেয়াদ শেষ, পাতাটি আবার খুলুন")
            if s["busy"]:
                return self.send(409, "এই সেশনে আগের ডিপ্লয় চলছে")
            s.update(busy=True, done=False, log=[], t0=time.time(), name=form.get("n", "").strip()[:64] or "TYNEX VPS",
                     bot=bot_username(bot))
        threading.Thread(target=job, args=(sid, platform, token, bot, admin), daemon=True).start()
        self.send(200, "ok")

    def log_message(self, *a):
        pass        # ভিজিটরের IP বা URL ডিস্কে লেখা হয় না


if __name__ == "__main__":
    threading.Thread(target=cleanup_loop, daemon=True).start()
    if VERIFY_TOKEN:
        threading.Thread(target=verify_loop, daemon=True).start()
    print("TYNEX VPS CREATOR — website mode")
    print(f"সম্পন্ন: পোর্ট {PORT}-এ চালু (স্থানীয়ভাবে: http://127.0.0.1:{PORT})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
