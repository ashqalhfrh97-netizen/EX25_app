"""
EX25 AI — ACKERMAN
مساعد ذكي عربي في ملف واحد: واجهة ويب + FastAPI + ذاكرة SQLite.

التشغيل:
  pip install -r requirements.txt
  AI_API_KEY=... uvicorn EX25_AI:app --host 0.0.0.0 --port 8000

متغيرات البيئة:
  AI_API_KEY   مفتاح مزود النموذج (لا تضعه في GitHub)
  AI_BASE_URL  الافتراضي https://api.openai.com/v1
  AI_MODEL     الافتراضي gpt-4o-mini
  DATA_DIR     الافتراضي ./data
"""
import asyncio
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

APP_NAME = "EX25 AI — ACKERMAN"
DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))
DB_PATH = DATA_DIR / "ackerman.db"
AI_API_KEY = os.getenv("AI_API_KEY", "")
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
ALLOWED_ORIGINS = [origin.strip() for origin in os.getenv("ALLOWED_ORIGINS", "http://localhost:8000").split(",") if origin.strip()]
RATE_LIMIT_WINDOW = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))
RATE_LIMIT_MAX_REQUESTS = int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "60"))
SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT",
    "أنت أكرمان، المساعد الذكي الخاص بـ EX25 AI. أجب بالعربية افتراضياً، "
    "كن دقيقاً وعملياً وصريحاً، ولا تدّعي تنفيذ أفعال لم تنفذها. "
    "استخدم تنسيق Markdown عندما يفيد ذلك.",
)

app = FastAPI(title=APP_NAME, version="2.0.0", description="EX25 AI personal assistant")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID"]
)

_rate_lock = threading.Lock()
_rate_buckets: dict[str, list[float]] = {}


def client_identity(request: Request) -> str:
    # Do not trust arbitrary forwarded headers unless a trusted proxy is configured.
    return request.client.host if request.client else "unknown"


