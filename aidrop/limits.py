"""Сообщения владельцу, когда нейросети недоступны: какая, почему и когда можно повторить."""
import datetime as dt
from zoneinfo import ZoneInfo
from . import config as C, i18n as I

NAMES = {"gemini": "Gemini", "groq": "Groq"}
SECRETS = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}

def fmt_left(sec, lang):
    """90 -> «1 мин 30 с», 7500 -> «2 ч 5 мин»."""
    sec = max(1, int(sec + 0.5)); h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    u = {"ru": ("ч", "мин", "с"), "en": ("h", "min", "s")}.get(lang, ("h", "min", "s"))
    if h: return f"{h} {u[0]} {m} {u[1]}" if m else f"{h} {u[0]}"
    if m: return f"{m} {u[1]} {s} {u[2]}" if s else f"{m} {u[1]}"
    return f"{s} {u[2]}"

def fmt_time(at, now, lang):
    """Время по Киеву: «14:32», «завтра 10:00» или «19.12 10:00»."""
    tz = ZoneInfo(C.KYIV_TZ); a, n = at.astimezone(tz), now.astimezone(tz)
    if a.second or a.microsecond: a = a.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)     # вверх: не обещаем раньше срока
    hm = a.strftime("%H:%M"); days = (a.date() - n.date()).days
    if days <= 0: return hm
    if days == 1: return I.t(lang, "llm_tomorrow", time=hm)
    return f"{a.strftime('%d.%m')} {hm}"

def describe(err, lang, now=None):
    """-> (строки по провайдерам, самый ранний момент, когда кто-то из них вернётся, или None)."""
    now = now or dt.datetime.now(dt.timezone.utc); lines, times = [], []
    for d in getattr(err, "details", None) or []:
        name, kind, until = NAMES.get(d["provider"], d["provider"]), d["kind"], d.get("until")
        if kind in ("rate", "daily"):
            if until:
                times.append(until)
                lines.append(I.t(lang, "llm_" + kind, name=name, time=fmt_time(until, now, lang), left=fmt_left((until - now).total_seconds(), lang)))
            else:
                lines.append(I.t(lang, "llm_rate_unknown", name=name))
        elif kind == "network":
            lines.append(I.t(lang, "llm_network", name=name, err=d.get("err") or "—"))
        elif kind == "overload":
            lines.append(I.t(lang, "llm_overload", name=name))
        elif kind in ("auth", "config"):
            lines.append(I.t(lang, "llm_" + kind, name=name, secret=SECRETS.get(d["provider"], "—"), code=d.get("code") or "—"))
        else:
            lines.append(I.t(lang, "llm_other", name=name))
    return lines, (min(times) if times else None)

def message(err, lang, again_key, now=None, **kw):
    """Готовый текст: шапка, причина по каждой нейросети, что делать и когда."""
    now = now or dt.datetime.now(dt.timezone.utc)
    lines, at = describe(err, lang, now)
    when = I.t(lang, "llm_when_known", time=fmt_time(at, now, lang)) if at else I.t(lang, "llm_when_unknown")
    return "\n".join([I.t(lang, "llm_head"), *lines, I.t(lang, again_key, when=when, **kw)])
