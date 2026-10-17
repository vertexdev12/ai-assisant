"""Google Gemini bilan ishlash (google-genai SDK, async): matn, ovoz, rasm, JSON."""
import asyncio
import logging
import time
from typing import Iterable

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings

log = logging.getLogger(__name__)

RETRY_CODES = {429, 500, 502, 503, 504}


class LLMError(Exception):
    """LLM javob bera olmadi (timeout, kvota, tarmoq va h.k.)."""


class NewItem(BaseModel):
    title: str = Field(description="Qisqa o'zbekcha nom, masalan: 'Laboratoriya ishini topshirish'")
    due: str | None = Field(default=None, description="YYYY-MM-DD yoki null")
    due_time: str | None = Field(default=None, description="HH:MM yoki null")
    repeat: str | None = Field(default=None, description="'daily' (har kuni), 'weekly' (har hafta) yoki null")
    weekday: int | None = Field(default=None, description="weekly uchun hafta kuni: 0=dushanba ... 6=yakshanba")
    remind_in_minutes: int | None = Field(default=None, description="'N daqiqa/soatdan keyin eslat/yoz' bo'lsa — daqiqada, aks holda null")
    remind_at: str | None = Field(default=None, description="Aniq vaqtda eslatish: 'YYYY-MM-DD HH:MM' (mahalliy vaqt) yoki null")


class Extraction(BaseModel):
    new_items: list[NewItem] = Field(default_factory=list)
    completed_ids: list[int] = Field(default_factory=list)
    dropped_ids: list[int] = Field(default_factory=list)


