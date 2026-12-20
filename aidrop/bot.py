"""Интерактивная часть: команды владельца, черновики с кнопками, правки. Транспорт (опрос getUpdates)
отделён от логики: handle_update принимает готовый update и словарь состояния."""
import re, json, html, time, logging, datetime as dt
from dataclasses import dataclass
from typing import Callable
from . import config as C, telegram as TG, pipeline as P, llm, state as ST, inbox as IB, limits as LIM, editor as ED, i18n as I

log = logging.getLogger("bot")

HELP = I.t("ru", "help")                 # (для совместимости; реальные тексты берутся через I.t по языку из state["lang"])
MENU = I.menu("ru")
CANON = {"auto_post", "stop_auto_post", "new_post", "status", "help", "start"}
# старые имена команд (до f14) продолжают работать; режима черновиков больше нет, create_post = автопосты
ALIASES = {"make_full_post": "auto_post", "stop_full_post": "stop_auto_post", "create_post": "auto_post",
           "stop_create_post": "stop_auto_post", "newpost": "new_post"}
NO_SLASH = {"auto_post", "stop_auto_post", "make_full_post", "stop_full_post", "create_post", "stop_create_post"}   # понимаем и без «/»
PHOTO_LIMIT = 1024               # максимум символов подписи к фото в Telegram (для ботов)
TEXT_LIMIT = 4000                # текстовое сообщение (лимит Telegram — 4096)

@dataclass
class Ctx:
    s: dict                 # состояние (state.json)
    api: Callable           # (method, payload) -> result
    channel: str
    owner: str
    ask: Callable           # LLM -> dict
    link_check: Callable
    build: Callable         # () -> {"cand","fields","text","post"} | None  (новый пост, без дневного лимита)
    fetch: Callable = None  # (item) -> текст источника; None = настоящий загрузчик
    ask_write: Callable = None   # LLM с повышенной «творческой» температурой для текстов; None = обычный ask
    image: Callable = None       # (built) -> JPEG-байты | None; None = без картинок
    inbox: object = None         # очередь Worker (inbox.Inbox); None = читаем getUpdates
    build_topic: Callable = None # (тема) -> {"cand","fields","text","post"} | None  (пост по теме владельца, /new_post)

def L(ctx):
    """Язык интерфейса бота (команда /lang)."""
    return ctx.s.get("lang", C.DEFAULT_LANG)

def parse_command(text):
    """'/new post', '/auto_post@bot', 'stop auto post', старое '/make_full_post' -> 'new_post', 'auto_post', 'stop_auto_post' …"""
    raw = (text or "").strip()
    slash = raw.startswith("/")
    t = re.sub(r"@\w+", "", raw.lstrip("/").lower())
    t = re.sub(r"[\s_\-]+", "_", t).strip("_")
    canon = ALIASES.get(t, t)
    if canon in CANON and (slash or t in NO_SLASH):
        return canon
    return None

_LANG_ALIASES = {"ru": "ru", "rus": "ru", "russian": "ru", "русский": "ru", "en": "en", "eng": "en", "english": "en", "английский": "en"}

def parse_lang(text):
    """'/lang' -> 'pick' (показать выбор); '/lang en', '/lang_en', '/lang@bot English' -> 'en'; не про язык -> None."""
    m = re.match(r"^/lang(?:@\w+)?(?:[\s_]+(\w+))?\s*$", (text or "").strip().lower())
    if not m: return None
    return _LANG_ALIASES.get(m.group(1) or "", "pick")

def say(ctx, text, **kw):
    return ctx.api("sendMessage", {"chat_id": ctx.owner, "text": text, **kw})

def keyboard(did, lang="ru", post_lang="ru"):
    """Кнопки под черновиком. lang — язык интерфейса; post_lang — язык поста (кнопка перевода ведёт на другой язык)."""
    edit = [{"text": I.t(lang, "btn_edit"), "callback_data": f"edit:{did}"},
            {"text": I.t(lang, "btn_to_ru" if post_lang == "en" else "btn_to_en"), "callback_data": f"tr:{did}"}]
    return {"inline_keyboard": [[{"text": I.t(lang, "btn_pub"), "callback_data": f"pub:{did}"},
                                 {"text": I.t(lang, "btn_redo"), "callback_data": f"redo:{did}"}], edit]}

