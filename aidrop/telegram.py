import time, json, logging
import requests

log = logging.getLogger("telegram")

class SendAmbiguous(Exception):
    """Таймаут при отправке: пост мог уйти. Повторять нельзя (риск дубля)."""

def _call(method, payload, token):
    return requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=30)

def send(text, chat_id, token, retries=3):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
    for attempt in range(retries):
        try:
            r = _call("sendMessage", payload, token)
        except requests.Timeout:
            raise SendAmbiguous("timeout при sendMessage")
        except requests.ConnectionError:
            time.sleep(3 * (attempt + 1)); continue   # соединение не установлено — безопасно повторить
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code == 200 and j.get("ok"):
            return j["result"]["message_id"]
        if r.status_code == 429:
            time.sleep(min(int(j.get("parameters", {}).get("retry_after", 5)), 30)); continue
        if r.status_code >= 500:
            raise SendAmbiguous(f"HTTP {r.status_code}")
        raise RuntimeError(f"Telegram отклонил сообщение: {r.status_code} {j.get('description')}")
    raise RuntimeError("Telegram: исчерпаны попытки")

def alert(text, token, admin_chat_id):
    """Уведомление владельцу. Сбой уведомления не должен ронять основной запуск."""
    if not (token and admin_chat_id): return
    try:
        _call("sendMessage", {"chat_id": admin_chat_id, "text": "⚠️ AI Drop bot\n" + text[:3500]}, token)
    except Exception as e:
        log.error("alert failed: %s", e)


def check(token, channel, admin):
    """Диагностика без публикации в канал: бот жив, он админ канала, личное сообщение доходит."""
    ok = True
    me = _call("getMe", {}, token).json()
    print("getMe:", "OK @" + me["result"]["username"] if me.get("ok") else f"ОШИБКА {me.get('description')}")
    if not me.get("ok"): return False
    m = _call("getChatMember", {"chat_id": channel, "user_id": me["result"]["id"]}, token).json()
    if m.get("ok"):
        r = m["result"]
        can = r.get("can_post_messages", r.get("status") == "creator")
        print(f"канал {channel}: статус бота {r['status']}, право публиковать: {can}")
        ok = ok and r["status"] in ("administrator", "creator") and bool(can)
    else:
        print(f"канал {channel}: ОШИБКА {m.get('description')}"); ok = False
    if admin:
        a = _call("sendMessage", {"chat_id": admin, "text": "✅ AI Drop bot: тест уведомлений"}, token).json()
        print("личное сообщение:", "OK" if a.get("ok") else f"ОШИБКА {a.get('description')}")
        ok = ok and a.get("ok", False)
    else:
        print("ADMIN_CHAT_ID не задан"); ok = False
    return ok


class TGError(Exception): pass

# Методы, которые безопасно повторить при обрыве соединения (не создают сообщений в чатах).
# sendMessage/sendPhoto сюда НЕ входят: обрыв мог прийти уже после доставки, повтор дал бы дубль.
RETRY_SAFE = {"getUpdates", "answerCallbackQuery", "editMessageReplyMarkup", "setMyCommands", "deleteWebhook", "getMe"}

def api(token, method, payload=None, files=None):
    """Вызов Bot API; возвращает result или бросает TGError. files — для загрузки фото (multipart).
    Для безопасных методов обрыв связи (ConnectionResetError и т.п.) повторяется 3 раза, затем TGError."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    attempts = 3 if method in RETRY_SAFE else 1
    for attempt in range(attempts):
        try:
            if files:
                data = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in (payload or {}).items()}
                r = requests.post(url, data=data, files=files, timeout=90)
            else:
                r = requests.post(url, json=payload or {}, timeout=40)
            break
        except requests.RequestException as e:
            if attempts == 1: raise                      # как раньше: небезопасный метод не повторяем
            log.warning("%s: %s (попытка %d из %d)", method, type(e).__name__, attempt + 1, attempts)
            if attempt == attempts - 1: raise TGError(f"{method}: сеть {type(e).__name__}")
            time.sleep(2 * (attempt + 1))
    try:
        j = r.json()
    except ValueError:
        raise TGError(f"{method}: HTTP {r.status_code}")
    if not j.get("ok"):
        raise TGError(f"{method}: {j.get('description')}")
    return j["result"]
