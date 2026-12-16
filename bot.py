#!/usr/bin/env python3
"""
Son Dakika Radar - otomatik haber botu
- RSS kaynaklarından fotoğraflı haberleri, herkese açık resmi Telegram
  kanallarından videolu/fotoğraflı haberleri çeker.
- Önemli olanları puanlar, daha önce atılmış olanları atlar.
- (İsteğe bağlı) Gemini ile metni kendi cümlelerimizle yeniden yazar.
- Telegram kanalına fotoğraf / video / metin olarak gönderir.

Sadece Python standart kütüphanesi kullanılır (kurulum gerekmez).

Kullanım:
  python3 bot.py              -> bir tur çalış, yeni haberleri at
  python3 bot.py --dry-run    -> hiçbir şey göndermeden ne atacağını göster
  python3 bot.py --piyasa     -> piyasa özeti (dolar/euro/altın) at
"""
import html
import json
import os
import re
import sys
import time
import uuid
import hashlib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# --------------------------------------------------------------------------
# AYARLAR
# --------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
TR = timezone(timedelta(hours=3))

CHANNEL_TAG = "@sondakikaradar"

MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "1"))     # bir turda en fazla
MAX_PER_DAY = int(os.environ.get("MAX_PER_DAY", "15"))    # günde en fazla (az ama öz)
DAY_START_HOUR = 7                                        # gündüz yayını 07:00-24:00 arasına yayılır
NIGHT_MAX = 2                                             # gece (00:00-07:00) en fazla bu kadar (yalnızca çok büyük haber)
MIN_GAP_MIN = int(os.environ.get("MIN_GAP_MIN", "45"))    # iki haber arası en az dakika
BREAKING_SCORE = 16.0                                     # bu puanın üstü beklemeden gider
MAX_AGE_MIN = int(os.environ.get("MAX_AGE_MIN", "120"))   # bundan eski haber atılmaz
MIN_SCORE = float(os.environ.get("MIN_SCORE", "6"))       # bu puanın altı atılmaz
NIGHT_MIN_SCORE = 12.0                                    # 01:00-07:00 arası eşik
GEMINI_MODELS = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash,gemini-3.1-flash-lite,gemini-flash-lite-latest").split(",")

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

# (kaynak adı, RSS adresi, güven/önem çarpanı)
RSS_SOURCES = [
    ("AA", "https://www.aa.com.tr/tr/rss/default?cat=guncel", 1.5),
    ("TRT Haber", "https://www.trthaber.com/sondakika_articles.rss", 1.4),
    ("NTV", "https://www.ntv.com.tr/son-dakika.rss", 1.3),
    ("Habertürk", "https://www.haberturk.com/rss", 1.0),
    ("Sözcü", "https://www.sozcu.com.tr/feeds-son-dakika", 1.0),
    ("CNN Türk", "https://www.cnnturk.com/feed/rss/all/news", 1.0),
    ("Hürriyet", "https://www.hurriyet.com.tr/rss/gundem", 0.9),
    ("Milliyet", "https://www.milliyet.com.tr/rss/rssnew/sondakikarss.xml", 0.9),
    ("Sabah", "https://www.sabah.com.tr/rss/sondakika.xml", 0.9),
    ("BBC Türkçe", "https://feeds.bbci.co.uk/turkce/rss.xml", 1.0),
]

# Herkese açık, resmi/doğrulanmış Telegram kanalları (video buradan gelir)
TG_SOURCES = [
    ("AA", "anadoluajansi", 1.5),
    ("TRT Haber", "trthaberdijital", 1.4),
    ("İHA", "ihacomtr", 1.2),
]