# ---------- отправка поста ----------
def send_post(ctx, chat_id, post, photo, reply_markup=None):
    """Отправляет пост БЕЗ предпросмотра ссылок. photo: bytes (загрузить) | file_id (str) | None.
    Пост с картинкой уходит одним сообщением (подпись до 1024 символов); длиннее — картинка и текст отдельно.
    Возвращает (message_id сообщения с кнопками, file_id картинки или None)."""
    fid = None
    if photo is not None:
        files = {"photo": ("post.jpg", photo, "image/jpeg")} if isinstance(photo, bytes) else None
        base = {"chat_id": chat_id} if files else {"chat_id": chat_id, "photo": photo}
        short = P.visible_len(post) <= 1024
        payload = {**base, **({"caption": post, "parse_mode": "HTML"} if short else {}),
                   **({"reply_markup": reply_markup} if (reply_markup and short) else {})}
        try:
            res = ctx.api("sendPhoto", payload, files)
            fid = _file_id(res, photo)
            if short:
                return res["message_id"], fid
        except TG.TGError as e:
            log.warning("не удалось отправить картинку (%s) — отправляю текстом", e); fid = None
    payload = {"chat_id": chat_id, "text": post, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
    if reply_markup: payload["reply_markup"] = reply_markup
    return ctx.api("sendMessage", payload)["message_id"], fid

def _file_id(res, photo):
    sizes = res.get("photo") if isinstance(res, dict) else None
    if sizes: return sizes[-1]["file_id"]
    return photo if isinstance(photo, str) else None

# ---------- черновики ----------
def deliver_draft(ctx, built, counted=True, new_history=True):
    s, cand = ctx.s, built["cand"]
    s["draft_seq"] += 1
    did = f"d{s['draft_seq']}"
    photo = built.get("photo")
    if photo is None and ctx.image:
        try: photo = ctx.image(built)
        except Exception as e:
            log.warning("картинка не создана: %s", e); photo = None
    mid, fid = send_post(ctx, ctx.owner, built["post"], photo, keyboard(did, L(ctx), built["fields"].get("lang", "ru")))
    s["drafts"][did] = {"item": {k: cand.get(k) for k in ("id", "url", "urls", "title", "category", "source", "kind")},
                        "fields": built["fields"], "text": built["text"][:9000],
                        "post": built["post"], "photo": fid, "img_source": built.get("image_source"),
                        "status": "pending", "review_msg": mid, "ts": ST.now_utc().isoformat()}
    if new_history:
        s["published"].append({"id": cand["id"], "url": cand["url"], "title": cand["title"], "category": cand["category"],
                               "ts": ST.now_utc().isoformat(), "message_id": None, "status": "proposed",
                               "counted": counted, "draft": did, "style": built["fields"].get("style"),
                               **({"urls": cand["urls"]} if cand.get("urls") else {})})
    else:
        for p in s["published"]:
            if p.get("id") == cand["id"]: p["draft"] = did
    return did

def _publish(ctx, did, d):
    if not d.get("post"):
        say(ctx, I.t(L(ctx), "old_draft")); return
    try:
        mid, _ = send_post(ctx, ctx.channel, d["post"], d.get("photo"))
    except TG.TGError as e:
        say(ctx, I.t(L(ctx), "publish_fail", err=e)); return
    d["status"] = "published"
    for p in ctx.s["published"]:
        if p.get("draft") == did: p["message_id"] = mid; p["status"] = "published"
    try: ctx.api("editMessageReplyMarkup", {"chat_id": ctx.owner, "message_id": d["review_msg"], "reply_markup": {"inline_keyboard": []}})
    except TG.TGError: pass
    say(ctx, I.t(L(ctx), "published_ok"), reply_to_message_id=d["review_msg"])

def _ask_redo(ctx, did, d):
    d["status"] = "rework"
    ctx.s["awaiting"] = {"draft": did}
    try: ctx.api("editMessageReplyMarkup", {"chat_id": ctx.owner, "message_id": d["review_msg"], "reply_markup": {"inline_keyboard": []}})
    except TG.TGError: pass
    say(ctx, I.t(L(ctx), "redo_prompt"),
        reply_markup={"force_reply": True, "input_field_placeholder": I.t(L(ctx), "redo_placeholder")})

def _fit(ctx, d, fields, merged_text):
    """Пост с картинкой должен уместиться в подпись (1024): если нет — один раз просим нейросеть сократить."""
    n = P.visible_len(P.render(fields, d["item"]))
    if d.get("photo") and n > PHOTO_LIMIT:
        body_target = max(200, len(fields["body"]) - (n - (PHOTO_LIMIT - 70)))
        shorter = P.rewrite(fields, I.t(fields.get("lang", "ru"), "shorten_instr", limit=PHOTO_LIMIT, n=n, target=body_target),
                            merged_text, ctx.ask_write or ctx.ask)
        if shorter:
            fields = {**fields, **shorter}; fields.pop("body_html", None)
    return fields

def _handle_instruction(ctx, text):
    s = ctx.s; lg = L(ctx)
    did = s["awaiting"]["draft"]; d = s["drafts"].get(did)
    if not d:
        s["awaiting"] = None; say(ctx, I.t(lg, "draft_gone")); return
    try:
        if P.wants_new_post(text):
            built = ctx.build()
            if not built:
                s["awaiting"] = None; d["status"] = "rejected"
                say(ctx, I.t(lg, "no_new")); return
            d["status"] = "replaced"; s["awaiting"] = None
            deliver_draft(ctx, built, counted=False)
            return
        new_fields = P.rewrite(d["fields"], text, d["text"], ctx.ask_write or ctx.ask)
        if not new_fields:
            say(ctx, I.t(lg, "rewrite_fail")); return
        fields = {**d["fields"], **new_fields}               # стиль, язык и image_prompt сохраняем
        fields.pop("body_html", None)                        # тело переписано моделью: ручной HTML владельца больше не актуален
        merged_text = d["text"] + "\nПравки владельца: " + text
        fields = _fit(ctx, d, fields, merged_text)           # после правки пост не влезает в подпись к картинке: один раз просим сократить
        ok, why = P.verify(fields, d["item"], merged_text, ctx.ask, ctx.link_check)
        built = {"cand": d["item"], "fields": fields, "text": merged_text, "post": P.render(fields, d["item"]),
                 "photo": d.get("photo"), "image_source": d.get("img_source")}                    # та же картинка
        d["status"] = "replaced"; s["awaiting"] = None
        deliver_draft(ctx, built, new_history=False)
        if not ok:
            say(ctx, I.t(lg, "verify_warn", why="; ".join(why)))
    except llm.LLMError as e:
        say(ctx, LIM.message(e, lg, "llm_again_rewrite"))

# ---------- ручная правка («✏️ Редактировать») ----------
def _clear_buttons(ctx, d):
    try: ctx.api("editMessageReplyMarkup", {"chat_id": ctx.owner, "message_id": d["review_msg"], "reply_markup": {"inline_keyboard": []}})
    except TG.TGError: pass

def _ask_edit(ctx, did, d):
    lg = L(ctx)
    d["status"] = "editing"
    ctx.s["awaiting"] = {"draft": did, "kind": "edit"}
    _clear_buttons(ctx, d)
    limit = I.t(lg, "edit_limit", limit=PHOTO_LIMIT, now=P.visible_len(d["post"])) if d.get("photo") else ""
    say(ctx, I.t(lg, "edit_intro") + limit,
        reply_markup={"inline_keyboard": [[{"text": I.t(lg, "btn_cancel"), "callback_data": f"cancel:{did}"}]]})
    head = f"<b>{html.escape(d['fields']['headline'])}</b>\n\n{P.body_html(d['fields'])}"
    ctx.api("sendMessage", {"chat_id": ctx.owner, "text": head, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}})

