"""Regression tests. No network access required."""
import contextlib
import io
import unittest
from unittest.mock import patch

import health
import update

KEY = "okko-football"
URL = update.CDN + "/live/ExampleURL.m3u8"
BACKUP = update.ALT + "/491/index.m3u8"


def live(n, prefix="live"):
    return (f"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:{n}\n"
            f"#EXTINF:1,\n/{prefix}/{n}.ts\n#EXTINF:1,\n/{prefix}/{n+1}.ts\n")


def probe(*manifests, good=True):
    with patch.object(health, "sleep"), patch.object(health, "download", side_effect=manifests), \
         patch.object(health, "video_sample", return_value=good) as read:
        result = health.check_stream(URL)
    return result, read.call_count


class SignalTests(unittest.TestCase):
    def test_slate_with_advancing_sequence_is_not_live(self):
        for prefix in ("slate/nosignal", "slate/no-signal", "%73late/offline"):
            self.assertEqual(probe(live(1, prefix), live(2, prefix)), (health.SLATE, 0))

    def test_frozen_and_wrong_type(self):
        self.assertEqual(probe(live(13), live(13)), (health.FROZEN, 0))
        self.assertEqual(probe("<html>error</html>"), (health.FORMAT, 0))
        self.assertEqual(probe(live(13), live(14), good=False), (health.BAD_DATA, 1))

    def test_variants(self):
        variant = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000\nhd.m3u8"
        self.assertEqual(probe(variant, live(1), variant, live(2)), (health.OK, 2))

    def test_cross_origin_media_is_not_fetched(self):
        external = live(2).replace("/live/", "https://example.org/other/")
        self.assertEqual(probe(live(1), external), (health.UNKNOWN, 0))
        self.assertEqual(probe("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5\nhttps://example.org/a.m3u8"),
                         (health.FORMAT, 0))

    def test_redirect_to_regional_node_and_slate(self):
        node = URL.replace(update.CDN, "https://fi-06.smotret-televizor.sbs")
        redirect = health.HTTPError(URL, 302, "Found", {"Location": node}, None)
        self.assertEqual(probe(redirect, live(40, "slate/nosignal"), live(44, "slate/nosignal")),
                         (health.SLATE, 0))

    def test_reject_other_hosts_channel_changes_and_query_parameters(self):
        node = URL.replace(update.CDN, "https://de-08.smotret-televizor.sbs")
        for bad in (node + "?token=123", node.replace("ExampleURL", "SomeOtherChannel"),
                    node.replace(".sbs/", ".sbs.example.org/"), node.replace("https:", "http:")):
            redirect = health.HTTPError(URL, 302, "Found", {"Location": bad}, None)
            self.assertEqual(probe(redirect), ("HTTP 302", 0))

    def test_timeout_is_not_reported_as_a_slate(self):
        for exc in (TimeoutError(), health.URLError(TimeoutError())):
            self.assertEqual(probe(exc, exc), (health.TIMEOUT, 0))
        self.assertEqual(probe(health.URLError("connect failed"), live(4), live(5)), (health.OK, 2))

    def test_timeout_after_no_signal(self):
        self.assertEqual(probe(live(1, "slate/nosignal"), TimeoutError()), (health.SLATE, 0))

    def test_video_packets_only(self):
        header = bytes.fromhex("47 41 00 10 00 00 01 E0")
        self.assertTrue(health.has_video(header.ljust(188, b"0") * 3))
        self.assertFalse(health.has_video(b"<html/>" * 1000))
        self.assertFalse(health.has_video(b"G" * 65536))


class RefreshTests(unittest.TestCase):
    def test_existing_url_rechecked_then_failover(self):
        original = update.FILE.read_text(encoding="utf-8")
        original = original.replace(original.splitlines()[2], URL)
        old = URL
        source = f'#EXTINF:-1 tvg-id="{KEY}",Okko\n{BACKUP}\n'
        seen = []

        def check(url):
            seen.append(url)
            return health.OK if url == BACKUP else health.SLATE

        with contextlib.redirect_stdout(io.StringIO()):
            result, state = update.refresh(original, [original, source], check)
        self.assertEqual(result, original.replace(old, BACKUP))
        self.assertEqual(seen.count(old), 1)
        self.assertIn(health.OK, state)
        self.assertEqual(state.count("| " + health.SLATE + " |"), 2)

    def test_outage_preserves_all_entries(self):
        original = update.FILE.read_text(encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            result, state = update.refresh(original, [], lambda url: health.SLATE)
        self.assertEqual(result, original)
        self.assertNotIn(health.OK, state)
        self.assertIn("Окко Футбол | Нет сигнала", state)

    def test_permitted_origins_and_ids(self):
        self.assertFalse(update.permitted(KEY, URL + "?token=private"))
        self.assertFalse(update.permitted(KEY, "https://example.org/fake.m3u8"))
        self.assertFalse(update.permitted("okko-sport", BACKUP))
        self.assertTrue(update.permitted(KEY, BACKUP))
        mirror = update.MIRROR + "/live/Mirror01.m3u8"
        self.assertEqual(list(update.parse(f"#EXTINF:-1,Окко.Спорт 2\n{mirror}", {})),
                         [("okko-sport-2", mirror)])