# Önem kelimeleri -> puan
HOT_WORDS = {
    "son dakika": 2, "flaş": 2, "acil": 1.5, "deprem": 2.5, "patlama": 2.5,
    "saldırı": 2.5, "füze": 2, "savaş": 2, "operasyon": 1.5, "gözaltı": 1.5,
    "tutuklandı": 1.5, "hayatını kaybetti": 2, "öldü": 1.5, "yaralı": 1.5,
    "şehit": 2.5, "erdoğan": 1.5, "cumhurbaşkanı": 1.2, "bakan": 1,
    "merkez bankası": 2, "faiz": 1.5, "dolar": 1.2, "asgari ücret": 2.5,
    "emekli": 1.5, "zam": 1.5, "seçim": 1.5, "trump": 1.5, "putin": 1.5,
    "netanyahu": 1.5, "israil": 1.2, "gazze": 1.2, "ukrayna": 1, "rusya": 1,
    "nato": 1.2, "abd": 0.8, "savunma": 1.2, "siha": 1.5, "kaan": 1.5,
    "tcg": 1.5, "ssb": 1.2, "msb": 1.2, "yangın": 1.5, "sel": 1.2,
    "kaza": 1, "istifa": 2, "açıklama": 0.5, "karar": 0.8, "yasak": 1.2,
}

# Bu kalıpları içeren başlıklar çöp/SEO içeriği sayılır, atılmaz
JUNK_PATTERNS = [
    r"\bmi oldu\b", r"\bne zaman\b", r"\bnerede\b", r"\bkaçta\b", r"\bhangi kanalda\b",
    r"\bcanlı izle\b", r"\bburç", r"namaz vakti", r"hava durumu", r"\bdizi\b",
    r"\bbölüm\b", r"\bfragman", r"\bkimdir\b", r"\bnedir\b", r"\bkaç yaşında\b",
    r"\bşans oyunu\b", r"\bloto\b", r"\btahmin", r"\bsonuçları açıklandı mı\b",
    r"\bmaç özeti\b", r"\bilan\b", r"\breklam\b", r"\?.*\?",
]

FLAGS = [
    (r"\b(abd|amerika|trump|beyaz saray|washington)\b", "🇺🇸"),
    (r"\b(rusya|putin|moskova|kremlin)\b", "🇷🇺"),
    (r"\b(ukrayna|zelenski|kiev|kyiv)\b", "🇺🇦"),
    (r"\b(israil|netanyahu|tel aviv)\b", "🇮🇱"),
    (r"\b(gazze|filistin|hamas)\b", "🇵🇸"),
    (r"\b(iran|tahran)\b", "🇮🇷"),
    (r"\b(çin|pekin|şi cinping)\b", "🇨🇳"),
    (r"\b(suriye|şam)\b", "🇸🇾"),
    (r"\b(almanya|berlin)\b", "🇩🇪"),
    (r"\b(azerbaycan|aliyev|bakü)\b", "🇦🇿"),
]


