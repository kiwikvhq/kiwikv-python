"""The client against a running service. Skipped unless KIWI_KEY and KIWI_URL are set.

It writes and deletes keys starting with "sdk-test-".
"""

import os
import threading
import time
import unittest
import uuid

from kiwikv import KiwiError, KiwiKV

KEY, URL = os.environ.get("KIWI_KEY"), os.environ.get("KIWI_URL")


@unittest.skipUnless(KEY and URL, "set KIWI_KEY and KIWI_URL to run")
class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.kv = KiwiKV(KEY, base_url=URL)
        self.p = f"sdk-test-{uuid.uuid4().hex[:8]}."

    def tearDown(self):
        for k in list(self.kv.keys(prefix=self.p)):
            self.kv.delete(k.key)
        self.kv.close()

    def test_values(self):
        kv, p = self.kv, self.p
        saved = kv.put(p + "text", "héllo")
        entry = kv.get_entry(p + "text")
        self.assertEqual((entry.value, entry.version_id), ("héllo", saved.version_id))
        for name, value in {"json": {"name": "Budi", "n": [1, 2.5, None, True]}, "list": [], "bin": bytes(range(256)), "empty": "", "none": b""}.items():
            kv.put(p + name, value)
            self.assertEqual(kv.get(p + name), value)
        big = os.urandom(1_000_000)
        kv.put(p + "big", big)
        self.assertEqual(kv.get(p + "big"), big)
        odd = p + "user:1 é?#%+& 😀"
        kv.put(odd, "odd")
        self.assertEqual(kv.get(odd), "odd")
        self.assertTrue(kv.has(odd))
        self.assertIn(odd, [k.key for k in kv.keys(prefix=p)])
        self.assertIsNone(kv.get(p + "missing"))
        self.assertFalse(kv.has(p + "missing"))
        kv.delete(p + "missing")

    def test_versions(self):
        kv, doc = self.kv, self.p + "doc"
        v1 = kv.put(doc, "one")
        with self.assertRaises(KiwiError) as e:
            kv.put(doc, "x", only_if_new=True)
        self.assertTrue(e.exception.is_conflict)
        v2 = kv.put(doc, "two", if_match=v1.version_id)
        with self.assertRaises(KiwiError):
            kv.put(doc, "stale", if_match=v1.version_id)
        self.assertEqual([v.version_id for v in kv.versions(doc)], [v2.version_id, v1.version_id])
        self.assertEqual(kv.get(doc, version=v1.version_id), "one")
        self.assertEqual(kv.versions(self.p + "never"), [])
        kv.restore(doc, v1.version_id)
        self.assertEqual(kv.get(doc), "one")
        kv.delete(doc)
        self.assertIsNone(kv.get(doc))
        self.assertTrue(kv.versions(doc)[0].is_delete_marker)
        kv.restore(doc, v2.version_id)
        self.assertEqual(kv.get(doc), "two")

    def test_expiry_and_counters(self):
        kv, p = self.kv, self.p
        self.assertGreater(kv.put(p + "tmp", "t", expires_in=3600).expires_at, time.time())
        kv.put(p + "gone", "t", expires_in=1)
        time.sleep(2)
        self.assertIsNone(kv.get(p + "gone"))
        self.assertEqual([kv.incr(p + "n"), kv.incr(p + "n", 5), kv.incr(p + "n", -2)], [1, 6, 4])
        threads = [threading.Thread(target=lambda: [kv.incr(p + "many") for _ in range(5)]) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(kv.incr(p + "many", 0), 40)
        kv.put(p + "word", "abc")
        with self.assertRaises(KiwiError) as e:
            kv.incr(p + "word")
        self.assertEqual(e.exception.status, 409)

    def test_listing_usage_and_refusals(self):
        kv, p = self.kv, self.p
        for k in ("a.1", "a.2", "a.3", "b.1"):
            kv.put(p + k, k)
        page = kv.list(prefix=p + "a.", limit=2)
        self.assertEqual([k.key for k in page.keys], [p + "a.1", p + "a.2"])
        self.assertTrue(page.cursor)
        self.assertEqual([k.key for k in kv.keys(prefix=p + "a.", page_size=2)], [p + "a.1", p + "a.2", p + "a.3"])
        self.assertIn("plan", kv.usage())
        with self.assertRaises(KiwiError) as e:
            KiwiKV("kiwi_nope", base_url=URL).get("a")
        self.assertEqual(e.exception.status, 401)


if __name__ == "__main__":
    unittest.main()
