#!/usr/bin/env python3
"""Свіжі кліпи каналу -> тека сайту (vid.json, state.json, vid/<id>.mp4|.jpg).
Коди виходу: 0 є нова версія в --out; 10 нічого не змінилось; 20 менше 3 придатних; 30 помилка.
При 10/20/30 теку --out не створено, опублікована версія лишається."""
import argparse, json, re, shutil, subprocess, sys, tempfile, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHANNEL = "thetremba"
DUR_MIN, DUR_MAX, CUT = 8, 60, 20
MIN_VIEWS = 100
N_MAX, N_MIN = 18, 3  # по 6 на монітор
CLIP_BYTES, TOTAL_BYTES = 2_400_000, 46_000_000
SLOTS = (1, 2, 4)
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")
URL_RE = re.compile(r"https://(www\.twitch\.tv/%s/clip|clips\.twitch\.tv)/[A-Za-z0-9_-]+" % CHANNEL)
OK, SAME, FEW, ERR = 0, 10, 20, 30


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def run(cmd, timeout=300):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout).stdout


def lines(name, root):
    p = root / name
    if not p.exists():
        return []
    return [s.strip() for s in p.read_text(encoding="utf-8").splitlines() if s.strip() and not s.lstrip().startswith("#")]


def list_clips(days, fixtures):
    if fixtures:
        text = (Path(fixtures) / f"{days}d.jsonl").read_text(encoding="utf-8")
    else:
        text = run(["yt-dlp", "--ignore-config", "--flat-playlist", "--dump-json", "--playlist-end", "100",
                    f"https://www.twitch.tv/{CHANNEL}/clips?filter=clips&range={days}d"], 180)
    out = [json.loads(s) for s in text.splitlines() if s.strip()]
    if not out and days == 30:
        raise RuntimeError("порожній список за 30 днів: yt-dlp чи Twitch зламались")
    return out


def blocked(cid, url, blok):
    """blok.txt приймає і числовий id, і slug з кінця URL."""
    return cid in blok or url.rstrip("/").rsplit("/", 1)[-1] in blok


def shouting(title):
    """Капслок-заклик: два й більше слів, усі великими. Одне слово (АЛЬО) проходить."""
    words = re.findall(r"[^\W\d_]{2,}", title)
    return len(words) >= 2 and all(w.isupper() for w in words)


def reason(c, stop, blok):
    """Чому кліп не годиться; None = годиться."""
    cid, title = str(c.get("id", "")), str(c.get("title") or "")
    if not ID_RE.fullmatch(cid) or not URL_RE.fullmatch(str(c.get("url", ""))):
        return "кривий id/url"
    if blocked(cid, str(c.get("url", "")), blok):
        return "blok.txt"
    if not DUR_MIN <= (c.get("duration") or 0) <= DUR_MAX:
        return "тривалість"
    if (c.get("view_count") or 0) < MIN_VIEWS:
        return "мало переглядів"
    if sum(ch.isalpha() for ch in title) < 2:
        return "назва без слів"
    if shouting(title):
        return "капслок"
    low = title.lower()
    if any(rx.search(low) for rx in stop):
        return "стоп-слово"
    return None


def select(c7, c30, stop, blok, pins):
    """Кандидати за спаданням переглядів (без обрізання до N_MAX: запас на невдалі завантаження)."""
    def ok(lst):
        seen, out = set(), []
        for c in sorted(lst, key=lambda c: -(c.get("view_count") or 0)):
            if reason(c, stop, blok) is None and str(c["id"]) not in seen:
                seen.add(str(c["id"]))
                out.append(c)
        return out
    good = ok(c7)
    long_list = None
    if len(good) < N_MIN:
        long_list = c30()
        good = ok(c7 + long_list)
    pinned = []
    for line in pins:
        cid, _, url = line.partition(" ")
        if not ID_RE.fullmatch(cid):
            continue
        url = url.strip()
        if not url:
            if long_list is None:
                long_list = c30()
            url = next((c.get("url", "") for c in c7 + long_list if str(c.get("id")) == cid), "")
        if blocked(cid, url, blok):
            continue
        if URL_RE.fullmatch(url) and cid not in [p["id"] for p in pinned]:
            pinned.append({"id": cid, "url": url})
        else:
            log("pin пропущено (нема в списку, допиши URL):", cid)
    # закріплені лише добирають місця після придатних нових
    ids = {str(c["id"]) for c in good}
    return good + [p for p in pinned if p["id"] not in ids]


