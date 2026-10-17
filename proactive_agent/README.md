# Proactive AI Agent (Telegram + Gemini)

Rejalaringni eslab qolib, ertalab va kun davomida o'zi yozib turadigan shaxsiy AI yordamchi.

## Ishga tushirish
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env    # BOT_TOKEN va GEMINI_API_KEY ni kiriting
python main.py
```

## Imkoniyatlar
- Har bir foydalanuvchiga alohida xotira + eski xabarlarni xulosalash
- Matn, ovozli xabar va rasm (Gemini multimodal)
- Rejalarni avtomatik ajratish ("ertaga laboratoriya", "har kuni 5 km yugurish", "har dushanba hisobot")
- Ertalabki xabar, 2–3 soatlik follow-up, oldingi kuni kechqurun eslatma, yakshanba hafta xulosasi + kayfiyat
- Inline tugmalar: ✅ Bajardim / ⏰ Keyinroq / ❌ Bekor
- Moslashuvchan vaqt: foydalanuvchi odatda qaysi soatda yozishini o'rganadi
- Xarajatdan himoya: kunlik limit, so'rovlar oralig'i, qayta urinishlar; /stats (admin)
- Yopiq rejim: ALLOWED_USER_IDS

## Buyruqlar
/start, /plans, /done <raqam>, /time 07:30, /quiet 22-08, /settings, /proactive on|off, /reset, /myid, /stats (admin)

## Railway
Variables: BOT_TOKEN, GEMINI_API_KEY, GEMINI_MODEL, DATABASE_URL (Postgres), TIMEZONE, ADMIN_IDS, ALLOWED_USER_IDS.
Replicas = 1. Jadvallar o'zgargan bo'lsa (yangilanishdan keyin) — eski bazani tozalang.
