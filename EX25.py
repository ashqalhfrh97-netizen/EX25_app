# EX25.py
# EX25 – ACKERMAN PROJECT
# ملف Python واحد يحتوي على السيرفر ولوحة التحكم وواجهات API.
#
# التثبيت على Railway:
#   pip install fastapi uvicorn python-multipart
# التشغيل:
#   uvicorn EX25:app --host 0.0.0.0 --port $PORT
#
# متغيرات البيئة المطلوبة:
#   ADMIN_PASSWORD = كلمة مرور لوحة التحكم
#   ADMIN_TOKEN    = رمز إداري طويل وسري (اختياري للوحة، مطلوب فقط للطلبات الآلية)
#   DATA_DIR       = /data  (اربط Railway Volume على هذا المسار)
#   MAX_APK_MB     = 500
#
# لا تضع كلمات المرور أو الرموز السرية في هذا الملف أو في تطبيق Android.

import os
import sqlite3
import hashlib
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File, Form
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

APP_NAME = "EX25 – ACKERMAN PROJECT"
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "ex25.db"
APK_DIR = DATA_DIR / "apks"
MAX_APK_MB = int(os.getenv("MAX_APK_MB", "500"))
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

app = FastAPI(title=APP_NAME, version="1.0.0",
              description="EX25 ACKERMAN Android Apps Distribution Server")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Admin-Token"],
)

def now():
    return datetime.now(timezone.utc).isoformat()

