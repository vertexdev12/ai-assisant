"""Ob-havo (Open-Meteo: bepul, API kalitsiz). Natija LLM va /weather uchun tayyor matn ko'rinishida.

Eslatma: Open-Meteo bepul tarifi nokommersial foydalanish uchun. Kursdoshlar uchun bot — mos.
"""
import logging
import time

import aiohttp

from app.config import Settings

log = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
CACHE_TTL = 30 * 60  # soniya

WMO = {
    0: "ochiq osmon", 1: "asosan ochiq", 2: "qisman bulutli", 3: "bulutli",
    45: "tuman", 48: "qirovli tuman",
    51: "yengil shivalab yomg'ir", 53: "shivalab yomg'ir", 55: "kuchli shivalab yomg'ir",
    56: "muzlovchi shivalab yomg'ir", 57: "kuchli muzlovchi shivalab yomg'ir",
    61: "yengil yomg'ir", 63: "yomg'ir", 65: "kuchli yomg'ir",
    66: "muzlovchi yomg'ir", 67: "kuchli muzlovchi yomg'ir",
    71: "yengil qor", 73: "qor", 75: "kuchli qor", 77: "qor donalari",
    80: "yengil jala", 81: "jala", 82: "kuchli jala",
    85: "yengil qor jalasi", 86: "kuchli qor jalasi",
    95: "momaqaldiroq", 96: "momaqaldiroq va do'l", 99: "kuchli momaqaldiroq va do'l",
}


def _t(v: float) -> str:
    return f"{v:+.0f}°C"


def _aqi_label(aqi: float) -> str:
    if aqi <= 50:
        return "yaxshi"
    if aqi <= 100:
        return "o'rtacha"
    if aqi <= 150:
        return "sezgir odamlar uchun zararli"
    if aqi <= 200:
        return "zararli"
    return "juda zararli"


class WeatherService:
    def __init__(self, s: Settings):
        self.s = s
        self._cache: tuple[float, str] | None = None

    async def _get_json(self, url: str, params: dict) -> dict:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params) as resp:
                resp.raise_for_status()
                return await resp.json()

    async def get_summary(self) -> str | None:
        """Bugungi ob-havo xulosasi (matn) yoki None (o'chirilgan / olib bo'lmadi)."""
        if not self.s.weather_enabled:
            return None
        if self._cache and time.monotonic() - self._cache[0] < CACHE_TTL:
            return self._cache[1]
        try:
            text = await self._build()
        except Exception as e:  # noqa: BLE001 — ob-havo bo'lmasa ham ertalabki xabar ketaverishi kerak
            log.warning("Ob-havoni olib bo'lmadi: %s", e)
            return self._cache[1] if self._cache else None
        self._cache = (time.monotonic(), text)
        return text

    async def _build(self) -> str:
        s = self.s
        data = await self._get_json(FORECAST_URL, {
            "latitude": s.weather_lat,
            "longitude": s.weather_lon,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "hourly": "temperature_2m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                     "precipitation_sum,uv_index_max,weather_code",
            "timezone": s.timezone,
            "forecast_days": 1,
        })
        cur, daily, hourly = data["current"], data["daily"], data.get("hourly", {})
        lines = [
            f"Hozir: {_t(cur['temperature_2m'])} (his qilinishi {_t(cur['apparent_temperature'])}), "
            f"{WMO.get(cur['weather_code'], 'noma`lum')}, shamol {cur['wind_speed_10m']:.0f} km/soat",
        ]
        temps = hourly.get("temperature_2m") or []
        if len(temps) >= 21:
            lines.append(f"Kun davomida: 08:00 {_t(temps[8])}, 14:00 {_t(temps[14])}, 20:00 {_t(temps[20])}")
        day = (
            f"Bugun: {_t(daily['temperature_2m_min'][0])} … {_t(daily['temperature_2m_max'][0])}, "
            f"{WMO.get(daily['weather_code'][0], 'noma`lum')}"
        )
        prob, rain = daily.get("precipitation_probability_max", [None])[0], daily.get("precipitation_sum", [None])[0]
        if prob is not None:
            day += f", yog'in ehtimoli {prob:.0f}%"
        if rain:
            day += f", yog'in miqdori {rain:.1f} mm"
        uv = daily.get("uv_index_max", [None])[0]
        if uv is not None:
            day += f", UV indeks {uv:.0f}"
        lines.append(day)

        try:  # havo sifati — ixtiyoriy (Toshkent uchun foydali); xato bo'lsa o'tkazib yuboriladi
            air = await self._get_json(AIR_URL, {
                "latitude": s.weather_lat, "longitude": s.weather_lon,
                "current": "us_aqi,pm2_5", "timezone": s.timezone,
            })
            aqi, pm = air["current"].get("us_aqi"), air["current"].get("pm2_5")
            if aqi is not None:
                extra = f", PM2.5 {pm:.0f} µg/m³" if pm is not None else ""
                lines.append(f"Havo sifati: AQI {aqi:.0f} ({_aqi_label(aqi)}){extra}")
        except Exception as e:  # noqa: BLE001
            log.info("Havo sifati olinmadi: %s", e)
        return "\n".join(lines)
