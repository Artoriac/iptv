"""Small, anonymous checks of candidate live HLS feeds. No media is saved."""
from http.client import HTTPException
import re
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

ERRORS = (OSError, ValueError, HTTPException)
OK = "Поступают фрагменты видео"
SLATE = "Нет сигнала"
UNKNOWN = "Проверка не удалась"
TIMEOUT = "Сервер не ответил вовремя"
NETWORK = "Ошибка соединения"
FORMAT = "Не получен список HLS"
FROZEN = "Список фрагментов не обновляется"
BAD_DATA = "Нет доступных видеофрагментов"
NO_SIGNAL = re.compile(r"(?:^|/)(?:slate|no[-_]?signal|offline|placeholder)(?:[./_-]|$)", re.I)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url):
    request = Request(url, headers={"User-Agent": "M3U-sync/2.0"})
    # A regional node may take longer to start a channel from idle.
    timeout = 20 if urlsplit(url).netloc.endswith((".smotret-televizor.sbs", ".rostelekom-cdn.sbs")) else 8
    with build_opener(NoRedirect).open(request, timeout=timeout) as response:
        data = response.read(4_000_001)
        if response.status != 200 or len(data) > 4_000_000:
            raise ValueError("Unexpected response")
    return data.decode("utf-8-sig").strip()


def origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


def resolve(url):
    """Allow one CDN redirect to a regional node, preserving the channel path."""
    try:
        return url, download(url)
    except HTTPError as exc:
        if exc.code not in (301, 302, 307, 308) or origin(url) != ("https", "cdn.rostelekom-cdn.sbs"):
            raise
        target = urlsplit(exc.headers.get("Location", ""))
        if (target.scheme != "https"
                or not re.fullmatch(r"[a-z]{2}-[0-9]{2}\.smotret-televizor\.sbs", target.netloc)
                or target.path != urlsplit(url).path or target.query or target.fragment):
            raise
        exc.close()
        node = target.geturl()
        return node, download(node)


def media_list(url):
    """The caller checks the initial URL. Never follow a variant to another origin."""
    for _ in range(2):
        url, text = resolve(url)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines or lines[0] != "#EXTM3U" or "#EXT-X-ENDLIST" in lines:
            raise ValueError("Expected a live playlist")
        entries, variants = [], []
        kind = None
        for line in lines[1:]:
            if line.startswith("#EXTINF:"):
                kind = entries
            elif line.startswith("#EXT-X-STREAM-INF:"):
                kind = variants
            elif not line.startswith("#") and kind is not None:
                kind.append(urljoin(url, line))
                kind = None
        if entries:
            return url, entries
        if not variants or origin(variants[-1]) != origin(url):
            break
        url = variants[-1]
    raise ValueError("No media playlist")


def no_signal(segments):
    # The last few fragments may be valid even when starting up on a slate.
    return any(NO_SIGNAL.search(unquote(urlsplit(u).path)) for u in segments[-2:])


def video_sample(url):
    # HLS sources in this list use MPEG-TS. Read at most 64 KiB, even if Range
    # is ignored. Require aligned TS packets and a video PES start, not HTML.
    req = Request(url, headers={"Range": "bytes=0-65535", "User-Agent": "M3U-sync/2.0"})
    with build_opener(NoRedirect).open(req, timeout=8) as response:
        if response.status not in (200, 206):
            return False
        return has_video(response.read(65536))


def has_video(data):
    if len(data) < 188 * 3 or data[:188 * 3:188] != b"GGG":
        return False
    for pos in range(0, len(data) - 187, 188):
        packet = data[pos:pos + 188]
        if packet[0] != 0x47:
            return False
        if not packet[1] & 0x40 or not packet[3] & 0x10:
            continue
        start = 5 + packet[4] if packet[3] & 0x20 else 4
        if start < 185 and packet[start:start+3] == b"\x00\x00\x01" and 0xE0 <= packet[start+3] <= 0xEF:
            return True
    return False


def check_stream(url):
    try:
        try:
            node, first = media_list(url)
        except (URLError, TimeoutError) as exc:
            if isinstance(exc, HTTPError):
                raise
            node, first = media_list(url)
        sleep(8)
        # Reuse the same regional node instead of comparing different feeds.
        try:
            node, second = media_list(node)
        except ERRORS:
            if no_signal(first):
                return SLATE
            raise
        if no_signal(second):
            return SLATE
        if len(second) < 2:
            return BAD_DATA
        # Ignore rotating query parameters when checking for a frozen stream.
        if urlsplit(first[-1]).path == urlsplit(second[-1]).path:
            return FROZEN
        # Do not request untrusted cross-domain segment URLs or follow redirects.
        for segment in second[-2:]:
            if origin(segment) != origin(node):
                return UNKNOWN
            if not video_sample(segment):
                return BAD_DATA
        return OK
    except HTTPError as exc:
        return f"HTTP {exc.code}"
    except URLError as exc:
        return TIMEOUT if isinstance(exc.reason, TimeoutError) else NETWORK
    except TimeoutError:
        return TIMEOUT
    except ValueError:
        return FORMAT
    except (OSError, HTTPException):
        return NETWORK