def _to_contents(messages: list[dict]) -> tuple[str, list[types.Content]]:
    """OpenAI-uslubidagi xabarlarni Gemini formatiga o'giradi (rollar almashinishi kafolatlanadi)."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns: list[list[str]] = []
    for m in messages:
        if m["role"] == "system":
            continue
        role = "user" if m["role"] == "user" else "model"
        if turns and turns[-1][0] == role:
            turns[-1][1] += "\n\n" + m["content"]
        else:
            turns.append([role, m["content"]])
    if not turns or turns[0][0] == "model":
        turns.insert(0, ["user", "(suhbat davomi)"])
    if turns[-1][0] == "model":  # Gemini 3.6+ oxirgi 'model' navbatini (prefill) rad etadi
        turns.append(["user", "(davom et)"])
    return system, [types.Content(role=r, parts=[types.Part(text=t)]) for r, t in turns]


class LLMService:
    def __init__(self, s: Settings):
        self.s = s
        self.client = genai.Client(api_key=s.gemini_api_key)
        self._sem = asyncio.Semaphore(s.llm_concurrency)
        self._rl_lock = asyncio.Lock()
        self._last_call = 0.0
        self.stats = {"calls": 0, "errors": 0, "rate_limited": 0}

    async def ping(self) -> bool:
        try:
            await self.client.aio.models.get(model=self.s.gemini_model)
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("Gemini modelini tekshirib bo'lmadi (%s): %s", self.s.gemini_model, e)
            return False

    async def diagnose(self) -> str:
        """Admin uchun: kalit qaysi modellarni ko'ra oladi va test so'rov natijasi (aniq xato matni bilan)."""
        lines = [f"Sozlangan model: {self.s.gemini_model}"]
        try:
            names = []
            pager = await self.client.aio.models.list()
            async for m in pager:
                acts = getattr(m, "supported_actions", None) or []
                if "generateContent" in acts and "gemini" in (m.name or ""):
                    names.append(m.name.replace("models/", ""))
            lines.append("Kalitingiz ko'ra oladigan modellar: " + (", ".join(sorted(names)[:30]) or "(ro'yxat bo'sh)"))
        except Exception as e:  # noqa: BLE001
            lines.append(f"Modellar ro'yxatini olib bo'lmadi: {type(e).__name__}: {str(e)[:300]}")
        try:
            resp = await self.client.aio.models.generate_content(
                model=self.s.gemini_model,
                contents="Faqat 'ok' deb javob ber.",
                config=types.GenerateContentConfig(max_output_tokens=300),
            )
            lines.append(f"Test so'rov: ✅ javob: {(resp.text or '(bo`sh)')[:80]}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"Test so'rov: ❌ {type(e).__name__}: {str(e)[:500]}")
        return "\n".join(lines)

    async def _throttle(self) -> None:
        """Bepul tarifning daqiqalik limitiga urilmaslik uchun so'rovlar orasida pauza."""
        async with self._rl_lock:
            wait = self._last_call + self.s.gemini_min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()

    async def _gen(self, messages: list[dict] | None = None, *, contents=None, system: str | None = None,
                   temperature: float, max_tokens: int, schema=None):
        if messages is not None:
            system, contents = _to_contents(messages)
        # Gemini 3.6+ da temperature/top_p/top_k eskirgan (kelajakda 400 xato) — yubormaymiz.
        # "thinking" tokenlari ham max_output_tokens ichida hisoblanadi, shuning uchun pastki chegara bor.
        cfg: dict = {
            "system_instruction": system or None,
            "max_output_tokens": max(max_tokens, 1500),
        }
        if self.s.gemini_thinking_level:
            try:
                cfg["thinking_config"] = types.ThinkingConfig(thinking_level=self.s.gemini_thinking_level)
            except Exception as e:  # noqa: BLE001
                log.warning("thinking_level o'rnatilmadi (%s): %s", self.s.gemini_thinking_level, e)
        if schema is not None:
            cfg["response_mime_type"] = "application/json"
            cfg["response_schema"] = schema
        config = types.GenerateContentConfig(**cfg)

        last_err: Exception | None = None
        async with self._sem:
            for attempt in range(3):
                await self._throttle()
                self.stats["calls"] += 1
                try:
                    return await asyncio.wait_for(
                        self.client.aio.models.generate_content(
                            model=self.s.gemini_model, contents=contents, config=config
                        ),
                        timeout=self.s.gemini_timeout,
                    )
                except asyncio.TimeoutError as e:
                    last_err = e
                    delay = 2 * (attempt + 1)
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    code = getattr(e, "code", None)
                    if code not in RETRY_CODES:
                        self.stats["errors"] += 1
                        raise LLMError(f"Gemini xatosi: {e}") from e
                    if code == 429:
                        self.stats["rate_limited"] += 1
                    delay = (3, 8, 15)[attempt] if code == 429 else 2 * (attempt + 1)
                await asyncio.sleep(delay)
        self.stats["errors"] += 1
        raise LLMError(f"Gemini javob bermadi: {last_err}")

    async def _chat(self, messages: list[dict], temperature: float = 0.7, max_tokens: int | None = None) -> str:
        resp = await self._gen(messages, temperature=temperature, max_tokens=max_tokens or self.s.max_reply_tokens)
        text = (resp.text or "").strip()
        if not text:
            raise LLMError("Gemini bo'sh javob qaytardi (filtr yoki limit)")
        return text

    # ---------- Suhbat ----------
    async def reply(self, context: list[dict]) -> str:
        return await self._chat(context, temperature=0.8)

    async def proactive_message(
        self, first_name: str | None, context: list[dict], kind: str, focus_text: str, now_str: str
    ) -> str:
        """kind: morning | followup | evening | weekly. Bot suhbatni o'zi boshlaydi."""
        name = first_name or "do'stim"
        focus = focus_text or "(muddatli yoki muhim reja yo'q)"
        tasks = {
            "morning": (
                f"Hozir ertalab ({now_str}). Foydalanuvchi ({name}) kunini boshlayapti. "
                "Iliq salom ber. Agar MA'LUMOT ichida OB-HAVO bo'lsa, undan qisqa xulosa va AMALIY maslahat ber: "
                "nima kiyish (sovuq bo'lsa qalin kiyinishni; kun davomida harorat farqi katta bo'lsa qatlamli "
                "kiyinishni; issiq bo'lsa yengil kiyim, ko'proq suv va quyoshdan himoya), yomg'ir yoki qor bo'lsa "
                "soyabon va erta yo'lga chiqish, kuchli shamolda ehtiyot bo'lish, havo sifati yomon bo'lsa niqob "
                "taqish va ochiq havoda kamroq bo'lish. Faqat berilgan ma'lumotdan foydalan, raqamlarni o'zgartirma "
                "va hech narsa to'qima. OB-HAVO bo'lmasa, ob-havo haqida gapirma. "
                "So'ng bugungi/ertangi rejalarni eslat (muddati o'tganlari bajarildimi — so'ra); reja yo'q bo'lsa, "
                "xulosadagi mavzulardan birini eslab, kuniga ko'tarinki kayfiyat tila. "
                "3-5 gap, ro'yxatsiz, oxirida bitta oddiy savol."
            ),
            "followup": (
                f"Hozir {now_str}. Oxirgi suhbatdan beri bir necha soat o'tdi. Foydalanuvchi ({name}) "
                "bilan suhbatni o'zing davom ettir. Quyidagi diqqat markazidagi rejalar haqida "
                "tabiiy, bosimsiz so'ra (masalan: 'kecha laboratoriyang bor edi, topshirdingmi?'). "
                "Reja yo'q bo'lsa, xulosa yoki oxirgi suhbatdagi mavzudan birini so'ra yoki kuni qanday "
                "o'tayotganini bil. 1-3 gap, faqat BITTA savol. Avvalgi xabarlaringni takrorlama."
            ),
            "evening": (
                f"Hozir kech ({now_str}). Ertangi kun uchun eslatma: quyidagi ERTANGI rejalar haqida iliq "
                f"qilib eslat, tayyorgarligini so'ra va omad tila ({name} uchun). 2-3 gap."
            ),
            "reminder": (
                f"Foydalanuvchi ({name}) aynan hozir shu haqida eslatishni so'ragan edi (yuqoridagi MA'LUMOT). "
                "Qisqa, iliq eslatma yoz (1-2 gap). Savol berish shart emas."
            ),
            "weekly": (
                f"Hozir hafta oxiri ({now_str}). {name} uchun haftaning qisqa xulosasini yoz: "
                "nimalar bajarilganini maqta (aniq ayt), nimalar qolganini va kelasi haftadagi muhim "
                "narsalarni eslat. Oxirida iliq qilib so'ra: 'Bu hafta o'zing qanday his qilding?'. "
                "3-6 gap, ro'yxat ishlatma."
            ),
        }
        instruction = {
            "role": "user",
            "content": (
                f"[TIZIM KO'RSATMASI — foydalanuvchi yozmagan] {tasks[kind]}\n\n"
                f"MA'LUMOT:\n{focus}\n\n"
                "Ko'rsatma haqida gapirma, 'AI' ekaningni eslatma. Faqat xabar matnini yoz."
            ),
        }
        return await self._chat(context + [instruction], temperature=0.9, max_tokens=400)

    async def summarize(self, previous_summary: str, messages: Iterable) -> str:
        transcript = "\n".join(
            f"{'Foydalanuvchi' if m.role == 'user' else 'Yordamchi'}: {m.content[:800]}"
            for m in messages
        )
        prompt = (
            "Quyida foydalanuvchi bilan suhbat parchasi va (agar bor bo'lsa) oldingi xulosa berilgan. "
            "Ularni BITTA yangilangan xulosaga birlashtir (maksimum 150 so'z, o'zbek tilida). "
            "Faqat uzoq muddat muhim narsalarni saqla: ism, qiziqishlar, o'qish/ish, rejalar, "
            "muammolar, hal bo'lmagan masalalar, istaklar. Salomlashish va mayda gaplarni tashlab ket. "
            "Faqat xulosa matnini yoz.\n\n"
            f"OLDINGI XULOSA:\n{previous_summary or '(yoq)'}\n\n"
            f"YANGI SUHBAT:\n{transcript}"
        )
        return await self._chat([{"role": "user", "content": prompt}], temperature=0.2, max_tokens=400)

    # ---------- Reja ajratish ----------
    async def extract_items(
        self, user_text: str, last_assistant_text: str | None, open_items: list, now_str: str
    ) -> Extraction:
        listing = "\n".join(
            f"- id={i.id}: {i.title} (muddat: {i.due_date or 'noma`lum'}"
            f"{', takroriy: ' + i.repeat if i.repeat else ''})"
            for i in open_items
        ) or "(bo'sh)"
        prompt = (
            f"Hozirgi mahalliy vaqt: {now_str}.\n"
            "Foydalanuvchining xabaridan REJA / VOQEA / VAZIFA / ODATlarni ajrat (imtihon, laboratoriya, "
            "uchrashuv, topshiriq, to'lov, safar, ish muddati, takroriy odat va h.k.). "
            "Oddiy suhbat, savol va fikrlarni qo'shma.\n\n"
            f"MAVJUD OCHIQ RO'YXAT:\n{listing}\n\n"
            "QOIDALAR:\n"
            "- new_items: faqat YANGI narsalar; ro'yxatdagi bilan bir xil bo'lsa qo'shma. "
            "due — YYYY-MM-DD ('ertaga', 'dushanba', 'kelasi hafta' kabilarni hozirgi sanadan hisobla), "
            "bilinmasa null. due_time — HH:MM yoki null.\n"
            "- Takroriy: 'har kuni ...' -> repeat='daily'; 'har dushanba ...' -> repeat='weekly', weekday=0 "
            "(0=dushanba ... 6=yakshanba). Takroriy bo'lmasa repeat=null.\n"
            "- Vaqtli eslatma: 'N daqiqadan/soatdan keyin yoz / eslat / xabar ber' -> remind_in_minutes=N (daqiqada); "
            "'ertaga soat 15:00 da eslat' -> remind_at='YYYY-MM-DD 15:00' (mahalliy vaqt). "
            "title — nimani eslatish kerak (aytilmagan bo'lsa 'Eslatma').\n"
            "- completed_ids: foydalanuvchi bajardim/topshirdim/tugatdim degan ro'yxat id'lari "
            "(yordamchining oldingi savoli kontekstiga qara).\n"
            "- dropped_ids: bekor bo'ldi / endi kerak emas / to'xtatdim degan id'lar.\n"
            "- Hech narsa bo'lmasa, hamma ro'yxatlar bo'sh bo'lsin.\n\n"
            f"YORDAMCHINING OLDINGI XABARI: {last_assistant_text or '(yo`q)'}\n"
            f"FOYDALANUVCHI XABARI: {user_text}"
        )
        resp = await self._gen(
            [{"role": "user", "content": prompt}], temperature=0.1, max_tokens=700, schema=Extraction
        )
        parsed = getattr(resp, "parsed", None)
        if isinstance(parsed, Extraction):
            return parsed
        try:
            return Extraction.model_validate_json(resp.text or "{}")
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"Extraction JSON noto'g'ri: {e}") from e

    # ---------- Multimodal ----------
    async def transcribe(self, data: bytes, mime: str) -> str:
        contents = [types.Content(role="user", parts=[
            types.Part.from_bytes(data=data, mime_type=mime),
            types.Part(text=(
                "Bu ovozli xabarni so'zma-so'z matnga aylantir. Qaysi tilda gapirilgan bo'lsa, shu tilda yoz "
                "(o'zbek, rus yoki ingliz). Faqat matnning o'zini yoz, izoh qo'shma."
            )),
        ])]
        resp = await self._gen(contents=contents, temperature=0.0, max_tokens=1024)
        text = (resp.text or "").strip()
        if not text:
            raise LLMError("Ovoz tushunarsiz yoki bo'sh")
        return text

    async def describe_image(self, data: bytes, mime: str, caption: str | None) -> str:
        contents = [types.Content(role="user", parts=[
            types.Part.from_bytes(data=data, mime_type=mime),
            types.Part(text=(
                "Rasmda nima borligini 2-5 gapda o'zbek tilida tasvirla. Agar rasmda matn, jadval, dars jadvali, "
                "topshiriq, sana yoki vaqt bo'lsa, ularni ANIQ ko'chirib yoz. "
                + (f"Foydalanuvchi izohi: {caption}" if caption else "")
            )),
        ])]
        resp = await self._gen(contents=contents, temperature=0.2, max_tokens=700)
        text = (resp.text or "").strip()
        if not text:
            raise LLMError("Rasm tasvirlanmadi")
        return text