def _restore(ctx, did, d, note=None):
    """Вернуть черновик в обычное состояние: снова кнопки под постом."""
    d["status"] = "pending"; ctx.s["awaiting"] = None
    try: ctx.api("editMessageReplyMarkup", {"chat_id": ctx.owner, "message_id": d["review_msg"],
                                             "reply_markup": keyboard(did, L(ctx), d["fields"].get("lang", "ru"))})
    except TG.TGError: pass
    say(ctx, note or I.t(L(ctx), "restored"))

def _handle_edit(ctx, m):
    """Владелец прислал поправленный текст: заголовок — первая строка, остальное — тело; форматирование из entities."""
    s = ctx.s; lg = L(ctx)
    did = s["awaiting"]["draft"]; d = s["drafts"].get(did)
    if not d:
        s["awaiting"] = None; say(ctx, I.t(lg, "draft_gone")); return
    plang = d["fields"].get("lang", "ru")
    emoji = (C.CATEGORIES_EN if plang == "en" else C.CATEGORIES).get(d["item"].get("category"), ("",))[0]
    try:
        headline, body_plain, body_html = ED.parse_edit(m.get("text") or "", m.get("entities"), emoji)
    except ValueError:
        say(ctx, I.t(lg, "edit_bad", err=I.t(lg, "edit_need"))); return
    fields = {**d["fields"], "headline": headline, "body": body_plain, "body_html": body_html, "edited": True}
    post = P.render(fields, d["item"])
    n, limit = P.visible_len(post), (PHOTO_LIMIT if d.get("photo") else TEXT_LIMIT)
    if n > limit:                    # длиннее подписи к фото Telegram разорвёт пост на картинку и отдельный текст — не допускаем
        say(ctx, I.t(lg, "edit_long", over=n - limit, n=n, limit=limit)
                 + (I.t(lg, "edit_long_photo", limit=PHOTO_LIMIT) if d.get("photo") else "")
                 + I.t(lg, "edit_long_tail", over=n - limit)); return
    src = f"{d['item'].get('title')}\n{d['text']}\n{d['item'].get('url')}"
    notes = []                       # текст владельца идёт как есть; предупреждаем только о том, чего нет в источнике
    if (nums := P.check_numbers(f"{headline}\n{body_plain}", src)): notes.append(f"{I.t(lg, 'note_numbers')} {nums}")
    if (names := P.check_names(f"{headline}\n{body_plain}", src, plang)): notes.append(f"{I.t(lg, 'note_names')} {names}")
    built = {"cand": d["item"], "fields": fields, "text": d["text"] + "\nПравки владельца: " + headline + "\n" + body_plain,
             "post": post, "photo": d.get("photo"), "image_source": d.get("img_source")}
    d["status"] = "replaced"; s["awaiting"] = None
    deliver_draft(ctx, built, new_history=False)
    if notes:
        say(ctx, I.t(lg, "edit_notes", notes="; ".join(notes)))

