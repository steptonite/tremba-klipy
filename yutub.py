#!/usr/bin/env python3
"""Добовий знімок сторінки відео каналу і складання артефакту Pages (кліпи + ютуб).
  yutub.py zniaty  --out DIR --base URL       yt-<хеш>.jpg + yt.json у DIR
  yutub.py zibraty --base URL --klipy DIR --yt DIR --out DIR
Коди: 0 є нове в --out; 10 не час / нічого не змінилось; 20 ютуб не віддав сторінку (стара версія лишається); 30 помилка.
Капчу, вхід і перевірку на бота НЕ обходимо. Сторінка ютуба - недовірені дані."""
import argparse, datetime as dt, hashlib, json, re, shutil, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python3 -I не додає теку скрипта
import onovyty

URL = "https://www.youtube.com/@thetremba/videos?hl=uk&gl=UA"
HANDLE = "@thetremba"
EVERY_H = 20
JPG_MAX, JPG_MIN, TILES_MIN = 250_000, 30_000, 4
YT_RE = re.compile(r"yt-[0-9a-f]{12}\.jpg")
BOT_RE = re.compile(r"не бот|not a bot|unusual traffic|незвичн\w+ трафік|captcha", re.I)
MUTE = ["--mute-audio", "--disable-audio-output", "--disable-audio-input", "--use-fake-device-for-media-stream"]
OK, SAME, SKIP, ERR = 0, 10, 20, 30
log = onovyty.log


def fetch(base, rel):
    """onovyty.fetch з повторами; None лише при 404."""
    for attempt in (1, 2, 3):
        try:
            return onovyty.fetch(base, rel)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 * attempt if base.startswith("https://") else 0)


def meta(raw):
    """Перевірений yt.json або None."""
    try:
        m = json.loads(raw)
        return m if YT_RE.fullmatch(m["file"]) else None
    except Exception:
        return None


def due(base, now):
    try:
        m = meta(fetch(base, "yt.json"))
        if not m:
            return True
        age = now - dt.datetime.fromisoformat(m["at"])
        if not dt.timedelta(hours=-1) <= age < dt.timedelta(hours=EVERY_H):
            return True
        return fetch(base, m["file"]) is None
    except Exception as e:
        log("жива версія ютуба недоступна:", type(e).__name__)
        return True


def check(shot):
    """Чому знімок не годиться; None = годиться."""
    url, text = shot.get("url", ""), shot.get("text", "")
    if not url.startswith("https://www.youtube.com/") or BOT_RE.search(text):
        return "вхід, згода чи перевірка на бота: " + url[:80]
    if not re.search(re.escape(HANDLE) + r"(?![\w.-])", shot.get("header", ""), re.I):
        return "на сторінці нема " + HANDLE
    if shot.get("videos", 0) < TILES_MIN:
        return f"мало відео з обкладинками: {shot.get('videos', 0)}"
    jpg = shot.get("jpg") or b""
    if jpg[:2] != b"\xff\xd8" or not JPG_MIN <= len(jpg) <= JPG_MAX:
        return f"порожня чи завелика картинка: {len(jpg)} Б"
    return None


# плитки, видимі в кадрі хоча б на 60% і з намальованою обкладинкою
TILES_JS = """() => [...document.querySelectorAll('ytd-rich-item-renderer')].filter((t) => {
  const b = t.getBoundingClientRect();
  if (b.height < 50 || (Math.min(b.bottom, innerHeight) - b.top) / b.height < 0.6) return false;
  const i = t.querySelector('img'); return !!(i && i.complete && i.naturalWidth > 100); }).length"""
# кадр починається з назви каналу: банер лишається вище
SCROLL_JS = """() => { const h = document.querySelector('yt-page-header-renderer'); if (!h) return;
  const m = document.querySelector('#masthead-container'); window.scrollTo(0, Math.max(0, h.getBoundingClientRect().top + scrollY - (m ? m.offsetHeight : 56))); }"""
HEADER_JS = "() => { const h = document.querySelector('yt-page-header-renderer, #page-header'); return h ? h.innerText : ''; }"


def capture():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=MUTE)
        try:
            # 1920x1080: під шапкою каналу вміщаються два ряди відео; картинка виходить 1600x900
            page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1600 / 1920, locale="uk-UA")
            page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
            reject = page.get_by_role("button", name=re.compile("Відхилити все|Reject all", re.I)).first
            try:
                reject.click(timeout=8_000)
                page.wait_for_load_state("domcontentloaded")
            except Exception:
                pass  # вікна згоди нема
            try:
                page.wait_for_selector("ytd-rich-item-renderer img", timeout=30_000)
                page.evaluate(SCROLL_JS)
                page.wait_for_function(f"({TILES_JS})() >= {TILES_MIN}", timeout=30_000)
                page.wait_for_timeout(3_000)  # решта обкладинок домальовується
            except Exception as e:
                log("сторінка не домалювалась:", type(e).__name__)
            shot = {"url": page.url, "text": page.inner_text("body")[:20_000],
                    "header": page.evaluate(HEADER_JS), "videos": page.evaluate(TILES_JS)}
            for quality in (85, 75, 65, 55, 45):
                shot["jpg"] = page.screenshot(type="jpeg", quality=quality)
                if len(shot["jpg"]) <= JPG_MAX:
                    break
            return shot
        finally:
            browser.close()


