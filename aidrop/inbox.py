"""Входящие апдейты Telegram через Cloudflare Worker (этап 2).
Worker принимает webhook, кладёт апдейт в очередь D1 и запускает workflow; здесь мы очередь забираем и подтверждаем.
Если WORKER_URL / QUEUE_SECRET не заданы, бот работает по-старому (getUpdates)."""
import logging
import requests
from . import config as C, telegram as TG

log = logging.getLogger("inbox")

class InboxError(Exception): pass

class Inbox:
    def __init__(self, url, secret, session=None):
        self.url, self.secret, self.http = url.rstrip("/"), secret, session or requests
        self.headers = {"Authorization": f"Bearer {secret}"}

    def fetch(self):
        """Список апдейтов по возрастанию update_id (до 50 за раз)."""
        try:
            r = self.http.get(self.url + "/queue", headers=self.headers, timeout=20)
            if r.status_code != 200: raise InboxError(f"очередь: HTTP {r.status_code}")
            return r.json()["updates"]
        except (requests.RequestException, ValueError, KeyError) as e:
            raise InboxError(f"очередь: {type(e).__name__}")

    def ack(self, ids):
        try:
            r = self.http.post(self.url + "/ack", headers=self.headers, json={"ids": list(ids)}, timeout=20)
            if r.status_code != 200: raise InboxError(f"ack: HTTP {r.status_code}")
        except requests.RequestException as e:
            raise InboxError(f"ack: {type(e).__name__}")

    def set_lang(self, lang):
        """Сообщаем Worker язык интерфейса, чтобы его «Принял» совпадал с языком бота."""
        try:
            r = self.http.post(self.url + "/lang", headers=self.headers, json={"lang": lang}, timeout=20)
            if r.status_code != 200: raise InboxError(f"lang: HTTP {r.status_code}")
        except requests.RequestException as e:
            raise InboxError(f"lang: {type(e).__name__}")

def from_env():
    url, secret = (C.env("WORKER_URL") or "").strip(), (C.env("QUEUE_SECRET") or "").strip()
    return Inbox(url, secret) if url and secret else None

def check(token):
    """Диагностика: webhook у Telegram и очередь в Worker. Секреты не печатаются."""
    ok = True
    info = TG.api(token, "getWebhookInfo", {})
    print("webhook:", info.get("url") or "не задан", "| ждут доставки:", info.get("pending_update_count"),
          "| последняя ошибка:", info.get("last_error_message") or "нет")
    ib = from_env()
    if not ib:
        print("очередь: WORKER_URL / QUEUE_SECRET не заданы (бот читает сообщения через getUpdates)"); return False
    try:
        print("очередь:", len(ib.fetch()), "апдейтов ждут обработки")
    except InboxError as e:
        print("очередь: ОШИБКА", e); ok = False
    return ok and bool(info.get("url"))

def set_webhook(token):
    base, secret = (C.env("WORKER_URL") or "").strip().rstrip("/"), (C.env("WEBHOOK_SECRET") or "").strip()
    if not base or not secret: print("нужны WORKER_URL и WEBHOOK_SECRET"); return False
    TG.api(token, "setWebhook", {"url": base + "/telegram", "secret_token": secret,
                                 "allowed_updates": ["message", "callback_query"], "drop_pending_updates": False})
    print("webhook установлен:", base + "/telegram"); return True

def delete_webhook(token):
    TG.api(token, "deleteWebhook", {"drop_pending_updates": False})
    print("webhook снят (вернуть опрос getUpdates: удалите секрет WORKER_URL в GitHub)"); return True