# ---------- перевод поста («🌐 Перевести») ----------
def _translate(ctx, did, d):
    """Версия черновика на другом языке: новый черновик с теми же фактами и (если возможно) той же картинкой."""
    lg = L(ctx)
    target = "en" if d["fields"].get("lang", "ru") == "ru" else "ru"
    try:
        new = P.translate(d["fields"], target, ctx.ask_write or ctx.ask)
        if not new:
            say(ctx, I.t(lg, "tr_fail")); return
        fields = {**d["fields"], **new, "lang": target}
        fields.pop("body_html", None); fields.pop("edited", None)
        if "card_text" not in new: fields.pop("card_text", None)      # старая подпись обложки на другом языке не нужна
        fields = _fit(ctx, d, fields, d["text"])                      # перевод мог не уместиться в подпись к картинке
    except llm.LLMError as e:
        say(ctx, LIM.message(e, lg, "llm_again_tr")); return
    reasons = P.quick_checks(fields, d["item"], d["text"])
    is_card = str(d.get("img_source") or "").startswith("карточка")   # на сгенерированной карточке текст на старом языке: делаем новую
    built = {"cand": d["item"], "fields": fields, "text": d["text"], "post": P.render(fields, d["item"]),
             "photo": None if is_card else d.get("photo"), "image_source": d.get("img_source")}
    d["status"] = "replaced"
    deliver_draft(ctx, built, new_history=False)
    if reasons:
        say(ctx, I.t(lg, "tr_warn", why="; ".join(reasons)))

# ---------- язык (/lang) ----------
def menu_signature(lang):
    """Отпечаток списка команд: меню в Telegram обновляем, как только он изменился (язык или тексты в новой версии кода)."""
    return json.dumps(I.menu(lang), ensure_ascii=False, sort_keys=True)