def take(base, out, grab=capture, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    if not due(base, now):
        return SAME
    shot = grab()
    why = check(shot)
    if why:
        print("::warning::ютуб не знято, стара версія лишається. " + why.replace("\n", " "))
        if shot.get("jpg"):  # невдалий кадр для огляду, на сайт не йде
            bad = Path(str(out) + "_bad")
            bad.mkdir(parents=True, exist_ok=True)
            (bad / "kadr.jpg").write_bytes(shot["jpg"])
        return SKIP
    name = f"yt-{hashlib.sha256(shot['jpg']).hexdigest()[:12]}.jpg"
    out = Path(out)
    out.mkdir(parents=True)
    (out / name).write_bytes(shot["jpg"])
    (out / "yt.json").write_text(json.dumps({"at": now.isoformat(timespec="seconds"), "file": name, "videos": shot["videos"]}), encoding="utf-8")
    log(f"ютуб знято: {shot['videos']} відео, {len(shot['jpg'])} Б")
    return OK


def live_klipy(base, dst):
    """Переносить опубліковані кліпи. Кидає, якщо їх не можна перенести повністю."""
    state_raw, list_raw = fetch(base, "state.json"), fetch(base, "vid.json")
    if state_raw is None or list_raw is None:
        raise RuntimeError("жива версія без кліпів: викладати не можна, щоб їх не стерти")
    state = json.loads(state_raw)
    need = [f for e in json.loads(list_raw) for f in e["files"]]
    (dst / "vid").mkdir(parents=True)
    (dst / "state.json").write_bytes(state_raw)
    (dst / "vid.json").write_bytes(list_raw)
    for cid in dict.fromkeys(need + state.get("cur", []) + state.get("prev", [])):
        if not onovyty.ID_RE.fullmatch(str(cid)):
            raise RuntimeError("кривий id у живій версії")
        got = {ext: fetch(base, f"vid/{cid}.{ext}") for ext in ("mp4", "jpg")}
        if not all(got.values()):
            if cid in need:
                raise RuntimeError("нема файла живого кліпу " + cid)
            continue  # старе покоління: як onovyty, відсутнє просто не переносимо
        for ext, data in got.items():
            (dst / "vid" / f"{cid}.{ext}").write_bytes(data)


def live_yt(base, dst):
    raw = fetch(base, "yt.json")
    m = meta(raw) if raw else None
    jpg = fetch(base, m["file"]) if m else None
    if jpg:
        (dst / m["file"]).write_bytes(jpg)
        (dst / "yt.json").write_bytes(raw)


def assemble(base, klipy, yt, out):
    """klipy, yt: теки з новим (може не бути). Незмінену половину беремо з живої версії."""
    klipy, yt, out = Path(klipy), Path(yt), Path(out)
    new_k, new_y = (klipy / "vid.json").is_file(), (yt / "yt.json").is_file()
    if not new_k and not new_y:
        return SAME
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp) / "site"
        if new_k:
            shutil.copytree(klipy, site)
        else:
            live_klipy(base, site)
        if new_y:
            for f in yt.iterdir():
                shutil.copy2(f, site / f.name)
        else:
            try:
                live_yt(base, site)
            except Exception as e:  # ютуб не має зупиняти кліпи; завтрашній прохід зніме знову
                (site / "yt.json").unlink(missing_ok=True)
                print("::warning::живий знімок ютуба не перенесено: " + type(e).__name__)
        shutil.copytree(site, out)
    return OK


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("zniaty", "zibraty"))
    p.add_argument("--out", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--klipy", default="")
    p.add_argument("--yt", default="")
    a = p.parse_args(argv)
    try:
        if Path(a.out).exists():
            raise RuntimeError("--out уже існує: " + a.out)
        if a.cmd == "zniaty":
            return take(a.base, a.out)
        if not a.klipy or not a.yt:
            raise RuntimeError("zibraty: потрібні --klipy і --yt")
        return assemble(a.base, a.klipy, a.yt, a.out)
    except Exception as e:
        log("ПОМИЛКА:", type(e).__name__, str(e)[-500:])
        return ERR


if __name__ == "__main__":
    sys.exit(main())
