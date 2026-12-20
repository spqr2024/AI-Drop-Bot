"""Редактор постов: текст, который владелец поправил в Telegram (с форматированием, «entities»), -> безопасный HTML для поста.
Смещения в entities Telegram считает в единицах UTF-16 (эмодзи = 2 единицы), поэтому всё делаем через UTF-16."""
import html

def u16len(s):
    return len(s.encode("utf-16-le")) // 2

def _tag(e):
    """(открывающий, закрывающий) HTML-тег для entity или None, если форматирования нет (url, hashtag, mention...)."""
    t = e.get("type")
    simple = {"bold": "b", "italic": "i", "underline": "u", "strikethrough": "s", "code": "code", "pre": "pre", "spoiler": "tg-spoiler"}
    if t in simple: return f"<{simple[t]}>", f"</{simple[t]}>"
    if t == "blockquote": return "<blockquote>", "</blockquote>"
    if t == "expandable_blockquote": return "<blockquote expandable>", "</blockquote>"
    if t == "text_link":
        url = (e.get("url") or "").strip()
        if url.lower().startswith(("http://", "https://", "tg://")):
            return f'<a href="{html.escape(url, quote=True)}">', "</a>"
    return None

def entities_to_html(text, entities):
    """Текст + entities Telegram -> HTML (экранированный, теги вложены правильно)."""
    u = text.encode("utf-16-le"); n = len(u) // 2
    opens, closes = {}, {}
    for e in sorted(entities or [], key=lambda e: (e["offset"], -e["length"])):
        tag = _tag(e)
        if not tag: continue
        start, end = max(0, e["offset"]), min(n, e["offset"] + e["length"])
        if end <= start: continue
        opens.setdefault(start, []).append(tag[0])
        closes.setdefault(end, []).insert(0, tag[1])            # позже открытый (вложенный) закрывается раньше
    points = sorted({0, n} | set(opens) | set(closes))
    out = []
    for i, p in enumerate(points):
        out.extend(closes.get(p, [])); out.extend(opens.get(p, []))
        if i + 1 < len(points):
            out.append(html.escape(u[2 * p:2 * points[i + 1]].decode("utf-16-le"), quote=False))
    return "".join(out)

def parse_edit(text, entities, emoji=""):
    """Сообщение владельца -> (заголовок, тело простым текстом, тело в HTML). Первая строка — заголовок, остальное — тело.
    ValueError, если нет заголовка или тела. emoji категории в начале заголовка отбрасываем (бот ставит его сам)."""
    text = text or ""
    end_char = len(text.rstrip())
    first, sep, rest = text.partition("\n")
    headline = first.strip()
    if emoji and headline.startswith(emoji): headline = headline[len(emoji):].strip()
    body_idx = len(first) + len(sep) + (len(rest) - len(rest.lstrip()))
    body_plain = text[body_idx:end_char]
    if not headline or not body_plain.strip():
        raise ValueError("нужны заголовок (первая строка) и текст")
    start16, end16 = u16len(text[:body_idx]), u16len(text[:end_char])
    shifted = []
    for e in entities or []:
        s, t = max(e["offset"], start16), min(e["offset"] + e["length"], end16)       # форматирование заголовка в тело не попадает
        if t > s: shifted.append({**e, "offset": s - start16, "length": t - s})
    return headline, body_plain, entities_to_html(body_plain, shifted)
