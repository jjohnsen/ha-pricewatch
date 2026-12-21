"""Tester for henting av FINN-varsler fra Cloudflare-Workeren (uten nettverk)."""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1] / "pricewatch" / "app"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(APP))

import finn_mail  # noqa: E402
import store  # noqa: E402
from config import PricewatchError  # noqa: E402


def eml(sender="FINN <agent@finn.no>", subject="Nye annonser: apple tv 4k", text=None, mid="<a@finn.no>") -> bytes:
    msg = EmailMessage()
    msg["From"], msg["Subject"], msg["Message-ID"] = sender, subject, mid
    msg["Date"] = "Mon, 21 Dec 2026 07:00:00 +0100"
    msg.set_content(text or (FIXTURES / "finn_alert_dealer.txt").read_text(encoding="utf-8"))
    return msg.as_bytes()


class Worker:
    """Etterligner Workeren: liste, hent og slett."""

    def __init__(self, mails: dict):
        self.mails = mails

    def __call__(self, path: str, method: str = "GET") -> bytes:
        if path == "/mails":
            return json.dumps(list(self.mails)).encode()
        key = urllib.parse.unquote(path[len("/mails/"):])
        if method == "DELETE":
            del self.mails[key]
            return b""
        if self.mails[key] is None:
            raise FileNotFoundError(path)
        return self.mails[key]


class FinnMailTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"PRICEWATCH_DATA": tmp.name, "FINN_MAIL_URL": "https://x.test/",
                                             "FINN_MAIL_KEY": "hemmelig"})
        patch.start()
        self.addCleanup(patch.stop)
        self.con = store.db()
        self.addCleanup(self.con.close)

    def snapshots(self):
        return self.con.execute("select count(*) from snapshots").fetchone()[0]

    def test_stores_and_deletes(self):
        worker = Worker({"2026-12-21T06:00:00.000Z_a": eml()})
        results = finn_mail.store(self.con, finn_mail.fetch(worker))
        self.assertEqual((results[0]["ads"], results[0]["new"]), (6, True))
        self.assertEqual(len(worker.mails), 1)   # slettes først når delete kalles
        finn_mail.delete(results, worker)
        self.assertEqual(worker.mails, {})

    def test_same_alert_is_not_stored_twice(self):
        worker = Worker({"a": eml(), "b": eml()})
        self.assertEqual([r["new"] for r in finn_mail.store(self.con, finn_mail.fetch(worker))], [True, False])
        self.assertEqual([r["new"] for r in finn_mail.store(self.con, finn_mail.fetch(worker))], [False, False])
        self.assertEqual(self.snapshots(), 1)

    def test_unreadable_mail_is_kept(self):
        worker = Worker({
            "1": eml(sender="forwarding-noreply@google.com", subject="Gmail Forwarding Confirmation"),
            "2": eml(text="noe helt annet"), "3": eml()})
        results = finn_mail.store(self.con, finn_mail.fetch(worker))
        self.assertIn("skipped", results[0])
        self.assertIn("error", results[1])
        self.assertTrue(results[2]["new"])
        finn_mail.delete(results, worker)
        self.assertEqual(list(worker.mails), ["2"])

    def test_expired_mail_is_skipped(self):
        self.assertEqual([k for k, _ in finn_mail.fetch(Worker({"1": None, "2": eml()}))], ["2"])

    def test_http_errors(self):
        def fail(code):
            return mock.patch("urllib.request.urlopen",
                              side_effect=urllib.error.HTTPError("https://x.test", code, "feil", {}, None))
        with fail(500), self.assertRaisesRegex(PricewatchError, "HTTP 500"):
            finn_mail.fetch()
        with fail(401), self.assertRaisesRegex(PricewatchError, "finn_mail_key"):
            finn_mail.fetch()
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("nede")), \
                self.assertRaisesRegex(PricewatchError, "nede"):
            finn_mail.fetch()


if __name__ == "__main__":
    unittest.main()
