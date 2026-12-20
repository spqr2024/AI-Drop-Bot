import json, os, datetime as dt
from . import config as C

def path():
    return os.environ.get("AIDROP_STATE", os.path.join(os.path.dirname(__file__), "..", "data", "state.json"))

def load():
    try:
        with open(path(), encoding="utf-8") as f:
            s = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    for k, d in (("published", []), ("pool", []), ("runs", {}), ("alerts", {}), ("drafts", {}), ("mode", "off"),
                 ("offset", 0), ("awaiting", None), ("draft_seq", 0), ("lang", C.DEFAULT_LANG)):
        s.setdefault(k, d)
    if s["mode"] == "draft": s["mode"] = "full"      # режим черновиков удалён (f14): это те же автопосты, но с кнопками
    return s

def save(s):
    s["published"] = s["published"][-C.HISTORY_KEEP:]
    s["runs"] = dict(sorted(s["runs"].items())[-60:])
    s["drafts"] = dict(list(s["drafts"].items())[-20:])
    for d in s["drafts"].values():              # текст источника нужен только черновикам, которые ещё можно править; у обработанных — ужимаем
        if d.get("status") in ("published", "replaced", "rejected") and len(d.get("text", "")) > 600: d["text"] = d["text"][:600]
    os.makedirs(os.path.dirname(os.path.abspath(path())), exist_ok=True)
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path())

def published_today(s, today):
    return sum(1 for p in s["published"] if p.get("ts", "")[:10] == today and p.get("counted", True))

def now_utc():
    return dt.datetime.now(dt.timezone.utc)
