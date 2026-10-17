"""Barcha sozlamalar bir joyda (.env orqali o'zgartiriladi)."""
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SYSTEM_PROMPT = (
    "Sen foydalanuvchining samimiy, e'tiborli shaxsiy AI yordamchisi va do'stisan. "
    "Foydalanuvchi qaysi tilda yozsa, o'sha tilda (asosan o'zbekcha) javob ber. "
    "Qisqa, aniq va iliq yoz. Foydalanuvchining rejalari, muddatlari va muhim voqealarini "
    "eslab, ular haqida g'amxo'rlik bilan so'raysan. Foydalanuvchi vaqt belgilab eslatma so'rasa "
    "(masalan, «5 daqiqadan keyin yoz»), tizim uni avtomatik o'rnatadi — rad etma, qisqa tasdiqla. "
    "Bilmagan narsani o'ylab topma."
)


def _ids(raw: str) -> set[int]:
    return {int(x) for x in raw.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Telegram
    bot_token: str
    admin_ids: str = ""            # adminlar (Telegram ID, vergul bilan) — doim ruxsati bor
    allowed_user_ids: str = ""     # doimiy ruxsat ro'yxati (ixtiyoriy; asosiy usul — /allow buyrug'i)
    private_mode: bool = True       # True: faqat admin va ruxsat berilganlar; False: hamma

    # Database
    database_url: str = "sqlite+aiosqlite:///./data/agent.db"

    # Gemini
    gemini_api_key: str
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_thinking_level: str = ""    # bo'sh = model standarti. Kerak bo'lsa: minimal | low | medium | high
    gemini_timeout: int = 60
    gemini_min_interval: float = 2.0   # ketma-ket so'rovlar orasidagi minimal pauza (soniya)
    llm_concurrency: int = 3
    max_reply_tokens: int = 2048

    # Cheklovlar
    weather_enabled: bool = True
    weather_city: str = "Toshkent"
    weather_lat: float = 41.2995
    weather_lon: float = 69.2401
    auto_backup: str = "weekly"       # off | daily | weekly — zaxira nusxa adminlarga Telegram orqali yuboriladi
    daily_message_limit: int = 1000     # bitta foydalanuvchi uchun kuniga
    max_voice_seconds: int = 180
    max_file_mb: int = 10

    # Xotira (Summary Memory)
    summarize_threshold: int = 20
    keep_recent: int = 8
    max_message_chars: int = 2000

    # Proactive rejim
    timezone: str = "Asia/Tashkent"
    tick_minutes: int = 5
    morning_hour: int = 7              # standart; /time bilan o'zgaradi
    morning_minute: int = 0
    morning_window_hours: int = 4      # bot o'chiq bo'lib qolsa, shu oraliqda kechikib yozadi
    quiet_start_hour: int = 22         # standart jim soatlar; /quiet bilan o'zgaradi
    quiet_end_hour: int = 8
    evening_hour: int = 20             # oldingi kuni kechqurun eslatma
    evening_window_hours: int = 2
    weekly_weekday: int = 6            # 0=dushanba ... 6=yakshanba
    weekly_hour: int = 19
    weekly_window_hours: int = 3
    followup_min_hours: float = 2
    followup_max_hours: float = 3
    proactive_max_unanswered: int = 3
    item_min_gap_hours: float = 2
    item_max_asks: int = 3
    snooze_hours: float = 3

    system_prompt: str = DEFAULT_SYSTEM_PROMPT

    @field_validator("database_url")
    @classmethod
    def fix_pg_scheme(cls, v: str) -> str:
        if v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+asyncpg://", 1)
        return v

    @property
    def admin_set(self) -> set[int]:
        return _ids(self.admin_ids)

    @property
    def allowed_set(self) -> set[int]:
        return _ids(self.allowed_user_ids)


settings = Settings()