# --------------------------------------------------------------------------
# YARDIMCILAR
# --------------------------------------------------------------------------
def load_env():
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def http_get(url, timeout=20, binary=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if binary else data.decode("utf-8", errors="replace")


def strip_html(s):
    s = re.sub(r"<br\s*/?>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"[ \t\r\f\v]+", " ", s).strip()


def tr_lower(s):
    return (s or "").replace("I", "ı").replace("İ", "i").lower()


def norm_tokens(s):
    s = tr_lower(s)
    s = re.sub(r"[^\wçğıöşü ]", " ", s)
    stop = {"ve", "ile", "bir", "bu", "da", "de", "için", "son", "dakika", "the", "o", "mi", "ne"}
    return {w for w in s.split() if len(w) > 2 and w not in stop}


def similar(a, b):
    ta, tb = norm_tokens(a), norm_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(min(len(ta), len(tb)))


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=TR)
    return d


def item_id(link, title):
    return hashlib.sha1((link or title).encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# KAYNAKLARI OKU
# --------------------------------------------------------------------------
def local(tag):
    return tag.rsplit("}", 1)[-1]


def fetch_rss(name, url, weight):
    items = []
    try:
        root = ET.fromstring(http_get(url).encode("utf-8"))
    except Exception as e:
        print("  ! %s okunamadı: %s" % (name, e))
        return items
    nodes = [n for n in root.iter() if local(n.tag) in ("item", "entry")]
    for n in nodes:
        f = {"title": "", "summary": "", "link": "", "date": None, "image": None}
        for c in n:
            t = local(c.tag)
            txt = (c.text or "").strip()
            if t == "title":
                f["title"] = strip_html(txt)
            elif t in ("description", "summary") and not f["summary"]:
                f["summary"] = txt
                m = re.search(r'<img[^>]+src="([^"]+)"', txt)
                if m and not f["image"]:
                    f["image"] = m.group(1)
            elif t == "link":
                f["link"] = txt or c.attrib.get("href", "") or f["link"]
            elif t == "id" and not f["link"] and txt.startswith("http"):
                f["link"] = txt
            elif t in ("pubDate", "published", "updated", "date") and not f["date"]:
                f["date"] = parse_date(txt)
            elif t in ("enclosure", "content", "thumbnail") and c.attrib.get("url"):
                typ = c.attrib.get("type", "image")
                if ("image" in typ or t == "thumbnail") and not f["image"]:
                    f["image"] = c.attrib["url"]
            elif t == "image":
                u = c.attrib.get("url") or txt
                if u.startswith("http") and not f["image"]:
                    f["image"] = u
        if not f["title"]:
            continue
        items.append({
            "id": item_id(f["link"], f["title"]),
            "source": name, "weight": weight, "kind": "rss",
            "title": f["title"], "summary": strip_html(f["summary"]),
            "link": f["link"], "date": f["date"], "image": f["image"], "video": None,
        })
    return items


def fetch_tg(name, username, weight):
    items = []
    try:
        page = http_get("https://t.me/s/" + username)
    except Exception as e:
        print("  ! %s (t.me) okunamadı: %s" % (name, e))
        return items
    blocks = page.split('<div class="tgme_widget_message_wrap')[1:]
    for b in blocks:
        m = re.search(r'data-post="([^"]+)"', b)
        if not m:
            continue
        post = m.group(1)
        tm = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, re.S)
        text = strip_html(tm.group(1)) if tm else ""
        dm = re.search(r'datetime="([^"]+)"', b)
        vm = re.search(r'<video[^>]+src="([^"]+)"', b)
        pm = re.search(r"tgme_widget_message_photo_wrap[^>]*background-image:url\('([^']+)'\)", b)
        if not text:
            continue
        lines = [l for l in text.split("\n") if l.strip()]
        title = lines[0][:200]
        items.append({
            "id": "tg-" + post.replace("/", "-"),
            "source": name, "weight": weight, "kind": "tg",
            "title": title, "summary": "\n".join(lines[1:]),
            "link": "https://t.me/" + post, "date": parse_date(dm.group(1)) if dm else None,
            "image": pm.group(1) if pm else None,
            "video": html.unescape(vm.group(1)) if vm else None,
        })
    return items


def fetch_og_image(url):
    try:
        page = http_get(url, timeout=15)
    except Exception:
        return None
    m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', page) or \
        re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', page)
    return html.unescape(m.group(1)) if m else None


# --------------------------------------------------------------------------
# SEÇİM
# --------------------------------------------------------------------------
def is_junk(title):
    t = tr_lower(title)
    return any(re.search(p, t) for p in JUNK_PATTERNS) or len(title) < 20


def score_items(items):
    for it in items:
        text = tr_lower(it["title"] + " " + it["summary"][:300])
        s = sum(v for k, v in HOT_WORDS.items() if k in text)
        # Aynı haberi kaç farklı kaynak veriyor? (en güçlü "bomba" sinyali)
        others = {o["source"] for o in items
                  if o["source"] != it["source"] and similar(o["title"], it["title"]) >= 0.5}
        it["sources_count"] = 1 + len(others)
        s += 2.0 * len(others)
        if it["video"]:
            s += 2
        elif it["image"]:
            s += 0.5
        it["score"] = round(s * it["weight"], 2)
    return items


