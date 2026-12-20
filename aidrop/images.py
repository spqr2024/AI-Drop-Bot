"""Картинка к посту. Цепочка: картинка из источника (README / og:image) -> Gemini (если доступна на вашем ключе)
-> фирменная карточка (Pillow, работает всегда). Pollinations включается только явно (IMAGE_MODE=pollinations)."""
import io, re, base64, random, logging, urllib.parse
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from . import config as C

log = logging.getLogger("images")
W, H = 1280, 720
ORANGE, TEAL = (255, 122, 26), (32, 201, 190)
LABELS = {"ai_news": "AI NEWS", "vibe_coding": "VIBE CODING", "ai_tools": "AI TOOLS", "github": "GITHUB"}
ART = {"ai_news": "network", "github": "code", "vibe_coding": "code", "ai_tools": "tiles"}
BRAND = ("Isometric 3D illustration, dark navy background with vibrant orange and teal accents, soft glow, "
         "clean minimal composition, one clear central subject, wide 16:9 format, no text, no letters, no logos, no watermark")
import os
_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_CANDIDATES = [os.path.join(_HERE, "assets", "DejaVuSans-Bold.ttf"),
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                   "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]

def _font(size):
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    log.warning("нет шрифта с кириллицей — карточка может выглядеть некорректно")
    return ImageFont.load_default()

def _jpeg(img, quality=90):
    buf = io.BytesIO(); img.convert("RGB").save(buf, "JPEG", quality=quality); return buf.getvalue()

def _cover(img, w=W, h=H):
    """Масштаб с обрезкой по центру до нужного формата 16:9."""
    img = img.convert("RGB"); sw, sh = img.size
    k = max(w / sw, h / sh); nw, nh = int(sw * k + .5), int(sh * k + .5)
    img = img.resize((nw, nh), Image.LANCZOS); l, t = (nw - w) // 2, (nh - h) // 2
    return img.crop((l, t, l + w, t + h))

# ---------- фирменная карточка ----------
def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur: cur = t
        else: lines.append(cur); cur = w
    if cur: lines.append(cur)
    return lines

def _art(kind, rnd):
    """Абстрактный узор по теме поста в правой части карточки (RGBA-слой)."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(layer)
    if kind == "network":
        pts = [(rnd.randint(720, W - 50), rnd.randint(60, H - 60)) for _ in range(17)]
        for ax, ay in pts:
            for bx, by in sorted(pts, key=lambda q: (q[0] - ax) ** 2 + (q[1] - ay) ** 2)[1:3]:
                d.line([(ax, ay), (bx, by)], fill=ORANGE + (95,), width=2)
        for x, y in pts:
            r = rnd.choice([6, 8, 10, 14]); col = ORANGE if rnd.random() < .6 else TEAL
            d.ellipse([x - 2 * r, y - 2 * r, x + 2 * r, y + 2 * r], fill=col + (30,))
            d.ellipse([x - r, y - r, x + r, y + r], fill=col + (235,))
    elif kind == "code":
        x0, y0, x1, y1 = 740, 110, W - 60, H - 130
        d.rounded_rectangle([x0, y0, x1, y1], radius=24, fill=(255, 255, 255, 16), outline=(255, 255, 255, 45), width=2)
        for i, c in enumerate((ORANGE, (255, 200, 60), TEAL)):
            d.ellipse([x0 + 26 + i * 30, y0 + 22, x0 + 42 + i * 30, y0 + 38], fill=c + (225,))
        y = y0 + 74
        while y < y1 - 34:
            x = x0 + 32 + rnd.choice([0, 0, 30, 60])
            for _ in range(rnd.randint(1, 3)):
                w = rnd.randint(46, 180)
                if x + w > x1 - 30: break
                d.rounded_rectangle([x, y, x + w, y + 14], radius=7,
                                    fill=rnd.choice([ORANGE + (215,), TEAL + (195,), (255, 255, 255, 150), (255, 255, 255, 90)]))
                x += w + 14
            y += 34
    else:   # tiles
        size, gap, gx, gy = 150, 18, 745, 112; accent = rnd.randrange(9)
        for i in range(9):
            x, y = gx + (i % 3) * (size + gap), gy + (i // 3) * (size + gap)
            fill = ORANGE + (235,) if i == accent else (255, 255, 255, rnd.choice([16, 26, 38]))
            d.rounded_rectangle([x, y, x + size, y + size], radius=26, fill=fill, outline=(255, 255, 255, 32), width=2)
            if i != accent and rnd.random() < .5:
                cx, cy = x + size // 2, y + size // 2
                d.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=TEAL + (170,))
    return layer

def card(title, category, seed=0, meta=""):
    """Фирменная обложка: тёмный градиент, узор по теме, короткая фраза крупно. Работает без интернета."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (W, H)); d = ImageDraw.Draw(img)
    for y in range(H):
        k = y / H
        d.line([(0, y), (W, y)], fill=(int(13 + 14 * k), int(16 + 12 * k), int(25 + 24 * k)))
    base = img.convert("RGBA")
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0)); gd = ImageDraw.Draw(glow)
    gd.ellipse([780, -140, 1380, 460], fill=ORANGE + (46,)); gd.ellipse([-160, 420, 380, 900], fill=TEAL + (26,))
    base = Image.alpha_composite(base, glow.filter(ImageFilter.GaussianBlur(70)))
    art = _art(ART.get(category, "network"), rnd)
    base = Image.alpha_composite(base, art.filter(ImageFilter.GaussianBlur(9)))
    base = Image.alpha_composite(base, art)
    img = base.convert("RGB"); d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 16, H], fill=ORANGE)
    chip_font = _font(28); label = LABELS.get(category, "AI DROP")
    cw = int(d.textlength(label, font=chip_font)) + 44
    d.rounded_rectangle([86, 80, 86 + cw, 134], radius=14, fill=ORANGE)
    d.text((108, 88), label, font=chip_font, fill=(18, 20, 28))
    max_w, size = 600, 92
    while True:
        font = _font(size); lines = _wrap(d, title, font, max_w)
        widest = max((d.textlength(l, font=font) for l in lines), default=0)
        if (len(lines) <= 4 and widest <= max_w and len(lines) * size * 1.2 <= 400) or size <= 38: break
        size -= 4
    y = 180
    for ln in lines[:5]:
        d.text((86, y), ln, font=font, fill=(255, 255, 255)); y += int(size * 1.2)
    if meta:
        d.text((86, H - 150), meta, font=_font(30), fill=(200, 205, 215))
    d.text((86, H - 90), "A I   D R O P", font=_font(30), fill=ORANGE)
    return _jpeg(img)

