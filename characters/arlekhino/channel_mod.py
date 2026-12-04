# ==================== ОФОРМЛЕНИЕ КАНАЛА ====================
import io
import json
from urllib.request import Request, urlopen

# ===== НАСТРОЙКИ КАНАЛА =====
CHANNEL_ID = -1003912708198 # ID канала персонажа

# ===== СОХРАНЕНИЕ СОСТОЯНИЯ =====
def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)

    temp = path.with_suffix(".tmp")

    temp.write_text(
        json.dumps(state, ensure_ascii=False),
        encoding="utf-8"
    )

    temp.replace(path)

# ===== ОБРАБОТКА АВАТАРА =====
def valid_photo(url):
    return (
        isinstance(url, str)
        and url.startswith("https://")
    )

def set_photo(bot, channel_id, url):
    from PIL import Image, ImageOps 

    request = Request(
        url, headers={"User-Agent": "Mozilla/5.0"}
    )

    with urlopen(request, timeout=10) as response:
        data = response.read(10 * 1024 * 1024 + 1)

    if len(data) > 10 * 1024 * 1024:
        raise ValueError("Фото превышает 10 МБ")

    with Image.open(io.BytesIO(data)) as original:
        photo = ImageOps.fit(
            ImageOps.exif_transpose(original).convert("RGB"),
            (640, 640)
        )

        with io.BytesIO() as stream:
            photo.save(stream, format="JPEG", quality=92)
            stream.seek(0)
            stream.name = "channel.jpg"

            bot.set_chat_photo(channel_id, stream)

# ===== СМЕНА ФАЗЫ КАНАЛА =====
def sync(bot, phase, names, photos, path):
    """Меняет оформление и хранит данные для его возврата."""
    channel_id = CHANNEL_ID

    if path.exists():
        state = json.loads(
            path.read_text(encoding="utf-8")
        )

        if state["channel_id"] != channel_id:
            raise ValueError(
                "Журнал относится к другому каналу"
            )

    elif phase == 2:
        fields = {}

        for key, values, valid in (
            (
                "title",
                names,
                lambda v: (
                    isinstance(v, str)
                    and bool(v.strip())
                    and len(v) <= 128
                )
            ),
            ("photo", photos, valid_photo)
        ):
            first = values.get(1)
            second = values.get(2)

            if (
                valid(first)
                and valid(second)
                and first != second
            ):
                fields[key] = {
                    "first": first,
                    "second": second,
                    "done": 0
                }

        if not fields:
            return

        state = {
            "channel_id": channel_id,
            "fields": fields
        }

        save_state(path, state)

    else:
        return

    for key, item in state["fields"].items():
        if item["done"] == phase:
            continue

        value = item[
            "second" if phase == 2 else "first"
        ]

        item["done"] = 0
        save_state(path, state)

        try:
            if key == "title":
                if bot.get_chat(channel_id).title != value:
                    bot.set_chat_title(channel_id, value)

            else:
                set_photo(bot, channel_id, value)

        except Exception as error:
            print(f"Ошибка смены {key} канала: {error}")
            continue

        item["done"] = phase
        save_state(path, state)

    if phase == 1 and all(
        item["done"] == 1
        for item in state["fields"].values()
    ):
        path.unlink(missing_ok=True)

# ===== УДАЛЕНИЕ СЛУЖЕБНЫХ ЗАПИСЕЙ =====
def cleanup(bot, message):
    channel_id = CHANNEL_ID
    if (
        message.chat.id != channel_id
        or message.chat.type != "channel"
    ):
        return

    if message.content_type not in (
        "new_chat_title", "new_chat_photo"
    ):
        return

    try:
        bot.delete_message(
            channel_id, message.message_id
        )

    except Exception as error:
        print(
            f"Ошибка удаления служебной записи канала: {error}"
        )