def rate_limited(identity: str, path: str) -> bool:
    now_ts = time.monotonic()
    key = f"{identity}:{path}"
    with _rate_lock:
        recent = [stamp for stamp in _rate_buckets.get(key, []) if now_ts - stamp < RATE_LIMIT_WINDOW]
        if len(recent) >= RATE_LIMIT_MAX_REQUESTS:
            _rate_buckets[key] = recent
            return True
        recent.append(now_ts)
        _rate_buckets[key] = recent
        if len(_rate_buckets) > 10_000:
            expired = [bucket for bucket, stamps in _rate_buckets.items() if not stamps or now_ts - stamps[-1] >= RATE_LIMIT_WINDOW]
            for bucket in expired[:2_000]:
                _rate_buckets.pop(bucket, None)
        return False


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    if request.url.path.startswith("/api/") and rate_limited(client_identity(request), request.url.path):
        return JSONResponse({"detail": "طلبات كثيرة جدًا، حاول لاحقًا"}, status_code=429, headers={"Retry-After": str(RATE_LIMIT_WINDOW)})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    return response


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT 'محادثة جديدة',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_conversation
              ON messages(conversation_id, id);
            """
        )


init_db()


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=20000)
    conversation_id: Optional[str] = None
    temperature: float = Field(0.7, ge=0, le=2)


class NewConversation(BaseModel):
    title: str = Field("محادثة جديدة", min_length=1, max_length=120)


def create_conversation(title: str = "محادثة جديدة") -> str:
    conversation_id = str(uuid.uuid4())
    with db() as con:
        con.execute(
            "INSERT INTO conversations(id,title,created_at,updated_at) VALUES(?,?,?,?)",
            (conversation_id, title, now(), now()),
        )
    return conversation_id


def ensure_conversation(conversation_id: Optional[str]) -> str:
    if not conversation_id:
        return create_conversation()
    with db() as con:
        row = con.execute("SELECT id FROM conversations WHERE id=?", (conversation_id,)).fetchone()
    if not row:
        raise HTTPException(404, "المحادثة غير موجودة")
    return conversation_id


def history(conversation_id: str, limit: int = 30) -> list[dict]:
    with db() as con:
        rows = con.execute(
            "SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def call_ai(messages: list[dict], temperature: float) -> str:
    if not AI_API_KEY:
        raise HTTPException(
            503,
            "محرك الذكاء غير مُعد بعد. أضف AI_API_KEY كمتغير بيئي، ويمكنك تغيير AI_BASE_URL وAI_MODEL لمزودك.",
        )
    payload = {
        "model": AI_MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
        "temperature": temperature,
    }
    request = urllib.request.Request(
        f"{AI_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {AI_API_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "EX25-AI/2.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.loads(response.read().decode("utf-8"))
        answer = data["choices"][0]["message"]["content"]
        if not answer:
            raise ValueError("empty response")
        return answer.strip()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise HTTPException(502, f"مزود الذكاء أعاد خطأ {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise HTTPException(502, f"تعذر الاتصال بمحرك الذكاء: {exc}") from exc
    except (KeyError, IndexError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(502, "استجابة غير مفهومة من مزود الذكاء") from exc


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return HTML


@app.get("/health")
def health() -> dict:
    return {
        "ok": True,
        "name": APP_NAME,
        "ai_configured": bool(AI_API_KEY),
        "model": AI_MODEL,
        "base_url": AI_BASE_URL,
    }


@app.post("/api/conversations")
def new_conversation(body: NewConversation = NewConversation()) -> dict:
    conversation_id = create_conversation(body.title)
    return {"id": conversation_id, "title": body.title}


@app.get("/api/conversations")
def list_conversations() -> list[dict]:
    with db() as con:
        rows = con.execute(
            "SELECT id,title,created_at,updated_at FROM conversations ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str) -> dict:
    with db() as con:
        row = con.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
    if not row:
        raise HTTPException(404, "المحادثة غير موجودة")
    return {"conversation": dict(row), "messages": history(conversation_id, 200)}


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str) -> dict:
    with db() as con:
        cur = con.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
    if not cur.rowcount:
        raise HTTPException(404, "المحادثة غير موجودة")
    return {"ok": True}


@app.post("/api/chat")
async def chat(body: ChatRequest) -> dict:
    conversation_id = ensure_conversation(body.conversation_id)
    previous = history(conversation_id)
    with db() as con:
        con.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
            (conversation_id, "user", body.message, now()),
        )
        con.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now(), conversation_id))
    answer = await asyncio.to_thread(call_ai, previous + [{"role": "user", "content": body.message}], body.temperature)
    with db() as con:
        con.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
            (conversation_id, "assistant", answer, now()),
        )
        con.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now(), conversation_id))
    return {"conversation_id": conversation_id, "answer": answer, "model": AI_MODEL}


HTML = r'''<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EX25 AI — ACKERMAN</title><style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#121a2d;--line:#283653;--accent:#63e6be;--text:#e9eefb;--muted:#9aa8c7}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(135deg,#0b1020,#101b35);color:var(--text);font-family:system-ui,-apple-system,Segoe UI,Tahoma,sans-serif;height:100vh;display:flex}
.app{display:grid;grid-template-columns:280px 1fr;width:100%;max-width:1400px;margin:auto;height:100vh;max-height:950px;background:rgba(11,16,32,.92);border:1px solid var(--line);box-shadow:0 20px 80px #0008}
aside{border-left:1px solid var(--line);padding:18px;display:flex;flex-direction:column;gap:14px}.brand{font-size:23px;font-weight:800;color:var(--accent)}.sub{font-size:12px;color:var(--muted)}button{border:1px solid var(--line);background:#1a2743;color:var(--text);padding:10px 13px;border-radius:10px;cursor:pointer}button:hover{border-color:var(--accent)}.new{background:var(--accent);color:#07151a;font-weight:700}.list{overflow:auto;display:flex;flex-direction:column;gap:6px}.conv{text-align:right;background:transparent;width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.conv.active{border-color:var(--accent);background:#18364a}.main{display:flex;flex-direction:column;min-width:0}.top{padding:18px 24px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:center}.status{font-size:12px;color:var(--muted)}.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--accent);margin-left:6px}.messages{flex:1;overflow:auto;padding:28px;display:flex;flex-direction:column;gap:16px}.msg{max-width:850px;padding:14px 17px;border-radius:16px;line-height:1.8;white-space:pre-wrap;word-break:break-word}.user{align-self:flex-start;background:#203457}.assistant{align-self:flex-end;background:#172a2e;border:1px solid #2b5b59}.empty{text-align:center;color:var(--muted);margin:auto}.composer{padding:18px 24px;border-top:1px solid var(--line);display:flex;gap:10px}.composer textarea{flex:1;resize:none;min-height:54px;max-height:180px;background:#0e172a;color:var(--text);border:1px solid var(--line);border-radius:12px;padding:13px;font:inherit}.send{background:var(--accent);color:#07151a;font-weight:800;min-width:85px}@media(max-width:700px){.app{display:block}.app aside{display:none}.messages{padding:16px}.composer{padding:12px}.top{padding:14px 16px}}
</style></head><body><div class="app"><aside><div class="brand">EX25 AI</div><div class="sub">أكرمان — مساعدك الذكي الخاص</div><button class="new" onclick="newChat()">+ محادثة جديدة</button><div id="convs" class="list"></div></aside><main class="main"><header class="top"><div><b>ACKERMAN</b><div class="sub">مساعد ذكي قابل للتخصيص</div></div><div class="status"><span class="dot"></span><span id="model">جاري التحقق...</span></div></header><section id="messages" class="messages"><div class="empty">مرحبًا، أنا أكرمان.<br>اكتب رسالتك لنبدأ.</div></section><form class="composer" onsubmit="send(event)"><textarea id="input" placeholder="اكتب رسالتك هنا..." autofocus></textarea><button class="send">إرسال</button></form></main></div><script>
let current=null;const $=id=>document.getElementById(id);
async function api(url,opt={}){let r=await fetch(url,{headers:{'Content-Type':'application/json'},...opt});let d=await r.json();if(!r.ok)throw Error(d.detail||'حدث خطأ');return d}
async function boot(){try{let h=await api('/health');$('model').textContent=h.ai_configured?h.model:'المفتاح غير مضبوط';await loadConvs()}catch(e){$('model').textContent='غير متصل'}}
async function loadConvs(){let xs=await api('/api/conversations');$('convs').innerHTML=xs.map(x=>`<button class="conv ${x.id===current?'active':''}" onclick="openChat('${x.id}')">${esc(x.title)}</button>`).join('')}
async function newChat(){let x=await api('/api/conversations',{method:'POST',body:JSON.stringify({title:'محادثة جديدة'})});current=x.id;render([]);await loadConvs()}
async function openChat(id){let x=await api('/api/conversations/'+id);current=id;render(x.messages);await loadConvs()}
function render(ms){$('messages').innerHTML=ms.length?ms.map(m=>`<div class="msg ${m.role==='user'?'user':'assistant'}">${esc(m.content)}</div>`).join(''):'<div class="empty">مرحبًا، أنا أكرمان.<br>اكتب رسالتك لنبدأ.</div>';$('messages').scrollTop=$('messages').scrollHeight}
function esc(s){return s.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function send(e){e.preventDefault();let i=$('input'),text=i.value.trim();if(!text)return;i.value='';let box=$('messages');if(box.querySelector('.empty'))box.innerHTML='';box.innerHTML+=`<div class="msg user">${esc(text)}</div><div id="wait" class="msg assistant">أفكر...</div>`;box.scrollTop=box.scrollHeight;try{let x=await api('/api/chat',{method:'POST',body:JSON.stringify({message:text,conversation_id:current})});current=x.conversation_id;$('wait').outerHTML=`<div class="msg assistant">${esc(x.answer)}</div>`;await loadConvs()}catch(err){$('wait').outerHTML=`<div class="msg assistant">تعذر إكمال الطلب: ${esc(err.message)}</div>`}}
$('input').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();document.querySelector('form').requestSubmit()}});boot();
</script></body></html>'''

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("EX25_AI:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