def select(items, state, now):
    posted_titles = [p["title"] for p in state["posted"]]
    posted_ids = {p["id"] for p in state["posted"]}
    hour = now.astimezone(TR).hour
    threshold = NIGHT_MIN_SCORE if 1 <= hour < 7 else MIN_SCORE
    fresh = []
    for it in items:
        if it["id"] in posted_ids or is_junk(it["title"]):
            continue
        if it["date"] and now - it["date"] > timedelta(minutes=MAX_AGE_MIN):
            continue
        if it["date"] is None and it["kind"] == "rss":
            continue
        if any(similar(it["title"], t) >= 0.6 for t in posted_titles):
            continue
        fresh.append(it)
    fresh.sort(key=lambda x: x["score"], reverse=True)
    picked = []
    for it in fresh:
        if it["score"] < threshold:
            break
        if any(similar(it["title"], p["title"]) >= 0.5 for p in picked):
            continue
        picked.append(it)
        if len(picked) >= MAX_PER_RUN:
            break
    return picked, fresh


# --------------------------------------------------------------------------
# METİN
# --------------------------------------------------------------------------
def pick_emoji(text):
    t = tr_lower(text)
    for pat, flag in FLAGS:
        if re.search(pat, t):
            return flag
    if re.search(r"\b(savunma|siha|füze|tcg|kaan|ssb|msb|tatbikat|asker)", t):
        return "🛡️"
    if re.search(r"\b(dolar|euro|altın|faiz|borsa|enflasyon|merkez bankası|zam|asgari ücret)", t):
        return "💵"
    if re.search(r"\b(deprem|yangın|sel|patlama|kaza)", t):
        return "⚠️"
    if re.search(r"\b(futbol|galatasaray|fenerbahçe|beşiktaş|trabzonspor|milli takım)", t):
        return "⚽"
    return "🇹🇷"


def first_sentences(s, limit=420):
    s = re.sub(r"\s+", " ", s or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    p = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: p + 1] if p > 120 else cut.rsplit(" ", 1)[0] + "…"


def gemini_rewrite(it):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    prompt = (
        "Sen profesyonel bir Türkçe haber editörüsün. Aşağıdaki haberi Telegram haber kanalı için "
        "KENDİ CÜMLELERİNLE yeniden yaz. Kurallar: tarafsız ol, yorum ve abartı ekleme, "
        "kaynakta olmayan bilgi ekleme, doğrulanmamışsa 'iddia' de. "
        "Başlık Türkçe cümle düzeninde olsun: sadece ilk harf ve özel isimler büyük, her kelime büyük harfle BAŞLAMASIN. "
        "JSON döndür: {\"title\": kısa çarpıcı başlık (en fazla 90 karakter, emoji yok), "
        "\"body\": 2-3 cümlelik net özet (en fazla 450 karakter), "
        "\"ig_title\": Instagram kartı başlığı: haber birinin AÇIKLAMASI ise 'Ad Soyad: (konu hk.)' biçiminde "
        "(ör. 'Vedat Işıkhan: (Asgari ücret hk.)'), değilse en fazla 70 karakterlik çarpıcı başlık, "
        "\"ig_text\": Instagram kartı metni: açıklamaysa en çarpıcı sözü tırnak içinde aynen ver, değilse en önemli bilgiyi "
        "veren 1-2 cümle (en fazla 200 karakter)}.\n\n"
        "BAŞLIK: %s\nMETİN: %s" % (it["title"], it["summary"][:2000])
    )
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
    }).encode("utf-8")
    for model in GEMINI_MODELS:
        url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model.strip()
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key})
            with urllib.request.urlopen(req, timeout=40) as r:
                out = json.loads(r.read().decode("utf-8"))
            txt = out["candidates"][0]["content"]["parts"][0]["text"]
            d = json.loads(txt)
            if isinstance(d, list):
                d = d[0]
            if d.get("title") and d.get("body"):
                print("  (metin %s ile yazıldı)" % model)
                return d
        except Exception as e:
            print("  ! Gemini (%s) hatası: %s" % (model, e))
    print("  ! Gemini kullanılamadı, şablon kullanılacak")
    return None


