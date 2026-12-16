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

IG_MAX_PER_DAY = int(os.environ.get("IG_MAX_PER_DAY", "10"))
IG_MIN_GAP_MIN = int(os.environ.get("IG_MIN_GAP_MIN", "60"))
IG_MIN_SCORE = float(os.environ.get("IG_MIN_SCORE", "9"))
REELS_MAX_PER_DAY = int(os.environ.get("REELS_MAX_PER_DAY", "5"))
REELS_MIN_GAP_MIN = int(os.environ.get("REELS_MIN_GAP_MIN", "120"))
REELS_MIN_SCORE = float(os.environ.get("REELS_MIN_SCORE", "1"))
STORY_MAX_PER_DAY = int(os.environ.get("STORY_MAX_PER_DAY", "3"))
STORY_MIN_GAP_MIN = int(os.environ.get("STORY_MIN_GAP_MIN", "180"))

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


def first_sentence(text, limit=120):
    t = re.sub(r"\s+", " ", text or "").strip()
    m = re.match(r"(.{30,%d}?[.!?])(\s|$)" % limit, t)
    if m:
        return m.group(1)
    return (t[:limit].rsplit(" ", 1)[0] + "…") if len(t) > limit else t


def draw_layout(img, title, sub, bottom, transparent=False):
    """Ortak haber düzeni (img RGBA, yerinde çizer): alt koyu geçiş, sol beyaz dikey şerit + logo + dikey marka/kategori,
    altta kalın başlık ve özet cümle. bottom: yazının biteceği y (Instagram arayüzü için güvenli alan)."""
    from PIL import Image, ImageDraw
    W, H = img.size
    # Alt kısma koyu geçiş
    grad = Image.new("L", (1, H))
    start = int(H * 0.42)
    for y in range(H):
        a = 0 if y < start else int(225 * min(1.0, ((y - start) / float(H - start)) ** 0.9))
        grad.putpixel((0, y), a)
    img.alpha_composite(Image.merge("RGBA", (Image.new("L", (W, H), 6),) * 3 + (grad.resize((W, H)),)))
    d = ImageDraw.Draw(img)
    # Sol beyaz şerit
    sx0, sx1, logo_d = 34, 96, 132
    top = int(H * 0.12)
    d.rounded_rectangle((sx0, top + logo_d // 2, sx1, H - 64), radius=31, fill=(255, 255, 255, 245))
    # Dikey yazı (aşağıdan yukarı): SON DAKİKA RADAR • KATEGORİ
    cat = category_of(title)
    f_v = _font("ExtraBold", 26)
    label_a, label_b = "SON DAKİKA RADAR  •  ", cat
    tw = int(d.textlength(label_a + label_b, font=f_v)) + 8
    txt = Image.new("RGBA", (tw, 40), (0, 0, 0, 0))
    td = ImageDraw.Draw(txt)
    td.text((0, 4), label_a, font=f_v, fill=(20, 20, 24, 255))
    td.text((td.textlength(label_a, font=f_v), 4), label_b, font=f_v, fill=(227, 6, 19, 255))
    txt = txt.rotate(90, expand=True)
    img.alpha_composite(txt, (sx0 + (sx1 - sx0 - txt.width) // 2 + 1, H - 96 - txt.height))
    # Logo (şeridin üstünde, beyaz halkalı daire)
    try:
        logo = Image.open(os.path.join(HERE, "assets", "logo.png")).convert("RGB").resize((logo_d - 12, logo_d - 12), Image.LANCZOS)
        cx = (sx0 + sx1) // 2
        d.ellipse((cx - logo_d // 2, top, cx + logo_d // 2, top + logo_d), fill=(255, 255, 255, 255))
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, logo.width - 1, logo.height - 1), fill=255)
        img.paste(logo, (cx - logo.width // 2, top + 6), mask)
    except Exception:
        pass
    # Başlık + özet
    x0, max_w = 126, W - 126 - 56
    title = re.sub(r"\s+", " ", title).strip()
    for size in (60, 56, 52, 48, 44, 40):
        f_t = _font("ExtraBold", size)
        tl = _wrap(d, title, f_t, max_w)
        if len(tl) <= 4:
            break
    tl = tl[:4]
    f_s = _font("Bold", max(32, int(size * 0.74)))
    sl = _wrap(d, sub, f_s, max_w)[:4] if sub else []
    lh_t, lh_s = int(size * 1.17), int(f_s.size * 1.3)
    total = lh_t * len(tl) + (24 + lh_s * len(sl) if sl else 0)
    y = bottom - total
    for ln in tl:
        d.text((x0, y), ln, font=f_t, fill=(255, 255, 255, 255))
        y += lh_t
    if sl:
        y += 24
        for ln in sl:
            d.text((x0, y), ln, font=f_s, fill=(255, 255, 255, 255))
            y += lh_s


def make_card(photo_bytes, title, source, sub="", swipe=True):
    """1080x1350 gönderi kartı: fotoğraf tam ekran + ortak haber düzeni (JPEG bayt)."""
    from PIL import Image, ImageOps
    W, H = 1080, 1350
    try:
        photo = ImageOps.fit(Image.open(io.BytesIO(photo_bytes)).convert("RGB"), (W, H), method=Image.LANCZOS, centering=(0.5, 0.35))
    except Exception:
        photo = Image.new("RGB", (W, H), (40, 0, 6))
    img = photo.convert("RGBA")
    draw_layout(img, title, sub, bottom=H - 92)
    if swipe:
        from PIL import ImageDraw
        d = ImageDraw.Draw(img)
        f = _font("Bold", 24)
        t = "FOTOĞRAFI KAYDIR  →"
        d.text((W - 56 - d.textlength(t, font=f), H - 58), t, font=f, fill=(235, 235, 240, 255))
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=90, optimize=True, progressive=True)
    return out.getvalue()


def make_clean_slide(photo_bytes):
    """Kaydırmalı gönderinin 2. sayfası: yazısız fotoğraf (4:5), sol üstte küçük logo."""
    from PIL import Image, ImageOps, ImageDraw
    W, H = 1080, 1350
    try:
        photo = ImageOps.fit(Image.open(io.BytesIO(photo_bytes)).convert("RGB"), (W, H), method=Image.LANCZOS, centering=(0.5, 0.4))
    except Exception:
        photo = Image.new("RGB", (W, H), (40, 0, 6))
    try:
        logo = Image.open(os.path.join(HERE, "assets", "logo.png")).convert("RGB").resize((96, 96), Image.LANCZOS)
        ring = Image.new("L", (108, 108), 0)
        ImageDraw.Draw(ring).ellipse((0, 0, 107, 107), fill=255)
        photo.paste(Image.new("RGB", (108, 108), (255, 255, 255)), (40, 40), ring)
        mask = Image.new("L", (96, 96), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, 95, 95), fill=255)
        photo.paste(logo, (46, 46), mask)
    except Exception:
        pass
    out = io.BytesIO()
    photo.save(out, "JPEG", quality=90, optimize=True, progressive=True)
    return out.getvalue()


# --------------------------------------------------------------------------
# REELS (9:16 dikey video)
# --------------------------------------------------------------------------
def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def make_reel_overlay(title, sub="", bottom=1500):
    """1080x1920 saydam katman: ortak haber düzeni (Reels ve hikâye). Alt ~400 px Instagram düğmelerine bırakılır."""
    from PIL import Image
    ov = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw_layout(ov, title, sub, bottom=bottom)
    out = io.BytesIO()
    ov.save(out, "PNG")
    return out.getvalue()


def _run_ffmpeg(args):
    import subprocess
    r = subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error"] + args, capture_output=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[-400:])


def _probe(path):
    import subprocess
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, timeout=60)
    info = r.stderr.decode(errors="replace")
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", info)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (1920, 1080)
    rot = re.search(r"rotate\s*:\s*(-?\d+)|rotation of (-?\d+)", info)
    if rot and abs(int(rot.group(1) or rot.group(2))) in (90, 270):
        w, h = h, w
    return w, h, ("Audio:" in info)


def make_reel(title, source, photo_bytes=None, video_bytes=None, sub=""):
    """Reels: haber videosu olduğu gibi (dikeyse tam ekran, yataysa ortada + bulanık arka plan), sağ üstte marka. MP4 H.264+AAC."""
    import tempfile
    if not video_bytes:
        raise ValueError("Reels yalnızca gerçek haber videosuyla üretilir")
    with tempfile.TemporaryDirectory() as tmp:
        src, ovp, outp = os.path.join(tmp, "src.mp4"), os.path.join(tmp, "ov.png"), os.path.join(tmp, "out.mp4")
        with open(src, "wb") as f:
            f.write(video_bytes)
        w, h, has_audio = _probe(src)
        horizontal = w / float(h) > 0.75
        with open(ovp, "wb") as f:
            f.write(make_reel_overlay(title, sub))
        if horizontal:
            # Yatay video: 4:5'lik orta bölüm büyük gösterilir, üst/alt bulanık doldurulur
            fc = ("[0:v]split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=28:6,eq=brightness=-0.15[bg];"
                  "[b]scale=-2:1350,crop=1080:1350[fg];[bg][fg]overlay=0:200[m];[m][1:v]overlay=0:0,scale=out_range=tv,format=yuv420p,setsar=1[v]")
        else:
            fc = ("[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920[m];"
                  "[m][1:v]overlay=0:0,scale=out_range=tv,format=yuv420p,setsar=1[v]")
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-r", "30", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
               "-movflags", "+faststart", "-t", "90", outp]
        if has_audio:
            _run_ffmpeg(["-i", src, "-i", ovp, "-filter_complex", fc, "-map", "[v]", "-map", "0:a:0"] + enc)
        else:
            _run_ffmpeg(["-i", src, "-i", ovp, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-filter_complex", fc,
                         "-map", "[v]", "-map", "2:a", "-shortest"] + enc)
        with open(outp, "rb") as f:
            return f.read()


def make_story(photo_bytes, title, source, sub=""):
    """Hikâye görseli 1080x1920: haber fotoğrafı tam ekran + ortak haber düzeni."""
    from PIL import Image, ImageOps
    W, H = 1080, 1920
    try:
        photo = ImageOps.fit(Image.open(io.BytesIO(photo_bytes)).convert("RGB"), (W, H), method=Image.LANCZOS, centering=(0.5, 0.35))
    except Exception:
        photo = Image.new("RGB", (W, H), (40, 0, 6))
    img = photo.convert("RGBA")
    draw_layout(img, title, sub, bottom=1620)
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()


def make_caption(title, body, source):
    """bpthaber tarzı sade açıklama: başlık + metin, en altta kaynak. Hashtag, bağlantı, 'takip et' yok."""
    parts = [title.strip()]
    if body:
        parts += ["", body.strip()]
    parts += ["", "Kaynak: %s" % source]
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


def can_queue(now, q, kind="image"):
    """Türe göre (fotoğraf / reels) günlük sınır, iki paylaşım arası süre ve gece saati kontrolü."""
    local = now.astimezone(TR)
    if local.hour < 8:
        return False
    max_day, gap = {"reel": (REELS_MAX_PER_DAY, REELS_MIN_GAP_MIN), "story": (STORY_MAX_PER_DAY, STORY_MIN_GAP_MIN)}.get(kind, (IG_MAX_PER_DAY, IG_MIN_GAP_MIN))
    if kind == "story" and not (9 <= local.hour < 23):
        return False
    today = local.strftime("%Y-%m-%d")
    stamps = [p["at"] for p in q["posted"] if p.get("kind", "image") == kind] + [i["created"] for i in q["items"] if i.get("kind", "image") == kind]
    if sum(1 for s in stamps if datetime.fromisoformat(s).astimezone(TR).strftime("%Y-%m-%d") == today) >= max_day:
        return False
    last = max(stamps) if stamps else None
    return not last or (now - datetime.fromisoformat(last)).total_seconds() / 60 >= gap


def enqueue(item_id, photo_bytes, title, body, source, now=None, kind="image", video_bytes=None):
    now = now or datetime.now(timezone.utc)
    q = load_queue()
    key = "%s:%s" % (kind, item_id)
    if any(i["id"] == key for i in q["items"]) or any(p["id"] == key for p in q["posted"]):
        return False
    if not can_queue(now, q, kind):
        return False
    os.makedirs(CARD_DIR, exist_ok=True)
    stem = "%s-%s" % (now.astimezone(TR).strftime("%Y%m%d%H%M"), re.sub(r"[^a-zA-Z0-9]", "", item_id)[:12])
    sub = body if len(body) <= 220 else first_sentence(body, 200)
    if kind == "reel":
        fname = stem + ".mp4"
        data = make_reel(title, source, photo_bytes=photo_bytes, video_bytes=video_bytes, sub=sub)
    elif kind == "story":
        fname = stem + "-hikaye.jpg"
        data = make_story(photo_bytes, title, source, sub)
    else:
        fname = stem + ".jpg"
        data = make_card(photo_bytes, title, source, sub)
        with open(os.path.join(CARD_DIR, stem + "-2.jpg"), "wb") as f:
            f.write(make_clean_slide(photo_bytes))
    with open(os.path.join(CARD_DIR, fname), "wb") as f:
        f.write(data)
    entry = {"id": key, "kind": kind, "file": fname, "caption": make_caption(title, body, source), "created": now.isoformat()}
    if kind == "image":
        entry["files"] = [fname, stem + "-2.jpg"]
    q["items"].append(entry)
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


def upload_reel(token, cid, path):
    """Reels videosunu Instagram'a doğrudan yükler (depoya/herkese açık adrese koymadan)."""
    data = open(path, "rb").read()
    req = urllib.request.Request(
        "https://rupload.facebook.com/ig-api-upload/v24.0/%s" % cid, data=data, method="POST",
        headers={"Authorization": "OAuth " + token, "offset": "0", "file_size": str(len(data)), "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode(errors="replace")[:300]}


def publish_carousel(token, ig_user, urls, caption):
    children = []
    for u in urls:
        c = api("POST", "%s/media" % ig_user, {"image_url": u, "is_carousel_item": "true", "access_token": token})
        if not c.get("id"):
            return False, c
        children.append(c["id"])
    c = api("POST", "%s/media" % ig_user, {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption, "access_token": token})
    cid = c.get("id")
    if not cid:
        return False, c
    for _ in range(20):
        if api("GET", cid, {"fields": "status_code", "access_token": token}).get("status_code") == "FINISHED":
            break
        time.sleep(3)
    p = api("POST", "%s/media_publish" % ig_user, {"creation_id": cid, "access_token": token})
    return ("id" in p), p


def publish_one(token, ig_user, media_url, caption, kind="image", local_path=None):
    if kind == "reel":
        params = {"media_type": "REELS", "upload_type": "resumable", "caption": caption, "share_to_feed": "true", "access_token": token}
    elif kind == "story":
        params = {"media_type": "STORIES", "image_url": media_url, "access_token": token}
    else:
        params = {"image_url": media_url, "caption": caption, "access_token": token}
    c = api("POST", "%s/media" % ig_user, params)
    cid = c.get("id")
    if not cid:
        return False, c
    if kind == "reel":
        if not local_path or not os.path.exists(local_path):
            return False, {"error": "video dosyası yok"}
        up = upload_reel(token, cid, local_path)
        if not up.get("success"):
            return False, up
    for _ in range(60 if kind == "reel" else 20):
        st = api("GET", cid, {"fields": "status_code", "access_token": token}).get("status_code")
        if st == "FINISHED":
            break
        if st == "ERROR":
            return False, {"error": "konteyner hatası"}
        time.sleep(3)
    p = api("POST", "%s/media_publish" % ig_user, {"creation_id": cid, "access_token": token})
    return ("id" in p), p


def cleanup_cards(q, keep=30):
    files = sorted(f for f in os.listdir(CARD_DIR) if f.endswith((".jpg", ".mp4"))) if os.path.isdir(CARD_DIR) else []
    pending = {f for i in q["items"] for f in (i.get("files") or [i["file"]])}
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
        if it.get("files") and len(it["files"]) > 1:
            urls = ["https://raw.githubusercontent.com/%s/main/ig/cards/%s" % (REPO, f) for f in it["files"]]
            ok, resp = publish_carousel(token, ig_user, urls, it["caption"])
        else:
            ok, resp = publish_one(token, ig_user, url, it["caption"], it.get("kind", "image"), os.path.join(CARD_DIR, it["file"]))
        if ok:
            print("  ✓ Instagram'da paylaşıldı (%s): %s" % (it.get("kind", "image"), it["file"]))
            q["posted"].append({"id": it["id"], "kind": it.get("kind", "image"), "media": resp.get("id"), "at": datetime.now(timezone.utc).isoformat()})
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