def _set_menu(ctx):
    try: ctx.api("setMyCommands", {"commands": I.menu(L(ctx))}); ctx.s["menu_sig"] = menu_signature(L(ctx))
    except TG.TGError as e: log.warning("не удалось обновить меню: %s", e)

def _set_lang(ctx, target):
    if target not in I.LANGS: return
    if L(ctx) == target:
        say(ctx, I.t(target, "lang_already")); return
    ctx.s["lang"] = target
    _set_menu(ctx)
    say(ctx, I.t(target, "lang_set"))

def _lang_command(ctx, arg):
    if arg == "pick":
        cur = L(ctx)
        rows = [[{"text": ("✅ " if code == cur else "") + name, "callback_data": f"lang:{code}"} for code, name in I.LANGS.items()]]
        say(ctx, I.t(cur, "lang_pick", name=I.LANGS[cur]), reply_markup={"inline_keyboard": rows})
    else:
        _set_lang(ctx, arg)

# ---------- команды ----------
def _leave_edit(ctx):
    """Любая новая команда посреди редактирования: возвращаем черновику кнопки и сбрасываем ожидание ответа."""
    aw = ctx.s.get("awaiting")
    if aw and aw.get("kind") == "edit":
        d = ctx.s["drafts"].get(aw["draft"])
        if d and d["status"] == "editing": _restore(ctx, aw["draft"], d)
    ctx.s["awaiting"] = None

def _set_mode(ctx, mode, text):
    _leave_edit(ctx); ctx.s["mode"] = mode
    say(ctx, text)

# ---------- пост по запросу: /new_post ----------
# Первые два шага (меню и запрос темы) в режиме с Worker мгновенно отвечает сам Worker (worker/worker.js);
# здесь они же — для режима без Worker. Данные кнопок общие: np:topic, np:auto.
def np_keyboard(lang):
    return {"inline_keyboard": [[{"text": I.t(lang, "np_btn_topic"), "callback_data": "np:topic"},
                                 {"text": I.t(lang, "np_btn_auto"), "callback_data": "np:auto"}]]}

def _np_menu(ctx):
    _leave_edit(ctx)
    say(ctx, I.t(L(ctx), "np_choose"), reply_markup=np_keyboard(L(ctx)))

def _np_callback(ctx, action, cb):
    msg = cb.get("message") or {}
    if msg.get("message_id"):                              # убираем кнопки меню, чтобы не нажали дважды
        try: ctx.api("editMessageReplyMarkup", {"chat_id": ctx.owner, "message_id": msg["message_id"], "reply_markup": {"inline_keyboard": []}})
        except TG.TGError: pass
    _leave_edit(ctx)
    if action == "topic":
        ctx.s["awaiting"] = {"kind": "topic"}
        say(ctx, I.t(L(ctx), "np_ask_topic"), reply_markup={"force_reply": True, "input_field_placeholder": I.t(L(ctx), "np_placeholder")})
    elif action == "auto":
        _np_build(ctx, None)

def _np_build(ctx, topic):
    """Делает пост (по теме или на выбор бота) и присылает его с обычными кнопками. Не занимает слоты автопостов (counted=False)."""
    lg = L(ctx)
    ctx.s["awaiting"] = None
    say(ctx, (I.t(lg, "np_working_digest" if P.wants_digest(topic) else "np_working_topic", topic=topic)) if topic else I.t(lg, "np_working_auto"))
    told = []
    def on_wait(sec, prov):                               # лимит нейросети: предупреждаем один раз, что бот ждёт и продолжит сам
        if told: return
        told.append(1)
        try: say(ctx, I.t(lg, "llm_waiting", name=LIM.NAMES.get(prov, prov), left=LIM.fmt_left(sec, lg)))
        except Exception: pass
    llm.wait_hook = on_wait
    try:
        report = {}
        built = (ctx.build_topic(topic, report) if ctx.build_topic else None) if topic else ctx.build()
    except llm.LLMError as e:
        say(ctx, LIM.message(e, lg, "llm_again_np")); return
    finally:
        llm.wait_hook = None
    if not built:
        say(ctx, I.t(lg, "np_none_topic", topic=topic) if topic else I.t(lg, "np_none_auto"))
        if topic and report:                               # что именно нашли и оценили: видно, где оборвался поиск
            found = ", ".join(f"{k} {v}" for k, v in report["found"].items()) or "0"
            say(ctx, I.t(lg, "np_diag", queries="; ".join(report["queries"]) or "—", found=found, pool=report["pool"],
                         rated=report["rated"], best=f'{report["best"]:g}', title=report["best_title"] or "—"))
        return
    if report.get("digest_note"):                      # подборка не вышла, но обычный пост по лучшему материалу получился
        say(ctx, I.t(lg, "np_digest_note", why=report["digest_note"]))
    deliver_draft(ctx, built, counted=False)
    if built.get("lint_left"):
        say(ctx, I.t(lg, "lint_note", why="; ".join(built["lint_left"])))

