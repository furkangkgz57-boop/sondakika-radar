#!/usr/bin/env python3
"""
Son Dakika Radar - Instagram paylaşımı

bot.py, Telegram'a atılan haberlerden Instagram'a uygun olanları (fotoğraflı, gündemde çok konuşulan, ör. asgari ücret,
zam, emekli maaşı) "ig/kuyruk.json" dosyasına ekler ve markalı haber kartını (1080x1350 JPEG) "ig/cards/" klasörüne çizer.
GitHub Actions kartı depoya yükledikten sonra bu dosya çalışır ve kuyruktaki kartları resmi Instagram API'siyle paylaşır
(kart, depodaki herkese açık raw adresinden Instagram'a verilir).

Kullanım:
  python3 ig.py --publish     -> kuyruktaki kartları Instagram'da paylaş
  python3 ig.py --test-card   -> örnek kart üret (ig/cards/ornek.jpg), paylaşmaz
"""
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
IG_DIR = os.path.join(HERE, "ig")
CARD_DIR = os.path.join(IG_DIR, "cards")
QUEUE_FILE = os.path.join(IG_DIR, "kuyruk.json")
TR = timezone(timedelta(hours=3))
GRAPH = "https://graph.facebook.com/v24.0"
REPO = os.environ.get("GITHUB_REPOSITORY", "furkangkgz57-boop/sondakika-radar")

IG_MAX_PER_DAY = int(os.environ.get("IG_MAX_PER_DAY", "6"))
IG_MIN_GAP_MIN = int(os.environ.get("IG_MIN_GAP_MIN", "120"))
IG_MIN_SCORE = float(os.environ.get("IG_MIN_SCORE", "11"))

# Instagram'da keşfete düşme şansı yüksek, herkesin cebini/hayatını ilgilendiren konular (ek puan)
IG_PRIORITY = {
    "asgari ücret": 8, "zam": 4, "emekli": 4, "maaş": 3, "memur": 3, "ikramiye": 4, "bayram": 2,
    "akaryakıt": 4, "benzin": 4, "motorin": 4, "doğalgaz": 4, "elektrik": 3, "kira": 3, "vergi": 3,
    "ötv": 3, "kdv": 2, "enflasyon": 4, "faiz": 3, "merkez bankası": 3, "dolar": 2, "altın": 2,
    "sgk": 2, "kyk": 3, "burs": 2, "tatil": 2, "deprem": 5, "son dakika": 1, "müjde": 4,
    "yüzde": 1, "rakam": 1, "açıklandı": 2, "belli oldu": 3,
}

TOPIC_TAGS = [
    (r"asgari ücret", ["#asgariücret", "#zam"]),
    (r"emekli", ["#emekli", "#emeklimaaşı"]),
    (r"memur", ["#memur", "#memurmaaşı"]),
    (r"akaryakıt|benzin|motorin|mazot", ["#akaryakıt", "#benzin"]),
    (r"doğalgaz|elektrik", ["#doğalgaz", "#elektrik"]),
    (r"enflasyon|faiz|merkez bankası|dolar|altın", ["#ekonomi", "#dolar"]),
    (r"deprem", ["#deprem", "#afad"]),
    (r"savunma|siha|füze|tcg|kaan", ["#savunmasanayii", "#türkiye"]),
    (r"futbol|galatasaray|fenerbahçe|beşiktaş|trabzonspor", ["#futbol", "#spor"]),
]


def tr_lower(s):
    return (s or "").replace("I", "ı").replace("İ", "i").lower()


def tr_upper(s):
    return (s or "").replace("i", "İ").replace("ı", "I").upper()


def ig_bonus(text):
    t = tr_lower(text)
    return sum(v for k, v in IG_PRIORITY.items() if k in t)


# --------------------------------------------------------------------------
# KART
# --------------------------------------------------------------------------
def _font(name, size):
    from PIL import ImageFont
    return ImageFont.truetype(os.path.join(HERE, "fonts", "Montserrat-%s.ttf" % name), size)


def _wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if draw.textlength(test, font=font) <= max_w:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def category_of(text):
    t = tr_lower(text)
    if re.search(r"asgari ücret|emekli|memur|maaş|zam|akaryakıt|benzin|motorin|doğalgaz|elektrik|enflasyon|faiz|dolar|altın|vergi|kira", t):
        return "EKONOMİ"
    if re.search(r"savunma|siha|füze|tcg|kaan|ssb|msb|tatbikat", t):
        return "SAVUNMA"
    if re.search(r"deprem|yangın|sel|patlama|kaza", t):
        return "SON DAKİKA"
    if re.search(r"futbol|galatasaray|fenerbahçe|beşiktaş|trabzonspor|milli takım", t):
        return "SPOR"
    if re.search(r"abd|rusya|ukrayna|israil|gazze|iran|çin|suriye|trump|putin", t):
        return "DÜNYA"
    return "SON DAKİKA"