def fetch(base, rel, limit=5_000_000):
    """Файл опублікованої версії; None, якщо його нема (404). Інші збої кидають помилку."""
    if not base:
        return None
    if not base.startswith("https://"):
        p = Path(base) / rel
        return p.read_bytes() if p.is_file() else None
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/" + rel, timeout=60) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if len(data) > limit:
        raise RuntimeError("завеликий файл: " + rel)
    return data


def download(clip, dst):
    # >=720p, найменший з таких; вертикальні portrait-варіанти не беремо
    run(["yt-dlp", "--ignore-config", "--no-playlist", "--max-filesize", "300M",
         "-f", "b[height>=720][format_id!^=portrait]", "-S", "+res", "-o", str(dst), "--", clip["url"]], 600)
    if not dst.is_file():
        raise RuntimeError("yt-dlp нічого не зберіг")


def encode(src, mp4, jpg):
    vf = ("scale=960:540:force_original_aspect_ratio=decrease,pad=960:540:(ow-iw)/2:(oh-ih)/2,"
          "fps=30,format=yuv420p")
    probe = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0"]
    start = max(0.0, float(run(probe + [str(src)])) - CUT)  # момент зазвичай у кінці кліпу
    for crf in (26, 29, 32, 35, 38):
        run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-ss", f"{start:.3f}", "-i", str(src), "-t", str(CUT), "-map", "0:v:0",
             "-map", "0:a:0?", "-sn", "-dn", "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
             # N703: кліпи зі звуком, гучність вирівняна (у кімнаті мовчать, доки не ввімкнуть «Звук монітора»)
             "-af", "loudnorm=I=-18:TP=-2:LRA=11", "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-ar", "48000",
             "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", str(mp4)], 600)
        if mp4.stat().st_size <= CLIP_BYTES:
            break
    else:
        raise RuntimeError("не влазить у ліміт розміру")
    dur = float(run(probe + [str(mp4)]))
    run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-ss", f"{dur / 2:.2f}", "-i", str(mp4), "-frames:v", "1",
         "-q:v", "4", "-map_metadata", "-1", str(jpg)], 120)


def manifest(ids):
    out = []
    for k, slot in enumerate(SLOTS):
        files = ids[k::len(SLOTS)]
        if files:
            out.append({"slot": slot, "files": files})
    return out