def _handle_topic(ctx, text):
    topic = re.sub(r"\s+", " ", text).strip()
    if len(topic) > C.TOPIC_MAX_LEN:
        say(ctx, I.t(L(ctx), "np_topic_long", max=C.TOPIC_MAX_LEN)); return      # ожидание темы остаётся
    _np_build(ctx, topic)

def _command(ctx, cmd):
    s = ctx.s; cur = s["mode"]; lg = L(ctx)
    if cmd in ("start", "help"): say(ctx, I.t(lg, "help"))
    elif cmd == "status":
        mode_name = I.t(lg, "mode_" + cur) if cur in ("off", "full") else cur
        say(ctx, I.t(lg, "status_line", mode=mode_name, lang=I.LANGS.get(lg, lg)))
    elif cmd == "new_post": _np_menu(ctx)
    elif cmd == "auto_post": _set_mode(ctx, "full", I.t(lg, "mode_full_on"))
    elif cmd == "stop_auto_post":
        if cur == "full": _set_mode(ctx, "off", I.t(lg, "stopped_full"))
        else: say(ctx, I.t(lg, "not_full"))

def handle_update(ctx, u):
    s, owner = ctx.s, str(ctx.owner)
    cb = u.get("callback_query")
    if cb:
        if str(cb["from"]["id"]) != owner: return
        try: ctx.api("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Принято" if L(ctx) == "ru" else "Done"})
        except TG.TGError: pass            # «query is too old» — не страшно
        kind, _, did = (cb.get("data") or "").partition(":")
        if kind == "lang":                 # кнопки выбора языка: аргумент — код языка, а не номер черновика
            _set_lang(ctx, did); return
        if kind == "np":                   # меню /new_post: аргумент — topic | auto
            _np_callback(ctx, did, cb); return
        d = s["drafts"].get(did)
        log.info("кнопка %s, черновик %s: %s", kind, did, d["status"] if d else "не найден в памяти")
        if not d:
            say(ctx, I.t(L(ctx), "card_missing")); return
        if kind == "cancel":
            if d["status"] == "editing": _restore(ctx, did, d)
            else: say(ctx, I.t(L(ctx), "nothing_cancel"))
            return
        if d["status"] != "pending":
            say(ctx, I.t(L(ctx), "already")); return
        if kind == "pub":
            _publish(ctx, did, d)
        elif kind == "redo": _ask_redo(ctx, did, d)
        elif kind == "edit": _ask_edit(ctx, did, d)
        elif kind == "tr": _translate(ctx, did, d)
        return
    m = u.get("message")
    if not m or str(m["chat"]["id"]) != owner: return       # чужие сообщения игнорируем молча
    text = m.get("text") or ""
    lang_arg = parse_lang(text)
    if lang_arg:
        log.info("команда: lang %s", lang_arg); _lang_command(ctx, lang_arg); return
    cmd = parse_command(text)
    if cmd:
        log.info("команда: %s", cmd); _command(ctx, cmd); return
    if u.get("np_topic") and text.strip():                # ответ на запрос темы: Worker принял его без нас и пометил апдейт
        _leave_edit(ctx); _handle_topic(ctx, text); return
    if s.get("awaiting") and text.strip():
        kind = s["awaiting"].get("kind")
        if kind == "edit": _handle_edit(ctx, m)
        elif kind == "topic": _handle_topic(ctx, text)
        else: _handle_instruction(ctx, text.strip())
        return
    say(ctx, I.t(L(ctx), "unknown"))