def make_card(photo_bytes, title, source):
    """1080x1350 markalı haber kartı (JPEG bayt)."""
    from PIL import Image, ImageDraw, ImageFilter, ImageOps
    W, H, PH = 1080, 1350, 820
    card = Image.new("RGB", (W, H), (8, 8, 10))
    # Fotoğraf: üst bölüme doldurarak kırp
    try:
        photo = Image.open(io.BytesIO(photo_bytes)).convert("RGB")
        photo = ImageOps.fit(photo, (W, PH), method=Image.LANCZOS, centering=(0.5, 0.4))
    except Exception:
        photo = Image.new("RGB", (W, PH), (40, 0, 6))
    card.paste(photo, (0, 0))
    # Alt kısma doğru kararan geçiş
    grad = Image.new("L", (1, PH))
    for y in range(PH):
        a = 0 if y < PH * 0.45 else int(255 * ((y - PH * 0.45) / (PH * 0.55)) ** 1.4)
        grad.putpixel((0, y), min(255, a))
    shade = Image.new("RGB", (W, PH), (8, 8, 10))
    card.paste(shade, (0, 0), grad.resize((W, PH)))
    d = ImageDraw.Draw(card)

    # Üst sol: kategori etiketi
    cat = category_of(title)
    f_tag = _font("ExtraBold", 34)
    tw = d.textlength(cat, font=f_tag)
    d.rounded_rectangle((48, 48, 48 + tw + 64, 112), radius=14, fill=(227, 6, 19))
    d.ellipse((66, 72, 82, 88), fill=(255, 255, 255))
    d.text((94, 59), cat, font=f_tag, fill=(255, 255, 255))
    # Üst sağ: logo
    try:
        logo = Image.open(os.path.join(HERE, "assets", "logo.png")).convert("RGB").resize((112, 112), Image.LANCZOS)
        mask = Image.new("L", (112, 112), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, 111, 111), fill=255)
        card.paste(logo, (W - 48 - 112, 36), mask)
    except Exception:
        pass

    # Başlık: sığana kadar küçült (en fazla 5 satır)
    title = re.sub(r"\s+", " ", title).strip()
    max_w = W - 2 * 72
    for size in (78, 72, 66, 60, 56, 52, 48):
        f_title = _font("ExtraBold", size)
        lines = _wrap(d, title, f_title, max_w)
        if len(lines) <= 5:
            break
    lines = lines[:5]
    line_h = int(size * 1.18)
    block_h = line_h * len(lines)
    y0 = min(PH - 40, H - 190 - block_h)
    d.rectangle((48, y0 + 8, 58, y0 + block_h - 8), fill=(227, 6, 19))
    for i, ln in enumerate(lines):
        d.text((76, y0 + i * line_h), ln, font=f_title, fill=(255, 255, 255))

    # Alt bilgi
    d.line((48, H - 120, W - 48, H - 120), fill=(60, 60, 66), width=2)
    f_foot = _font("Bold", 30)
    f_small = _font("SemiBold", 26)
    d.text((48, H - 92), "SON DAKİKA RADAR", font=f_foot, fill=(255, 255, 255))
    d.text((48 + d.textlength("SON DAKİKA RADAR", font=f_foot) + 16, H - 90), "• Telegram: @sondakikaradar", font=f_small, fill=(170, 170, 178))
    src = "Kaynak: %s" % source
    d.text((W - 48 - d.textlength(src, font=f_small), H - 90), src, font=f_small, fill=(170, 170, 178))

    out = io.BytesIO()
    card.save(out, "JPEG", quality=90, optimize=True, progressive=True)
    return out.getvalue()


def make_caption(title, body, source):
    t = tr_lower(title + " " + body)
    tags = ["#sondakika", "#haber", "#gündem"]
    for pat, extra in TOPIC_TAGS:
        if re.search(pat, t):
            tags += extra
            break
    tags = list(dict.fromkeys(tags))[:5]
    parts = ["🔴 " + title.strip(), ""]
    if body:
        parts += [body.strip(), ""]
    parts += ["📌 Kaynak: %s" % source, "📲 Anlık bildirim için Telegram kanalımız: t.me/sondakikaradar (profildeki bağlantı)", "", " ".join(tags)]
    return "\n".join(parts)[:2100]


# --------------------------------------------------------------------------
# KUYRUK
# --------------------------------------------------------------------------
def load_queue():
    if os.path.exists(QUEUE_FILE):
        with open(QUEUE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"items": [], "posted": []}


def save_queue(q):
    os.makedirs(IG_DIR, exist_ok=True)
    now = datetime.now(timezone.utc)
    q["posted"] = [p for p in q["posted"] if p["at"] >= (now - timedelta(days=3)).isoformat()][-200:]
    with open(QUEUE_FILE, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False, indent=1)


