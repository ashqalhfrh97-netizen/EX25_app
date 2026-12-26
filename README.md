# EX25 AI — ACKERMAN

مساعد ذكي عربي بواجهة ويب وذاكرة محادثات SQLite، مبني داخل ملف Python واحد.

## التشغيل

```bash
pip install -r requirements.txt
AI_API_KEY="ضع_المفتاح_في_بيئة_التشغيل" uvicorn EX25_AI:app --host 0.0.0.0 --port 8000
```

افتح `http://localhost:8000`.

## إعداد مزود الذكاء

التطبيق يستخدم واجهة OpenAI-compatible، ولذلك يمكن تشغيله مع OpenAI أو OpenRouter أو أي مزود يدعم `POST /chat/completions`:

- `AI_API_KEY`: مفتاح المزود، يُضبط في بيئة التشغيل فقط.
- `AI_BASE_URL`: افتراضيًا `https://api.openai.com/v1`.
- `AI_MODEL`: افتراضيًا `gpt-4o-mini`.
- `AI_SYSTEM_PROMPT`: شخصية أكرمان، ويمكن تخصيصها.
- `DATA_DIR`: مكان قاعدة البيانات، افتراضيًا `./data`.
- `ALLOWED_ORIGINS`: قائمة Origins مفصولة بفواصل، افتراضيًا `http://localhost:8000`؛ لا تستخدم `*` في الإنتاج.
- `RATE_LIMIT_WINDOW_SECONDS`: نافذة تحديد الطلبات، افتراضيًا 60 ثانية.
- `RATE_LIMIT_MAX_REQUESTS`: الحد الأقصى لطلبات API من المصدر نفسه داخل النافذة، افتراضيًا 60.

لا تضع المفتاح في GitHub أو داخل `EX25_AI.py`.

## الواجهات

- `GET /` واجهة المحادثة.
- `GET /health` فحص الحالة والإعداد.
- `GET /api/conversations` قائمة المحادثات.
- `POST /api/conversations` إنشاء محادثة.
- `GET /api/conversations/{id}` قراءة محادثة.
- `POST /api/chat` إرسال رسالة واستلام الرد.
- `DELETE /api/conversations/{id}` حذف محادثة.