def database():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    APK_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def initialize_database():
    with database() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS apps (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            package_name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            icon_url TEXT DEFAULT '',
            featured INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS versions (
            id TEXT PRIMARY KEY,
            app_id TEXT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
            version_code INTEGER NOT NULL,
            version_name TEXT NOT NULL,
            min_sdk INTEGER,
            apk_filename TEXT NOT NULL,
            apk_size_bytes INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            changelog TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(app_id, version_code)
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id TEXT,
            package_name TEXT,
            event_type TEXT NOT NULL,
            version_code INTEGER,
            device_tag TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS admin_sessions (
            token TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        """)
initialize_database()

def require_admin(
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None)
):
    token = x_admin_token or (
        authorization[7:] if authorization and authorization.lower().startswith("bearer ") else ""
    )
    if not token:
        raise HTTPException(401, "يلزم تسجيل دخول المدير")
    if ADMIN_TOKEN and secrets.compare_digest(token, ADMIN_TOKEN):
        return True
    with database() as con:
        exists = con.execute(
            "SELECT 1 FROM admin_sessions WHERE token=?", (token,)
        ).fetchone()
    if not exists:
        raise HTTPException(401, "رمز المدير غير صالح")
    return True

def get_app(con, app_id):
    row = con.execute("SELECT * FROM apps WHERE id=?", (app_id,)).fetchone()
    if not row:
        raise HTTPException(404, "التطبيق غير موجود")
    return row

def serialize_app(con, row, include_versions=False):
    latest = con.execute(
        "SELECT * FROM versions WHERE app_id=? ORDER BY version_code DESC LIMIT 1",
        (row["id"],)
    ).fetchone()
    result = dict(row)
    result["featured"] = bool(result["featured"])
    result["latest_version"] = dict(latest) if latest else None
    if latest:
        result.update({
            "version_code": latest["version_code"],
            "version_name": latest["version_name"],
            "apk_size_bytes": latest["apk_size_bytes"],
            "sha256": latest["sha256"],
            "changelog": latest["changelog"],
            "download_url": f"/api/v1/apps/{row['id']}/download"
        })
    else:
        result.update({
            "version_code": None, "version_name": None,
            "apk_size_bytes": None, "sha256": None,
            "changelog": "", "download_url": None
        })
    if include_versions:
        result["versions"] = [
            dict(v) for v in con.execute(
                "SELECT * FROM versions WHERE app_id=? ORDER BY version_code DESC",
                (row["id"],)
            ).fetchall()
        ]
    return result

class LoginBody(BaseModel):
    password: str

class AppCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    package_name: str = Field(min_length=3, max_length=255)
    description: str = ""
    icon_url: str = ""
    featured: bool = False

class AppPatch(BaseModel):
    name: Optional[str] = None
    package_name: Optional[str] = None
    description: Optional[str] = None
    icon_url: Optional[str] = None
    featured: Optional[bool] = None

class EventBody(BaseModel):
    package_name: str
    event_type: str = Field(pattern="^(download|install|update|open)$")
    version_code: Optional[int] = None
    device_tag: str = Field(default="", max_length=100)

DASHBOARD = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EX25 | ACKERMAN</title>
<style>
:root{--bg:#080812;--panel:#111122;--line:#302747;--purple:#9b5cff;--cyan:#72dfff;--silver:#e1e5f3;--muted:#a09bb8}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 80% -10%,#35205d 0,transparent 42%),radial-gradient(ellipse at 5% 80%,#111b3b 0,transparent 40%),var(--bg);color:var(--silver);font-family:Tahoma,Arial,sans-serif;min-height:100vh}
header{padding:20px 5%;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #342650;background:#090914dd;position:sticky;top:0;backdrop-filter:blur(14px);z-index:3}
.brand{display:flex;align-items:center;gap:13px}.horse{font-size:36px;color:#e5e7f5;text-shadow:0 0 18px var(--purple)}h1{font-size:18px;letter-spacing:2px;margin:0}.sub{font-size:10px;color:var(--purple);letter-spacing:3px;margin-top:5px}
main{max-width:1150px;margin:28px auto;padding:0 17px}.hero{padding:28px;border:1px solid #46316d;border-radius:22px;background:linear-gradient(120deg,#171329ee,#101426ee);box-shadow:0 0 35px #6c35a522;position:relative;overflow:hidden}.hero:after{content:"♞";position:absolute;left:22px;top:-40px;font-size:180px;color:#a77aff0c}.eyebrow{color:var(--cyan);font-size:11px;letter-spacing:3px}.hero h2{font-size:27px;margin:12px 0}.hero p{color:#b4b1ca;max-width:680px;line-height:1.9}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:13px;margin:19px 0}.stat,.panel{background:linear-gradient(145deg,#151529,#0e0e1b);border:1px solid var(--line);border-radius:17px;padding:19px}.stat small{color:var(--muted)}.num{font-size:30px;color:white;margin-top:8px;text-shadow:0 0 15px #9b5cff55}.panel{margin-top:17px}.panel h3{margin:0 0 17px;font-size:16px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}input,textarea{background:#090915;border:1px solid #393052;color:white;padding:12px;border-radius:10px;outline:none;min-width:0}input:focus,textarea:focus{border-color:var(--purple);box-shadow:0 0 0 3px #9b5cff20}button{background:linear-gradient(120deg,#8745d9,#5533a5);color:white;border:1px solid #b58aff55;padding:12px 17px;border-radius:10px;cursor:pointer;font-weight:bold}button.secondary{background:#1a1930}button.danger{background:#652b47}.hidden{display:none}.app{padding:14px;border:1px solid #302747;border-radius:12px;margin:10px 0;background:#0b0b18}.app strong{display:block;margin-bottom:7px}.muted{color:var(--muted);font-size:12px;line-height:1.8}.msg{margin:12px 0;color:var(--cyan);white-space:pre-wrap}.login{max-width:430px;margin:42px auto}.field{display:grid;gap:7px;margin:12px 0}.field label{font-size:12px;color:#bbb5d3}.field input,.field textarea{width:100%}footer{text-align:center;color:#69657e;padding:32px;font-size:11px}
@media(max-width:700px){header{padding:15px}.grid{grid-template-columns:1fr}.hero{padding:21px}.hero h2{font-size:22px}.row>*{width:100%}.horse{font-size:28px}}
</style></head><body>
<header><div class="brand"><div class="horse">♞</div><div><h1>EX25 · ACKERMAN</h1><div class="sub">ROYAL CONTROL CENTER</div></div></div><div class="muted">PRIVATE SERVER</div></header>
<main><section class="hero"><div class="eyebrow">ACKERMAN PROJECT / DISTRIBUTION CORE</div><h2>لوحة إدارة تطبيقات EX25</h2><p>إدارة التطبيقات والإصدارات وملفات APK من مكان واحد. هذه اللوحة متصلة بواجهة API التي سيستخدمها تطبيق Android.</p></section>
<section id="login" class="panel login"><h3>دخول المدير</h3><div class="field"><label>كلمة مرور المدير</label><input id="password" type="password" placeholder="أدخل كلمة المرور"></div><button onclick="doLogin()">تسجيل الدخول</button><div id="loginMsg" class="msg"></div></section>
<section id="dash" class="hidden">
<div class="grid"><div class="stat"><small>التطبيقات</small><div class="num" id="appsN">0</div></div><div class="stat"><small>الإصدارات</small><div class="num" id="versionsN">0</div></div><div class="stat"><small>عمليات التنزيل المسجلة</small><div class="num" id="downloadsN">0</div></div></div>
<div class="panel"><div class="row" style="justify-content:space-between"><h3>إدارة التطبيقات</h3><button class="secondary" onclick="loadAll()">تحديث البيانات</button></div><div id="appsList"></div></div>
<div class="panel"><h3>إضافة تطبيق</h3><div class="field"><label>اسم التطبيق</label><input id="name" placeholder="EX25 Client"></div><div class="field"><label>Package name</label><input id="pkg" placeholder="com.example.ex25"></div><div class="field"><label>الوصف</label><textarea id="desc" rows="3"></textarea></div><div class="field"><label>رابط الأيقونة (اختياري)</label><input id="icon" placeholder="https://..."></div><label><input id="featured" type="checkbox" style="min-width:auto"> تطبيق مميز</label><p><button onclick="createApp()">إضافة التطبيق</button></p><div id="createMsg" class="msg"></div></div>
<div class="panel"><h3>رفع إصدار APK</h3><div class="field"><label>معرّف التطبيق</label><input id="appId" placeholder="اختر ID من قائمة التطبيقات"></div><div class="field"><label>Version code</label><input id="vcode" type="number" min="1"></div><div class="field"><label>Version name</label><input id="vname" placeholder="1.0.0"></div><div class="field"><label>ملاحظات التحديث</label><textarea id="changelog" rows="3"></textarea></div><div class="field"><label>ملف APK</label><input id="apk" type="file" accept=".apk,application/vnd.android.package-archive"></div><button onclick="uploadApk()">رفع الإصدار</button><div id="uploadMsg" class="msg"></div></div>
<div class="panel"><h3>آخر النشاطات</h3><div id="events" class="muted">لا توجد بيانات بعد</div></div>
<p><button class="secondary" onclick="logout()">تسجيل الخروج</button></p></section></main>
<footer>♞ ACKERMAN · EX25 PROJECT · SECURE DISTRIBUTION</footer>
<script>
let token=localStorage.getItem('ex25_admin_token')||'';
const $=id=>document.getElementById(id);
async function api(path,opts={}){opts.headers={...(opts.headers||{}),'Authorization':'Bearer '+token};let r=await fetch(path,opts);let d;try{d=await r.json()}catch{d={detail:'استجابة غير مفهومة'}}if(!r.ok)throw Error(d.detail||'حدث خطأ');return d}
async function doLogin(){try{let r=await fetch('/api/v1/admin/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:$('password').value})});let d=await r.json();if(!r.ok)throw Error(d.detail||'فشل الدخول');token=d.token;localStorage.setItem('ex25_admin_token',token);showDash()}catch(e){$('loginMsg').textContent=e.message}}
function showDash(){$('login').classList.add('hidden');$('dash').classList.remove('hidden');loadAll()}
function esc(s){return String(s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function loadAll(){try{let s=await api('/api/v1/admin/stats');$('appsN').textContent=s.apps;$('versionsN').textContent=s.versions;$('downloadsN').textContent=s.downloads;$('events').innerHTML=s.recent_events.map(e=>`<div class="app">${esc(e.event_type)} · ${esc(e.package_name)} · ${esc(e.created_at)}</div>`).join('')||'لا توجد نشاطات';let a=await api('/api/v1/apps?limit=200');$('appsList').innerHTML=a.items.map(x=>`<div class="app"><strong>${esc(x.name)}</strong><div class="muted">ID: ${x.id}<br>Package: ${esc(x.package_name)}<br>الإصدار: ${esc(x.version_name||'لم يرفع بعد')} · ${x.apk_size_bytes||0} bytes</div><div class="row" style="margin-top:10px"><button class="secondary" onclick="pick('${x.id}')">رفع إصدار</button><button class="danger" onclick="delApp('${x.id}')">حذف</button></div></div>`).join('')||'<div class="muted">لم تضف تطبيقات بعد</div>'}catch(e){alert(e.message)}}
function pick(id){$('appId').value=id;window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'})}
async function createApp(){try{let d=await api('/api/v1/admin/apps',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('name').value,package_name:$('pkg').value,description:$('desc').value,icon_url:$('icon').value,featured:$('featured').checked})});$('createMsg').textContent='تمت الإضافة · ID: '+d.id;$('appId').value=d.id;loadAll()}catch(e){$('createMsg').textContent=e.message}}
async function uploadApk(){try{let f=$('apk').files[0];if(!f)throw Error('اختر ملف APK أولاً');let fd=new FormData();fd.append('apk',f);fd.append('version_code',$('vcode').value);fd.append('version_name',$('vname').value);fd.append('changelog',$('changelog').value);let d=await api('/api/v1/admin/apps/'+encodeURIComponent($('appId').value)+'/versions',{method:'POST',body:fd});$('uploadMsg').textContent='تم رفع الإصدار. SHA-256: '+d.sha256;loadAll()}catch(e){$('uploadMsg').textContent=e.message}}
async function delApp(id){if(!confirm('حذف التطبيق وكل إصداراته؟'))return;try{await api('/api/v1/admin/apps/'+id,{method:'DELETE'});loadAll()}catch(e){alert(e.message)}}
async function logout(){try{await api('/api/v1/admin/logout',{method:'POST'})}catch{}token='';localStorage.removeItem('ex25_admin_token');$('dash').classList.add('hidden');$('login').classList.remove('hidden')}
if(token)showDash();
</script></body></html>"""

@app.get("/", response_class=HTMLResponse)
def dashboard():
    return HTMLResponse(DASHBOARD)

@app.get("/health")
def health():
    return {"status": "ok", "service": APP_NAME, "time": now()}

@app.post("/api/v1/admin/login")
def admin_login(body: LoginBody):
    if not ADMIN_PASSWORD:
        raise HTTPException(503, "اضبط ADMIN_PASSWORD في إعدادات المنصة أولاً")
    if not secrets.compare_digest(body.password, ADMIN_PASSWORD):
        raise HTTPException(401, "كلمة المرور غير صحيحة")
    token = secrets.token_urlsafe(36)
    with database() as con:
        con.execute("INSERT INTO admin_sessions(token,created_at) VALUES(?,?)", (token, now()))
    return {"token": token, "token_type": "Bearer"}

@app.post("/api/v1/admin/logout", dependencies=[Depends(require_admin)])
def admin_logout(
    authorization: Optional[str] = Header(None),
    x_admin_token: Optional[str] = Header(None)
):
    token = x_admin_token or (
        authorization[7:] if authorization and authorization.lower().startswith("bearer ") else ""
    )
    with database() as con:
        con.execute("DELETE FROM admin_sessions WHERE token=?", (token,))
    return {"ok": True}

@app.get("/api/v1/home")
def home():
    with database() as con:
        rows = con.execute(
            "SELECT * FROM apps ORDER BY featured DESC,updated_at DESC LIMIT 8"
        ).fetchall()
        return {
            "service": APP_NAME,
            "app_count": con.execute("SELECT COUNT(*) n FROM apps").fetchone()["n"],
            "download_events": con.execute(
                "SELECT COUNT(*) n FROM events WHERE event_type='download'"
            ).fetchone()["n"],
            "featured_apps": [serialize_app(con, r) for r in rows]
        }

@app.get("/api/v1/apps")
def list_apps(q: str = "", featured: Optional[bool] = None,
              limit: int = 100, offset: int = 0):
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    sql = "SELECT * FROM apps WHERE (name LIKE ? OR package_name LIKE ?)"
    args = [f"%{q}%", f"%{q}%"]
    if featured is not None:
        sql += " AND featured=?"
        args.append(int(featured))
    sql += " ORDER BY featured DESC,updated_at DESC LIMIT ? OFFSET ?"
    args.extend([limit, offset])
    with database() as con:
        rows = con.execute(sql, args).fetchall()
        return {
            "items": [serialize_app(con, r) for r in rows],
            "total": con.execute("SELECT COUNT(*) n FROM apps").fetchone()["n"],
            "limit": limit, "offset": offset
        }

@app.get("/api/v1/apps/{app_id}")
def app_details(app_id: str):
    with database() as con:
        return serialize_app(con, get_app(con, app_id), True)

@app.get("/api/v1/apps/{app_id}/versions/latest")
def latest_version(app_id: str):
    with database() as con:
        get_app(con, app_id)
        version = con.execute(
            "SELECT * FROM versions WHERE app_id=? ORDER BY version_code DESC LIMIT 1",
            (app_id,)
        ).fetchone()
        if not version:
            raise HTTPException(404, "لا توجد نسخة مرفوعة")
        return dict(version)

@app.get("/api/v1/updates")
def check_updates(package_name: str, version: int = 0):
    with database() as con:
        a = con.execute(
            "SELECT * FROM apps WHERE package_name=?", (package_name,)
        ).fetchone()
        if not a:
            raise HTTPException(404, "التطبيق غير مسجل")
        v = con.execute(
            "SELECT * FROM versions WHERE app_id=? ORDER BY version_code DESC LIMIT 1",
            (a["id"],)
        ).fetchone()
        if not v:
            return {"update_available": False, "app": dict(a), "latest_version": None}
        return {
            "update_available": v["version_code"] > version,
            "app": dict(a),
            "latest_version": dict(v),
            "download_url": f"/api/v1/apps/{a['id']}/download"
        }

@app.get("/api/v1/apps/{app_id}/download")
def download_apk(app_id: str):
    with database() as con:
        a = get_app(con, app_id)
        v = con.execute(
            "SELECT * FROM versions WHERE app_id=? ORDER BY version_code DESC LIMIT 1",
            (app_id,)
        ).fetchone()
        if not v:
            raise HTTPException(404, "لا توجد نسخة للتنزيل")
        path = APK_DIR / v["apk_filename"]
        if not path.exists():
            raise HTTPException(404, "ملف APK غير موجود في التخزين")
        con.execute(
            "INSERT INTO events(app_id,package_name,event_type,version_code,created_at) VALUES(?,?,?,?,?)",
            (app_id, a["package_name"], "download", v["version_code"], now())
        )
        return FileResponse(
            path, filename=f"{app_id}-{v['version_name']}.apk",
            media_type="application/vnd.android.package-archive"
        )

@app.post("/api/v1/events")
def add_event(event: EventBody):
    with database() as con:
        a = con.execute(
            "SELECT * FROM apps WHERE package_name=?", (event.package_name,)
        ).fetchone()
        if not a:
            raise HTTPException(404, "التطبيق غير مسجل")
        con.execute(
            "INSERT INTO events(app_id,package_name,event_type,version_code,device_tag,created_at) VALUES(?,?,?,?,?,?)",
            (a["id"], event.package_name, event.event_type,
             event.version_code, event.device_tag, now())
        )
    return {"ok": True}

@app.get("/api/v1/admin/stats", dependencies=[Depends(require_admin)])
def admin_stats():
    with database() as con:
        return {
            "apps": con.execute("SELECT COUNT(*) n FROM apps").fetchone()["n"],
            "versions": con.execute("SELECT COUNT(*) n FROM versions").fetchone()["n"],
            "downloads": con.execute(
                "SELECT COUNT(*) n FROM events WHERE event_type='download'"
            ).fetchone()["n"],
            "recent_events": [
                dict(x) for x in con.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT 30"
                ).fetchall()
            ]
        }

@app.post("/api/v1/admin/apps", dependencies=[Depends(require_admin)])
def create_app(body: AppCreate):
    app_id = str(uuid.uuid4())
    try:
        with database() as con:
            con.execute(
                "INSERT INTO apps(id,name,package_name,description,icon_url,featured,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (app_id, body.name, body.package_name, body.description,
                 body.icon_url, int(body.featured), now(), now())
            )
            return serialize_app(con, get_app(con, app_id))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "اسم الحزمة مستخدم مسبقاً")