def can_queue(now, q):
    """Günlük sınır, iki paylaşım arası süre ve gece saati kontrolü."""
    local = now.astimezone(TR)
    if local.hour < 8 or local.hour >= 24:
        return False
    today = local.strftime("%Y-%m-%d")
    stamps = [p["at"] for p in q["posted"]] + [i["created"] for i in q["items"]]
    if sum(1 for s in stamps if datetime.fromisoformat(s).astimezone(TR).strftime("%Y-%m-%d") == today) >= IG_MAX_PER_DAY:
        return False
    last = max(stamps) if stamps else None
    return not last or (now - datetime.fromisoformat(last)).total_seconds() / 60 >= IG_MIN_GAP_MIN


def enqueue(item_id, photo_bytes, title, body, source, now=None):
    now = now or datetime.now(timezone.utc)
    q = load_queue()
    if any(i["id"] == item_id for i in q["items"]) or any(p["id"] == item_id for p in q["posted"]):
        return False
    if not can_queue(now, q):
        return False
    os.makedirs(CARD_DIR, exist_ok=True)
    fname = "%s-%s.jpg" % (now.astimezone(TR).strftime("%Y%m%d%H%M"), re.sub(r"[^a-zA-Z0-9]", "", item_id)[:12])
    with open(os.path.join(CARD_DIR, fname), "wb") as f:
        f.write(make_card(photo_bytes, title, source))
    q["items"].append({"id": item_id, "file": fname, "caption": make_caption(title, body, source), "created": now.isoformat()})
    save_queue(q)
    return True


# --------------------------------------------------------------------------
# PAYLAŞIM (Instagram Graph API)
# --------------------------------------------------------------------------
def api(method, path, params):
    data = urllib.parse.urlencode(params).encode() if method == "POST" else None
    url = "%s/%s" % (GRAPH, path) + ("" if method == "POST" else "?" + urllib.parse.urlencode(params))
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode() or "{}")


def publish_one(token, ig_user, image_url, caption):
    c = api("POST", "%s/media" % ig_user, {"image_url": image_url, "caption": caption, "access_token": token})
    cid = c.get("id")
    if not cid:
        return False, c
    for _ in range(20):
        st = api("GET", cid, {"fields": "status_code", "access_token": token}).get("status_code")
        if st == "FINISHED":
            break
        if st == "ERROR":
            return False, {"error": "konteyner hatası"}
        time.sleep(3)
    p = api("POST", "%s/media_publish" % ig_user, {"creation_id": cid, "access_token": token})
    return ("id" in p), p


def cleanup_cards(q, keep=30):
    files = sorted(f for f in os.listdir(CARD_DIR) if f.endswith(".jpg")) if os.path.isdir(CARD_DIR) else []
    pending = {i["file"] for i in q["items"]}
    for f in files[:-keep]:
        if f not in pending:
            os.remove(os.path.join(CARD_DIR, f))


def publish_queue():
    token, ig_user = os.environ.get("IG_ACCESS_TOKEN"), os.environ.get("IG_USER_ID")
    if not token or not ig_user:
        print("IG_ACCESS_TOKEN / IG_USER_ID yok; Instagram paylaşımı atlandı.")
        return
    q = load_queue()
    if not q["items"]:
        print("Instagram kuyruğu boş.")
        return
    remaining = []
    for it in q["items"]:
        url = "https://raw.githubusercontent.com/%s/main/ig/cards/%s" % (REPO, it["file"])
        ok, resp = publish_one(token, ig_user, url, it["caption"])
        if ok:
            print("  ✓ Instagram'da paylaşıldı: %s" % it["file"])
            q["posted"].append({"id": it["id"], "media": resp.get("id"), "at": datetime.now(timezone.utc).isoformat()})
        else:
            tries = it.get("tries", 0) + 1
            print("  ✗ Instagram hatası (%d. deneme): %s" % (tries, json.dumps(resp, ensure_ascii=False)[:300]))
            if tries < 3:
                it["tries"] = tries
                remaining.append(it)
    q["items"] = remaining
    cleanup_cards(q)
    save_queue(q)


def load_env():
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            if "=" in line and not line.startswith("#"):
                k, v = line.strip().split("=", 1)
                os.environ.setdefault(k, v)


if __name__ == "__main__":
    load_env()
    if "--test-card" in sys.argv:
        photo = urllib.request.urlopen(urllib.request.Request(sys.argv[-1], headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read() if sys.argv[-1].startswith("http") else b""
        os.makedirs(CARD_DIR, exist_ok=True)
        with open(os.path.join(CARD_DIR, "ornek.jpg"), "wb") as f:
            f.write(make_card(photo, "Asgari ücrete yüzde 30 zam: Yeni rakam 2027 için belli oldu", "AA"))
        print(os.path.join(CARD_DIR, "ornek.jpg"))
    elif "--publish" in sys.argv:
        publish_queue()
