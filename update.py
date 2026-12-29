"""Synchronize nine channels from two public playlists. Python 3.10+."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

FILE = Path(__file__).with_name("Okko-Match.m3u")
SOURCES = [
    "https://raw.githubusercontent.com/itspec85/New/main/TV.m3u",
    "https://raw.githubusercontent.com/RozanovPhotography/rozanovphotography.github.io/master/Files/playlist.m3u",
]
# Only these origins may supply replacements. Upstream metadata is never copied.
CDN = "https://cdn.rostelekom-cdn.sbs"
SPORT = "http://217.113.25.19:6333"
ORIGINS = {
    "okko-football": [CDN],
    "okko-sport": [CDN],
    "okko-sport-2": [CDN],
    "match-tv": ["https://bl.rutube.ru", CDN],
    "match-premier": ["https://flussonic.mkpnet.ru", CDN],
    "match-football1": [SPORT],
    "match-football2": [SPORT],
    "match-football3": ["http://176.100.46.245:90", SPORT],
    "match-planeta": [CDN],
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url):
    request = Request(url, headers={"User-Agent": "M3U-sync/1.0"})
    with build_opener(NoRedirect).open(request, timeout=10) as response:
        data = response.read(4_000_001)
        if response.status != 200 or len(data) > 4_000_000:
            raise ValueError("Unexpected response")
    return data.decode("utf-8-sig").strip()


def permitted(key, url):
    if not re.fullmatch(r"[a-zA-Z0-9:/?%&_=.+~-]{8,1024}", url):
        return False
    parsed = urlsplit(url)
    return (parsed.scheme + "://" + parsed.netloc in ORIGINS[key]
            and parsed.path.endswith(".m3u8") and ".." not in parsed.path
            and (not parsed.query or parsed.netloc == "bl.rutube.ru"
                 and re.fullmatch(r"(?:s|e|scheme)=[\w.%-]+(?:&(?:s|e|scheme)=[\w.%-]+)*", parsed.query)))


def normalized(title):
    title = re.sub(r"^\d+[_.]", "", title.strip().casefold())
    title = re.sub(r"(?:\s*hd)?(?:-\d+)?$", "", title)
    return re.sub(r"[! .]", "", title)


def parse(text, aliases):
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


def playable(key, url):
    # Only small HLS manifests are fetched, never the media files.
    try:
        for _ in range(2):
            if not permitted(key, url):
                return False
            content = download(url)
            if not content.startswith("#EXTM3U"):
                return False
            lines = [line.strip() for line in content.splitlines() if line.strip()]
            parts = [line for line in lines if not line.startswith("#")]
            if not parts:
                return False
            if any(line.startswith("#EXTINF:") for line in lines):
                return True
            if not any(line.startswith("#EXT-X-STREAM-INF:") for line in lines):
                return False
            url = urljoin(url, parts[-1])
    except (OSError, ValueError):
        pass
    return False


def refresh(original, sources, check=playable):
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
    if not any(candidates.values()):
        raise ValueError("No matching channels. Keeping the last published file.")

    def pick(key):
        old = rows[indices[key]]
        links = candidates[key]
        if not links:
            print(key, "missing from sources, keeping previous URL")
            return old
        # Prefer the same origin. Do not replace a channel just because a
        # remote runner cannot play it from another country.
        origin = urlsplit(old).netloc
        same = [link for link in links if urlsplit(link).netloc == origin]
        for link in (same or links)[:4]:
            if link == old or check(key, link):
                return link
        print(key, "no verified replacement, keeping previous URL")
        return old

    with ThreadPoolExecutor(max_workers=4) as pool:
        for key, url in zip(indices, pool.map(pick, indices)):
            if url != rows[indices[key]]:
                print(key, "updated")
                rows[indices[key]] = url
    if len(set(rows[2::2])) != len(indices):
        raise ValueError("Duplicate stream. Keeping the last published file.")
    return "\n".join(rows) + "\n"


def main():
    sources = []
    for i, url in enumerate(SOURCES, 1):
        try:
            sources.append(download(url))
        except (ValueError, OSError):
            print(f"Source {i} unavailable")
    original = FILE.read_text(encoding="utf-8")
    result = refresh(original, sources)
    if result != original:
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(result, encoding="utf-8")
        tmp.replace(FILE)
    else:
        print("Playlist unchanged")


if __name__ == "__main__":
    main()