def poll(ctx, longpoll=0):
    """Забирает накопившиеся сообщения и кнопки владельца. Источник: очередь Worker (если задан ctx.inbox) или getUpdates.
    Возвращает число обработанных."""
    s = ctx.s
    if s.get("menu_sig") != menu_signature(L(ctx)):
        try:
            if not ctx.inbox: ctx.api("deleteWebhook", {})      # при webhook его снимать нельзя
            ctx.api("setMyCommands", {"commands": I.menu(L(ctx))}); s["menu_set"] = True; s["menu_sig"] = menu_signature(L(ctx))
        except TG.TGError as e:
            log.warning("не удалось настроить меню: %s", e)
    if ctx.inbox:
        try: ups = ctx.inbox.fetch()
        except IB.InboxError as e:
            log.warning("очередь недоступна, входящие обработаем при следующем запуске: %s", e); return 0
    else:
        ups = ctx.api("getUpdates", {"offset": s["offset"], "timeout": longpoll, "allowed_updates": ["message", "callback_query"]})
    done = 0
    for u in ups:
        uid = u["update_id"]
        if ctx.inbox and uid < s["offset"]:                   # уже обработан раньше, а подтверждение не дошло
            _ack(ctx, uid); continue
        s["offset"] = uid + 1           # сначала сдвигаем: «ядовитый» апдейт не должен зациклить обработку
        try:
            handle_update(ctx, u)
        except Exception as e:
            log.exception("update %s", u.get("update_id"))
            try: say(ctx, I.t(L(ctx), "poll_fail", err=type(e).__name__))
            except Exception: pass
        ST.save(s)
        _ack(ctx, uid); done += 1
    _sync_lang(ctx)
    return done if ctx.inbox else len(ups)

def _sync_lang(ctx):
    """Язык бота -> Worker (его ответ «Принял» должен быть на том же языке). Шлём только при изменении; сбой не страшен."""
    if not ctx.inbox or ctx.s.get("worker_lang") == L(ctx): return
    try:
        ctx.inbox.set_lang(L(ctx)); ctx.s["worker_lang"] = L(ctx); ST.save(ctx.s)
    except IB.InboxError as e:
        log.warning("не удалось передать язык Worker: %s", e)

def _ack(ctx, uid):
    """Подтверждаем апдейт в очереди только после обработки; сбой подтверждения не страшен (отсечёт offset)."""
    if not ctx.inbox: return
    try: ctx.inbox.ack([uid])
    except IB.InboxError as e: log.warning("не удалось подтвердить апдейт %s: %s", uid, e)


def open_drafts(s, now):
    """Есть ли то, чего бот ждёт от владельца: ответ на «что изменить» или нажатие кнопки по свежему черновику."""
    if s.get("awaiting"): return True
    cutoff = (now - dt.timedelta(hours=C.DRAFT_OPEN_HOURS)).isoformat()
    return any(d["status"] in ("pending", "rework") and d.get("ts", "") >= cutoff for d in s["drafts"].values())

def listen(ctx, clock=time.monotonic, sleep=time.sleep):
    """Окно ожидания: быстрый long-poll Telegram, пока есть неотвеченные черновики.
    Завершается раньше срока, как только всё обработано; каждое действие владельца продлевает окно."""
    start = clock()
    deadline, hard = start + C.LISTEN_MINUTES * 60, start + C.LISTEN_MAX_MINUTES * 60
    fails = 0
    log.info("окно ожидания: %s (до %d мин), ждём ответа: %s", "открыто" if open_drafts(ctx.s, ST.now_utc()) else "не нужно",
             C.LISTEN_MINUTES, open_drafts(ctx.s, ST.now_utc()))
    while clock() < deadline and open_drafts(ctx.s, ST.now_utc()):
        try:
            n = poll(ctx, longpoll=C.LONGPOLL_SECONDS); fails = 0
        except TG.TGError as e:
            fails += 1; log.warning("poll в окне ожидания: %s", e)
            if fails >= 5: break
            sleep(5); continue
        if n: deadline = min(hard, clock() + C.LISTEN_EXTEND_MINUTES * 60)   # 30 минут от последнего действия
    if open_drafts(ctx.s, ST.now_utc()):
        say(ctx, I.t(L(ctx), "window_end"))
