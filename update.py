"""Synchronize the football playlist and report Okko availability."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from urllib.parse import urlsplit
from health import ERRORS, OK, check_stream, download, media_list, no_signal

FILE = Path(__file__).with_name("Okko-Match.m3u")
SOURCES = [
    "https://raw.githubusercontent.com/itspec85/New/main/TV.m3u",
    "https://raw.githubusercontent.com/RozanovPhotography/rozanovphotography.github.io/master/Files/playlist.m3u",
    "https://raw.githubusercontent.com/tsynik/tsynik.github.io/master/tv.m3u",
]
# Only these origins may supply replacements. Upstream metadata is never copied.
CDN = "https://cdn.rostelekom-cdn.sbs"
SPORT = "http://217.113.25.19:6333"
ALT = "http://stream.mcquack.net"
MIRROR = "https://fr-01.smotret-televizor.sbs"
OKKO = {"okko-football": "491", "okko-sport": "492", "okko-sport-2": "493"}
STATUS = FILE.with_name("STATUS.md")
ORIGINS = {
    "okko-football": [CDN, ALT],
    "okko-sport": [CDN, ALT],
    "okko-sport-2": [CDN, MIRROR, ALT],
    "match-tv": ["https://bl.rutube.ru", CDN],
    "match-premier": ["https://flussonic.mkpnet.ru", CDN],
    "match-football1": [SPORT],
    "match-football2": [SPORT],
    "match-football3": ["http://176.100.46.245:90", SPORT],
    "match-planeta": [CDN],
}


def permitted(key, url):
    if not re.fullmatch(r"[a-zA-Z0-9:/?%&_=.+~-]{8,1024}", url):
        return False
    parsed = urlsplit(url)
    if key in OKKO:
        host = parsed.scheme + "://" + parsed.netloc
        if host not in ORIGINS[key] or parsed.query:
            return False
        if host == ALT:
            return parsed.path == f"/{OKKO[key]}/index.m3u8"
        return bool(re.fullmatch(r"/live/[a-zA-Z0-9_-]{8,64}\.m3u8", parsed.path))
    return (parsed.scheme + "://" + parsed.netloc in ORIGINS[key]
            and parsed.path.endswith(".m3u8") and ".." not in parsed.path
            and (not parsed.query or parsed.netloc == "bl.rutube.ru"
                 and re.fullmatch(r"(?:s|e|scheme)=[\w.%-]+(?:&(?:s|e|scheme)=[\w.%-]+)*", parsed.query)))


def normalized(title):
    title = re.sub(r"^\d+[_.]", "", title.strip().casefold())
    title = re.sub(r"(?:\s*hd)?(?:-\d+)?$", "", title)
    return re.sub(r"[! .]", "", title)


def parse(text, aliases):
    aliases = {**aliases, "оккоспорт2": "okko-sport-2"}
    key = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            tag = re.search(r'\btvg-id="([^"]+)"', line)
            key = tag[1] if tag else aliases.get(normalized(line.rsplit(",", 1)[-1]))
        elif line and not line.startswith("#"):
            if key in ORIGINS and permitted(key, line):
                yield key, line
            key = None


def pick_okko(key, old, links, check):
    # Check the existing URL too. A working address may temporarily point
    # to an animated "No signal" video without changing the address.
    tested = []
    for link in dict.fromkeys([old, *links[:5]]):
        if not permitted(key, link):
            continue
        result = check(link)
        tested.append(result)
        print(f"{key} / {urlsplit(link).netloc}: {result}")
        if result == OK:
            return link, OK
    # Never destroy the user's channel during an outage on the runner.
    return old, (tested[0] if tested else "Нет подходящего источника")


def report(states):
    rows = ["# Проверка Okko", "", "| Канал | Результат |", "| --- | --- |"]
    for title, status in states:
        rows.append(f"| {title} | {status} |")
    rows += [
        "",
        "Таблица обновляется при изменении результата. "
        "[Время и подробности последней проверки](https://github.com/Artoriac/iptv/actions/workflows/iptv.yml).",
        "",
        "«Нет сигнала» означает, что источник отдаёт заставку. "
        "Проверка выполняется на GitHub. Доступность с телефона может отличаться.",
    ]
    return "\n".join(rows) + "\n"


def refresh(original, sources, check=check_stream):
    rows = original.splitlines()
    if not rows[0].startswith("#EXTM3U") or len(rows) != 1 + 2 * len(ORIGINS):
        raise ValueError("Unexpected local playlist format")
    aliases, indices = {}, {}
    for i in range(1, len(rows), 2):
        key = re.search(r'tvg-id="([^"]+)"', rows[i])[1]
        aliases[normalized(rows[i].rsplit(",", 1)[1])] = key
        indices[key] = i + 1
    if set(indices) != set(ORIGINS):
        raise ValueError("Unexpected channel IDs")
    candidates = {key: [] for key in indices}
    for data in sources:
        for key, url in parse(data, aliases):
            if url not in candidates[key]:
                candidates[key].append(url)

    def pick(key):
        old = rows[indices[key]]
        links = candidates[key]
        if key in OKKO:
            return pick_okko(key, old, links, check)
        # Match channels keep their current URLs while listed. When a URL
        # disappears, try candidates on the same origin first.
        if old not in links:
            for link in sorted(links, key=lambda u: urlsplit(u).netloc != urlsplit(old).netloc)[:4]:
                try:
                    if not no_signal(media_list(link)[1]):
                        return link, None
                except ERRORS:
                    continue
        return old, None

    states = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for key, (url, status) in zip(indices, pool.map(pick, indices)):
            if key in OKKO:
                states.append((rows[indices[key]-1].rsplit(",", 1)[1], status))
                if status != OK:
                    print(f"::warning::{key} — {status}. Сохранён прежний адрес.")
            if url != rows[indices[key]]:
                print(key, "updated")
                rows[indices[key]] = url
    if len(set(rows[2::2])) != len(indices):
        raise ValueError("Duplicate stream. Keeping the last published file.")
    return "\n".join(rows) + "\n", report(states)


def main():
    sources = []
    for i, url in enumerate(SOURCES, 1):
        try:
            data = download(url)
            if i == 3:
                # The additional source is limited to the three fixed backups.
                data = "\n".join(f'#EXTINF:-1 tvg-id="{k}",{k}\n{v}'
                                 for k, v in parse(data, {}) if k in OKKO and v.startswith(ALT + "/"))
            sources.append(data)
        except ERRORS:
            print(f"Source {i} unavailable")
    original = FILE.read_text(encoding="utf-8")
    result, status = refresh(original, sources)
    STATUS.write_text(status, encoding="utf-8")
    if result != original:
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(result, encoding="utf-8")
        tmp.replace(FILE)
    else:
        print("Playlist unchanged")


if __name__ == "__main__":
    main()