def build(a):
    root = Path(a.config)
    stop = [re.compile(s) for s in lines("stop.txt", root)]
    if not stop:
        raise RuntimeError("stop.txt порожній або відсутній")
    blok = {s.split()[0] for s in lines("blok.txt", root)}
    c7 = list_clips(7, a.lists)
    cands = select(c7, lambda: list_clips(30, a.lists), stop, blok, lines("pin.txt", root))
    log(f"кандидатів: {len(cands)}")
    raw = fetch(a.base, "state.json")
    state = json.loads(raw) if raw else {}
    cur = [i for i in state.get("cur", []) if isinstance(i, str) and ID_RE.fullmatch(i)]
    old = [i for i in state.get("prev", []) if isinstance(i, str) and ID_RE.fullmatch(i)]
    slugs = dict(state.get("slug", {}))
    banned = {i for i in cur + old if i in blok or slugs.get(i) in blok}
    snd = 1 if state.get("snd") == 1 else 0
    if cur and not snd:  # опубліковані ще без звуку: перекодувати всі один раз
        a.force = True
    if not banned and len(cands) < N_MIN:
        return FEW
    if not banned and not a.force and cur and {str(c["id"]) for c in cands[:N_MAX]} == set(cur):
        return SAME

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        site = tmp / "site"
        (site / "vid").mkdir(parents=True)

        def reuse(cid):
            got = {}
            for ext in ("mp4", "jpg"):
                data = fetch(a.base, f"vid/{cid}.{ext}")
                if not data:
                    return False
                got[ext] = data
            for ext, data in got.items():
                (site / "vid" / f"{cid}.{ext}").write_bytes(data)
            return True

        ids, total = [], 0
        for c in cands if len(cands) >= N_MIN else []:
            if len(ids) == N_MAX:
                break
            cid = str(c["id"])
            mp4, jpg = site / "vid" / f"{cid}.mp4", site / "vid" / f"{cid}.jpg"
            try:
                if not (cid in cur and not a.force and reuse(cid)):
                    src = tmp / f"{cid}.src.mp4"
                    download(c, src)
                    encode(src, mp4, jpg)
                    src.unlink()
                size = mp4.stat().st_size + jpg.stat().st_size
                if mp4.stat().st_size > CLIP_BYTES or total + size > TOTAL_BYTES:
                    raise RuntimeError("перевищено ліміт обсягу")
            except Exception as e:  # один поганий кліп не валить решту
                log("пропущено", cid, type(e).__name__, str(getattr(e, "stderr", "") or e)[-300:])
                mp4.unlink(missing_ok=True)
                jpg.unlink(missing_ok=True)
                continue
            ids.append(cid)
            slugs[cid] = c["url"].rstrip("/").rsplit("/", 1)[-1]
            total += size
            log("взято", cid, c.get("view_count"), c.get("duration"), size)
        if len(ids) < N_MIN:
            if not banned:
                return FEW
            # лише прибираємо заблоковане: лишається те з опублікованого, що дозволене (хоч і порожньо)
            ids = [i for i in cur if i not in banned and reuse(i)]
        elif not banned and not a.force and set(ids) == set(cur):
            return SAME
        else:
            snd = 1
        # попереднє покоління лишаємо на сайті: у відкритих вкладках ще старий список
        prev = [i for i in cur if i not in ids and i not in banned and i not in blok and slugs.get(i) not in blok and reuse(i)]
        for f in (site / "vid").iterdir():  # тимчасова тека: зайве не публікуємо
            if f.stem not in ids + prev:
                f.unlink()
        (site / "vid.json").write_text(json.dumps(manifest(ids), separators=(",", ":")), encoding="utf-8")
        (site / "state.json").write_text(json.dumps({"cur": ids, "prev": prev, "snd": snd, "slug": {i: slugs[i] for i in ids + prev if i in slugs}}), encoding="utf-8")
        log(f"нова версія: {len(ids)} кліпів, {total / 1e6:.2f} МБ (+{len(prev)} старих)")
        shutil.copytree(site, a.out)
    return OK


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True, help="куди покласти нову версію сайту (теки ще не має бути)")
    p.add_argument("--base", default="", help="URL або тека опублікованої версії")
    p.add_argument("--config", default=str(HERE), help="тека зі stop.txt, blok.txt, pin.txt")
    p.add_argument("--lists", default="", help="для тестів: тека з 7d.jsonl і 30d.jsonl замість мережі")
    p.add_argument("--force", action="store_true", help="перезібрати все, навіть без змін")
    a = p.parse_args(argv)
    try:
        if Path(a.out).exists():
            raise RuntimeError("--out уже існує: " + a.out)
        rc = build(a)
    except Exception as e:
        log("ПОМИЛКА:", type(e).__name__, str(getattr(e, "stderr", "") or e)[-500:])
        rc = ERR
    log({OK: "OK: є нова версія", SAME: "без змін", FEW: "менше 3 придатних", ERR: "помилка"}[rc])
    return rc


if __name__ == "__main__":
    sys.exit(main())