def compose(it):
    ai = gemini_rewrite(it)
    title = ai["title"] if ai else it["title"]
    body = ai["body"] if ai else first_sentences(it["summary"])
    if tr_lower(body).startswith(tr_lower(title)[:40]):
        body = body[len(title):].strip(" .-–—:")
    it["_title"], it["_body"] = title.strip(), body
    it["_ig_title"] = ((ai or {}).get("ig_title") or title).strip()
    it["_ig_text"] = ((ai or {}).get("ig_text") or "").strip()
    emoji = pick_emoji(title + " " + body)
    e = lambda x: html.escape(x, quote=False)
    parts = ["🔴 #SONDAKİKA", "", "%s <b>%s</b>" % (emoji, e(title.strip()))]
    if body:
        parts += ["", e(body)]
    parts += ["", "📲 %s" % CHANNEL_TAG]
    text = "\n".join(parts)
    if len(text) > 1000:  # medya altı yazı sınırı 1024
        keep = 1000 - (len(text) - len(e(body)))
        text = text.replace(e(body), e(body)[:keep].rsplit(" ", 1)[0] + "…")
    return text


# --------------------------------------------------------------------------
# TELEGRAM
# --------------------------------------------------------------------------
def tg_call(method, fields=None, files=None):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = "https://api.telegram.org/bot%s/%s" % (token, method)
    if files:
        boundary = uuid.uuid4().hex
        chunks = []
        for k, v in (fields or {}).items():
            chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode("utf-8"))
        for k, (fname, data, ctype) in files.items():
            chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (boundary, k, fname, ctype)).encode("utf-8"))
            chunks.append(data)
            chunks.append(b"\r\n")
        chunks.append(("--%s--\r\n" % boundary).encode("utf-8"))
        req = urllib.request.Request(url, data=b"".join(chunks),
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    else:
        req = urllib.request.Request(url, data=json.dumps(fields or {}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode("utf-8", errors="replace") or "{}")


def send_post(it, text):
    chat = os.environ.get("CHANNEL_ID", CHANNEL_TAG)
    base = {"chat_id": chat, "caption": text, "parse_mode": "HTML"}
    attempts = []
    if it.get("video"):
        attempts.append(("sendVideo", "video", it["video"], "video.mp4", "video/mp4"))
    if it.get("image"):
        attempts.append(("sendPhoto", "photo", it["image"], "photo.jpg", "image/jpeg"))
    for method, field, media_url, fname, ctype in attempts:
        # 1) Telegram'ın adresten kendisinin indirmesi
        fields = dict(base)
        fields[field] = media_url
        if field == "video":
            fields["supports_streaming"] = True
        r = tg_call(method, fields)
        if r.get("ok"):
            return r
        # 2) Biz indirip yükleyelim (50 MB sınırı)
        try:
            data = http_get(media_url, timeout=60, binary=True)
            if len(data) < 49 * 1024 * 1024:
                r = tg_call(method, {k: str(v) for k, v in base.items()}, files={field: (fname, data, ctype)})
                if r.get("ok"):
                    return r
        except Exception as e:
            print("  ! medya indirilemedi: %s" % e)
        print("  ! %s başarısız: %s" % (method, r.get("description")))
    return tg_call("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "link_preview_options": {"is_disabled": True}})


# --------------------------------------------------------------------------
# INSTAGRAM (yalnızca en güçlü, fotoğraflı haberler; kart ig.py ile çizilir, paylaşım ig.py --publish)
# --------------------------------------------------------------------------
def maybe_instagram(it, now):
    """Telegram'a atılan güçlü, fotoğraflı haber -> Instagram gönderisi (kart); kotası varsa hikâye de olur."""
    if not os.environ.get("IG_ACCESS_TOKEN") or not it.get("image"):
        return
    try:
        import ig
        bonus = ig.ig_bonus(it["title"] + " " + it.get("summary", "")[:300])
        total = it["score"] + bonus
        title = it.get("_ig_title") or it.get("_title") or it["title"]
        body = it.get("_ig_text") or it.get("_body") or ""
        photo = http_get(it["image"], timeout=30, binary=True)
        if total >= ig.IG_MIN_SCORE and ig.enqueue(it["id"], photo, title, body, it["source"], now):
            print("  ➕ Instagram gönderi kuyruğuna eklendi (puan %.1f + %d)" % (it["score"], bonus))
        if total >= ig.IG_MIN_SCORE - 3 and ig.enqueue(it["id"], photo, title, body, it["source"], now, kind="story"):
            print("  📖 Instagram hikâye kuyruğuna eklendi")
    except Exception as e:
        print("  ! Instagram içeriği hazırlanamadı: %s" % e)


def instagram_reels(items, now, dry=False):
    """Resmî kanallardaki (AA, TRT Haber, İHA) yeni haber videolarından en iyisini Reels yapar (Telegram'dan bağımsız)."""
    if not os.environ.get("IG_ACCESS_TOKEN"):
        return
    try:
        import ig
        q = ig.load_queue()
        if not ig.can_queue(now, q, "reel"):
            return
        done = {x["id"] for x in q["items"] + q["posted"]}
        cands = []
        for it in items:
            if not it.get("video") or is_junk(it["title"]) or ("reel:" + it["id"]) in done:
                continue
            if not it.get("date") or now - it["date"] > timedelta(hours=12):
                continue
            age_h = (now - it["date"]).total_seconds() / 3600
            # yeni video öne geçer (saat başına 0,5 puan düşer)
            total = it["score"] + ig.ig_bonus(it["title"] + " " + it.get("summary", "")[:300]) - 0.5 * age_h
            if total >= ig.REELS_MIN_SCORE:
                cands.append((total, it))
        if not cands:
            return
        cands.sort(key=lambda x: x[0], reverse=True)
        total, it = cands[0]
        print("\n🎬 Reels adayı (%.1f, %s): %s" % (total, it["source"], it["title"][:90]))
        if dry:
            return
        compose(it)
        video = http_get(it["video"], timeout=120, binary=True)
        if ig.enqueue(it["id"], None, it.get("_ig_title") or it.get("_title") or it["title"], it.get("_ig_text") or it.get("_body") or "", it["source"], now, kind="reel", video_bytes=video):
            print("  🎬 Reels kuyruğuna eklendi")
    except Exception as e:
        print("  ! Reels hazırlanamadı: %s" % e)


# --------------------------------------------------------------------------
# DURUM
# --------------------------------------------------------------------------
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"posted": [], "day": "", "day_count": 0}


def save_state(state, now):
    cutoff = (now - timedelta(days=3)).isoformat()
    state["posted"] = [p for p in state["posted"] if p["at"] >= cutoff][-600:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


# --------------------------------------------------------------------------
# PİYASA
# --------------------------------------------------------------------------
def piyasa(dry):
    d = json.loads(http_get("https://finans.truncgil.com/today.json"))

    def row(label, key, unit="₺"):
        v = d.get(key) or {}
        ch = v.get("Değişim", "")
        arrow = "▲" if ch and "-" not in ch else ("▼" if ch else "")
        return "%s <b>%s %s</b>  %s %s" % (label, v.get("Satış", "-"), unit, arrow, ch)

    now = datetime.now(TR)
    text = "\n".join([
        "💵 <b>PİYASALAR | %s</b>" % now.strftime("%d.%m.%Y %H:%M"), "",
        row("🇺🇸 Dolar:", "USD"), row("🇪🇺 Euro:", "EUR"), row("🇬🇧 Sterlin:", "GBP"), "",
        row("🟡 Gram altın:", "gram-altin"), row("🟡 Çeyrek altın:", "ceyrek-altin"),
        row("🟡 Ons altın:", "ons", ""), "",
        "📲 %s" % CHANNEL_TAG,
    ])
    print(text)
    if not dry:
        r = tg_call("sendMessage", {"chat_id": os.environ.get("CHANNEL_ID", CHANNEL_TAG), "text": text, "parse_mode": "HTML"})
        print("Gönderildi" if r.get("ok") else "HATA: %s" % r)


# --------------------------------------------------------------------------
def main():
    load_env()
    dry = "--dry-run" in sys.argv
    if "--piyasa" in sys.argv:
        return piyasa(dry)
    if not dry and not os.environ.get("TELEGRAM_BOT_TOKEN"):
        sys.exit("TELEGRAM_BOT_TOKEN yok (.env dosyasına veya GitHub Secrets'a ekleyin)")

    now = datetime.now(timezone.utc)
    state = load_state()
    today = now.astimezone(TR).strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"], state["day_count"], state["night_count"] = today, 0, 0

    items = []
    for name, url, w in RSS_SOURCES:
        got = fetch_rss(name, url, w)
        print("  %-11s %3d haber" % (name, len(got)))
        items += got
    for name, user, w in TG_SOURCES:
        got = fetch_tg(name, user, w)
        print("  %-11s %3d gönderi (Telegram)" % (name, len(got)))
        items += got

    score_items(items)
    picked, fresh = select(items, state, now)
    print("\nYeni ve uygun: %d | Seçilen: %d | Bugün atılan: %d/%d"
          % (len(fresh), len(picked), state["day_count"], MAX_PER_DAY))
    for it in fresh[:8]:
        print("  %5.1f  [%s x%d] %s%s" % (it["score"], it["source"], it["sources_count"], it["title"][:90],
                                        " 🎥" if it["video"] else (" 🖼" if it["image"] else "")))

    # Kota güne yayılır: 07:00'den itibaren saat ilerledikçe hak açılır (sabah hepsi bitmesin, akşam da haber gitsin).
    local = now.astimezone(TR)
    night = local.hour < DAY_START_HOUR
    if picked:
        if night:
            if state.get("night_count", 0) >= NIGHT_MAX or picked[0]["score"] < BREAKING_SCORE:
                print("Gece: yalnızca çok büyük haber (en fazla %d)." % NIGHT_MAX)
                picked = []
        else:
            elapsed = (local.hour - DAY_START_HOUR) + local.minute / 60.0
            allowed = 1 + int(MAX_PER_DAY * elapsed / (24 - DAY_START_HOUR))
            day_used = state["day_count"] - state.get("night_count", 0)
            if day_used >= allowed and picked[0]["score"] < BREAKING_SCORE:
                print("Kota güne yayılıyor: şu ana kadar %d hak, %d kullanıldı." % (allowed, day_used))
                picked = []

    last = state.get("last_post_at")
    if picked and last and picked[0]["score"] < BREAKING_SCORE:
        gap = (now - datetime.fromisoformat(last)).total_seconds() / 60
        if gap < MIN_GAP_MIN:
            print("Son haberden bu yana %d dk geçti (en az %d). Bu tur atlanıyor." % (gap, MIN_GAP_MIN))
            picked = []

    for it in picked:
        if state["day_count"] >= MAX_PER_DAY:
            print("Günlük sınıra ulaşıldı.")
            break
        if not it["image"] and not it["video"] and it["link"] and it["kind"] == "rss":
            it["image"] = fetch_og_image(it["link"])
        text = compose(it)
        print("\n----- GÖNDERİ (%s) -----\n%s\nmedya: %s" % (it["source"], text, "video" if it["video"] else (it["image"] or "yok")))
        if dry:
            continue
        r = send_post(it, text)
        if r.get("ok"):
            maybe_instagram(it, now)
            state["day_count"] += 1
            state["posted"].append({"id": it["id"], "title": it["title"], "at": now.isoformat()})
            state["last_post_at"] = now.isoformat()
            if now.astimezone(TR).hour < DAY_START_HOUR:
                state["night_count"] = state.get("night_count", 0) + 1
            print("  ✓ gönderildi")
        else:
            print("  ✗ HATA: %s" % r)
        time.sleep(3)

    instagram_reels(items, now, dry)

    if not dry:
        # Atılan ama çok benzer olanlar da tekrar denenmesin diye seçilenleri kaydettik
        save_state(state, now)


if __name__ == "__main__":
    main()