# ---------- картинка из источника ----------
_BAD_IMG = re.compile(r"(badge|shields\.io|travis|sponsor|\.svg|logo|favicon|avatar|emoji|sprite|tracking|buymeacoffee|star-history)", re.I)
MAX_IMG_BYTES = 8_000_000

def _fetch_image(url):
    """Скачивает картинку и приводит к JPEG до 1280 px по ширине. None — если не подходит (мелкая, прозрачная, не картинка)."""
    if not url.lower().startswith(("http://", "https://")): return None
    r = None
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": C.UA}, stream=True)
        if r.status_code != 200 or not r.headers.get("content-type", "").lower().startswith("image/"): return None
        if int(r.headers.get("content-length") or 0) > MAX_IMG_BYTES: return None
        data = r.content
        if len(data) > MAX_IMG_BYTES: return None
        img = Image.open(io.BytesIO(data)); img.load()
    except Exception as e:
        log.info("картинка источника не загрузилась (%s): %s", type(e).__name__, url[:80]); return None
    finally:
        if r is not None and hasattr(r, "close"):
            try: r.close()
            except Exception: pass
    w, h = img.size
    if img.mode in ("RGBA", "LA") or "transparency" in img.info: return None     # логотипы, схемы на прозрачном фоне
    if w < 500 or h < 250 or not (0.6 <= w / h <= 3): return None
    if w > W: img = img.resize((W, int(h * W / w)), Image.LANCZOS)
    return _jpeg(img, 90)

def _og_image(html_text, base):
    soup = BeautifulSoup(html_text or "", "html.parser")
    for attr, name in (("property", "og:image"), ("property", "og:image:url"), ("name", "twitter:image")):
        t = soup.find("meta", attrs={attr: name})
        if t and t.get("content"):
            u = urllib.parse.urljoin(base, t["content"].strip())
            if not u.lower().split("?")[0].endswith(".svg"): return u
    return None

