"""Inline tugmalar: ✅ Bajardim / ⏰ Keyinroq / ❌ Bekor (callback_data: i:<d|s|x>:<item_id>)."""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.database import Item


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def item_keyboard(items: list[Item]) -> InlineKeyboardMarkup | None:
    items = items[:3]
    if not items:
        return None
    rows = []
    for it in items:
        if len(items) == 1:
            rows.append([_btn("✅ Bajardim", f"i:d:{it.id}"), _btn("⏰ Keyinroq", f"i:s:{it.id}"),
                         _btn("❌ Bekor", f"i:x:{it.id}")])
        else:
            short = it.title if len(it.title) <= 18 else it.title[:17] + "…"
            rows.append([_btn(f"✅ {short}", f"i:d:{it.id}"), _btn("⏰", f"i:s:{it.id}"),
                         _btn("❌", f"i:x:{it.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def strip_item_rows(markup: InlineKeyboardMarkup | None, item_id: int) -> InlineKeyboardMarkup | None:
    """Bosilgan reja qatorini klaviaturadan olib tashlaydi; qator qolmasa None."""
    if not markup:
        return None
    suffix = f":{item_id}"
    rows = [
        row for row in markup.inline_keyboard
        if not any((b.callback_data or "").startswith("i:") and (b.callback_data or "").endswith(suffix) for b in row)
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