@app.patch("/api/v1/admin/apps/{app_id}", dependencies=[Depends(require_admin)])
def update_app(app_id: str, body: AppPatch):
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(400, "لم يتم إرسال أي تغييرات")
    values["updated_at"] = now()
    columns = ", ".join(f"{key}=?" for key in values)
    params = [int(value) if key == "featured" else value for key, value in values.items()]
    try:
        with database() as con:
            get_app(con, app_id)
            con.execute(f"UPDATE apps SET {columns} WHERE id=?", params + [app_id])
            return serialize_app(con, get_app(con, app_id), True)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "اسم الحزمة مستخدم مسبقاً")

@app.delete("/api/v1/admin/apps/{app_id}", dependencies=[Depends(require_admin)])
def delete_app(app_id: str):
    with database() as con:
        get_app(con, app_id)
        versions = con.execute(
            "SELECT apk_filename FROM versions WHERE app_id=?", (app_id,)
        ).fetchall()
        con.execute("DELETE FROM apps WHERE id=?", (app_id,))
    for version in versions:
        try:
            (APK_DIR / version["apk_filename"]).unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": True}

@app.post("/api/v1/admin/apps/{app_id}/versions",
          dependencies=[Depends(require_admin)])
async def upload_version(
    app_id: str,
    version_code: int = Form(...),
    version_name: str = Form(...),
    changelog: str = Form(""),
    min_sdk: Optional[int] = Form(None),
    apk: UploadFile = File(...)
):
    if version_code < 1:
        raise HTTPException(400, "version_code يجب أن يكون أكبر من صفر")
    if not apk.filename.lower().endswith(".apk"):
        raise HTTPException(400, "يسمح بملفات APK فقط")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    APK_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.apk"
    path = APK_DIR / filename
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("wb") as output:
            while True:
                chunk = await apk.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_APK_MB * 1024 * 1024:
                    raise HTTPException(413, f"حجم الملف أكبر من الحد {MAX_APK_MB}MB")
                digest.update(chunk)
                output.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if size == 0:
        path.unlink(missing_ok=True)
        raise HTTPException(400, "الملف فارغ")
    checksum = digest.hexdigest()
    version_id = str(uuid.uuid4())
    try:
        with database() as con:
            get_app(con, app_id)
            con.execute(
                "INSERT INTO versions(id,app_id,version_code,version_name,min_sdk,apk_filename,apk_size_bytes,sha256,changelog,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (version_id, app_id, version_code, version_name, min_sdk,
                 filename, size, checksum, changelog, now())
            )
            con.execute(
                "UPDATE apps SET updated_at=? WHERE id=?", (now(), app_id)
            )
    except sqlite3.IntegrityError:
        path.unlink(missing_ok=True)
        raise HTTPException(409, "رقم version_code موجود مسبقاً لهذا التطبيق")
    return {
        "id": version_id, "app_id": app_id,
        "version_code": version_code, "version_name": version_name,
        "apk_size_bytes": size, "sha256": checksum,
        "download_url": f"/api/v1/apps/{app_id}/download"
    }

@app.get("/api/v1/admin/events", dependencies=[Depends(require_admin)])
def admin_events(limit: int = 100):
    with database() as con:
        return [
            dict(x) for x in con.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),)
            ).fetchall()
        ]

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("EX25:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