def _readme_images(cand, token=None):
    """Картинки из README репозитория в порядке появления (бейджи и логотипы отбрасываем)."""
    repo = urllib.parse.urlsplit(cand["url"]).path.strip("/")
    h = {"Accept": "application/vnd.github.raw+json", "User-Agent": C.UA}
    if token: h["Authorization"] = f"Bearer {token}"
    r = requests.get(f"https://api.github.com/repos/{repo}/readme", headers=h, timeout=20)
    if r.status_code != 200: return []
    out = []
    for m in re.finditer(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img[^>]+?src=[\"']([^\"']+)", r.text or ""):
        u = (m.group(1) or m.group(2) or "").strip()
        if not u or _BAD_IMG.search(u): continue
        if not u.lower().startswith(("http://", "https://")):
            u = f"https://raw.githubusercontent.com/{repo}/HEAD/" + u.lstrip("./").lstrip("/")
        out.append(u)
    return out

def source_image(cand):
    """Картинка из первоисточника: для репозитория — из README, иначе og:image страницы. None — ничего подходящего."""
    urls = []
    if cand.get("kind") == "github":
        try: urls += _readme_images(cand, C.env("GITHUB_TOKEN"))[:3]
        except Exception as e: log.info("README без картинок (%s)", type(e).__name__)
    try:
        r = requests.get(cand["url"], timeout=20, headers={"User-Agent": C.UA})
        if r.status_code == 200:
            u = _og_image(r.text, cand["url"])
            if u: urls.append(u)
    except Exception as e:
        log.info("страница источника недоступна (%s)", type(e).__name__)
    for u in urls[:5]:
        b = _fetch_image(u)
        if b: return b
    return None

# ---------- ИИ-иллюстрации ----------
def gemini_image(prompt):
    """Gemini image API. Бесплатно доступна не на всех ключах/моделях — тогда вернём None и пойдём дальше по цепочке."""
    key = (C.env("GEMINI_API_KEY") or "").strip()
    if not key: return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{C.GEMINI_IMAGE_MODEL}:generateContent"
    for cfg in ({"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "16:9"}}, {"responseModalities": ["TEXT", "IMAGE"]}):
        try:
            r = requests.post(url, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, timeout=90,
                              json={"contents": [{"parts": [{"text": "Create an image: " + prompt}]}], "generationConfig": cfg})
        except requests.RequestException as e:
            log.warning("Gemini image: %s", type(e).__name__); return None
        if r.status_code == 200:
            try:
                for part in r.json()["candidates"][0]["content"]["parts"]:
                    data = (part.get("inlineData") or part.get("inline_data") or {}).get("data")
                    if data: return _jpeg(_cover(Image.open(io.BytesIO(base64.b64decode(data)))), 90)
            except Exception as e:
                log.warning("Gemini image: не разобрать ответ (%s)", type(e).__name__); return None
            log.warning("Gemini image: ответ без картинки"); return None
        log.warning("Gemini image(%s) HTTP %s: %s", C.GEMINI_IMAGE_MODEL, r.status_code, (r.text or "")[:160].replace("\n", " "))
        if r.status_code != 400: return None          # 403/404/429: ключ/модель/лимит — повторять бессмысленно
    return None

def pollinations_image(prompt, seed=0):
    """Pollinations. Используется только при IMAGE_MODE=pollinations: на бесплатном тарифе на картинке остаётся их водяной знак."""
    token = (C.env("POLLINATIONS_TOKEN") or "").strip()
    url = (f"https://image.pollinations.ai/prompt/{urllib.parse.quote(prompt)}"
           f"?width={W}&height={H}&nologo=true&model=flux&seed={seed}")
    headers = {"User-Agent": C.UA}
    if token: headers["Authorization"] = f"Bearer {token}"
    for _ in range(2):
        try:
            r = requests.get(url, timeout=75, headers=headers)
            if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) < 15000:
                log.warning("Pollinations: HTTP %s, %s, %d байт", r.status_code, r.headers.get("content-type"), len(r.content)); continue
            img = Image.open(io.BytesIO(r.content)); img.load()
            if img.size[0] >= 400: return _jpeg(_cover(img), 88)
        except Exception as e:
            log.warning("Pollinations: %s", type(e).__name__)
    return None

def _meta(cand):
    pts = cand.get("points") or 0
    if cand.get("kind") == "github" and pts:
        return f"GitHub  ·  ★ {pts / 1000:.1f}k" if pts >= 1000 else f"GitHub  ·  ★ {pts}"
    return cand.get("source") or ""

def make_image(built):
    """JPEG-байты для поста или None (IMAGE_MODE=off). Источник пишем в built["image_source"] (для диагностики).
    ai: картинка из источника -> Gemini -> карточка. Pollinations только при IMAGE_MODE=pollinations."""
    mode = C.IMAGE_MODE
    if mode == "off": built["image_source"] = "нет (отключено)"; return None
    f, cand = built["fields"], built["cand"]
    try: seed = int(str(cand.get("id", "0"))[:6], 16)
    except ValueError: seed = random.randint(0, 99999)
    chain, why = [], []
    if mode in ("ai", "source") and cand.get("kind") != "digest":      # у подборки нет одного источника: берём ИИ-картинку или карточку
        chain.append(("Картинка из источника", lambda: source_image(cand)))
    if mode in ("ai", "gemini", "pollinations"):
        if not f.get("image_prompt"):
            why.append("модель не вернула описание картинки (image_prompt)")
        else:
            prompt = f"{f['image_prompt'].rstrip('. ')}. {BRAND}"
            if mode in ("ai", "gemini"): chain.append(("Gemini", lambda: gemini_image(prompt)))
            if mode == "pollinations": chain.append(("Pollinations", lambda: pollinations_image(prompt, seed)))
    for name, fn in chain:
        b = fn()
        if b: built["image_source"] = name; return b
        why.append(f"{name}: не получилось")
    reason = "; ".join(why) or "режим card"
    log.info("картинка: фирменная карточка (%s)", reason)
    built["image_source"] = f"карточка ({reason})"
    return card(f.get("card_text") or f["headline"], cand.get("category"), seed, _meta(cand))

def check():
    """Диагностика: пробуем каждый способ отдельно. Возвращает {имя: JPEG-байты | None}."""
    prompt = f"A glowing orange robot arm repairing a circuit board. {BRAND}"
    sample = {"url": "https://github.com/anthropics/claude-code", "kind": "github"}
    return {"source": source_image(sample), "gemini": gemini_image(prompt), "pollinations": pollinations_image(prompt, 1),
            "card": card("Проверка обложки", "ai_news", 1, "AI Drop · тест")}
