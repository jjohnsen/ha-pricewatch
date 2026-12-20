"""Tester for FINN-parseren, lagringen og migreringen. Kjør fra rotmappen: python -m unittest"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "pricewatch" / "app"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(APP))

import finn  # noqa: E402
import prisjakt  # noqa: E402
import report  # noqa: E402
import store  # noqa: E402


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(alert: dict) -> dict:
    return {ad["item_id"]: ad for ad in alert["ads"]}


class ParseAlertTest(unittest.TestCase):
    def test_dealer_and_private(self):
        alert = finn.parse_alert(fixture("finn_alert_dealer.txt"))
        self.assertEqual(alert["search_id"], "22222222")
        self.assertEqual(alert["search_name"], "apple tv 4k")
        self.assertEqual(alert["hits_total"], 6)
        self.assertEqual(len(alert["ads"]), 6)
        self.assertEqual(alert["skipped"], 0)
        dealer = by_id(alert)["482056094"]
        self.assertEqual(dealer["seller"], "Bergen Hifi")
        self.assertFalse(dealer["is_private"])
        self.assertEqual(dealer["location"], "Strusshamn")
        self.assertEqual(dealer["price"], 17990)
        self.assertEqual(dealer["title"], "Yamaha RX-A4A 1 stk igjen , førstemann til møllen !")
        private = by_id(alert)["482042753"]
        self.assertEqual((private["seller"], private["is_private"], private["location"], private["price"]),
                         ("Privat", True, "Frei", 2249))

    def test_edge_cases(self):
        alert = finn.parse_alert(fixture("finn_alert_edge_cases.txt"))
        self.assertEqual(alert["search_name"], "Lenovo, Stasjonær PC")
        self.assertEqual((alert["hits_total"], len(alert["ads"])), (38, 7))
        expected = {
            "480361447": ("Dell PC, Lenovo kabinett. Gis bort", "Privat", True, "Oslo", None, False),
            "480363014": ("Servere og datamaskiner kjøpes!", "Johnsen drift as", False, "Rolvsøy", 1000, False),
            "480401826": ("HP Pavilion Gaming-PC m/ GTX 1650 SUPER og RGB-tastatur – HBO 2 500 kr",
                          "Privat", True, "Svolvær", 2500, False),
            "480406494": ("Lenovo stasjonær PC", "Privat", True, "Sarpsborg", 1, False),
            "482908957": ("Samsung 4K UHD TV med veggfeste", "Privat", True, "Tromsø", 300, True),
            "482000001": ("RESERVERT- Samsung 55” 4K Smart-TV (UE55MU6475) – Pen stand",
                          "Privat", True, "Haslum", 1400, False),
            "482454141": ("HP Pavilion Gaming TG01 – Ryzen 5 4600G, RTX 2060 6 GB",
                          "Privat", True, "Sande i Vestfold", 6990, False),
        }
        ads = by_id(alert)
        self.assertEqual(list(ads), list(expected))
        for item_id, (title, seller, private, location, price, reserved) in expected.items():
            ad = ads[item_id]
            self.assertEqual((ad["title"], ad["seller"], ad["is_private"], ad["location"], ad["price"],
                              ad["reserved"]), (title, seller, private, location, price, reserved), item_id)

    def test_nbsp_and_crlf(self):
        text = fixture("finn_alert_dealer.txt").replace("2 249 kr", "2\u00a0249 kr").replace("\n", "\r\n")
        self.assertEqual(by_id(finn.parse_alert(text))["482042753"]["price"], 2249)

    def test_images_matched_by_item_id(self):
        images = finn.image_urls(fixture("finn_alert_images.html"))
        self.assertEqual(len(images), 2)  # bare annonsebildene, ikke logo eller sporingspiksel
        text = fixture("finn_alert_dealer.txt").replace("482042753", "482963527").replace("482089904", "482962747")
        ads = by_id(finn.parse_alert(text, images))
        self.assertIn("/482963527/", ads["482963527"]["image_url"])
        self.assertIn("/482962747/", ads["482962747"]["image_url"])
        self.assertIsNone(ads["482056094"]["image_url"])

    def test_search_id_from_alert_link(self):
        text = fixture("finn_alert_dealer.txt").replace("&stored-id=22222222", "")
        self.assertEqual(finn.parse_alert(text)["search_id"], "22222222")

    def test_bad_block_is_skipped(self):
        text = fixture("finn_alert_dealer.txt").replace("Privat, Lena 3 800 kr", "uten komma")
        alert = finn.parse_alert(text)
        self.assertEqual((len(alert["ads"]), alert["skipped"]), (5, 1))

    def test_not_an_alert(self):
        with self.assertRaises(finn.ParseError):
            finn.parse_alert("Hei\nTakk for handelen!\n")

    def test_is_alert(self):
        self.assertTrue(finn.is_alert("agent@finn.no", "Nye annonser: apple tv 4k"))
        self.assertTrue(finn.is_alert("Agent@FINN.no", "Nye annonser: x"))
        self.assertFalse(finn.is_alert("noreply@finn.no", "Nye annonser: x"))
        self.assertFalse(finn.is_alert("agent@finn.no", "Prisfall på favoritten din"))


class EmlTest(unittest.TestCase):
    def test_message_from_eml(self):
        m = EmailMessage()
        m["From"] = "FINN <agent@finn.no>"
        m["Subject"] = "Nye annonser: apple tv 4k"
        m["Date"] = "Fri, 19 Dec 2026 04:03:26 +0100"
        m["Message-ID"] = "<test-1@finn.no>"
        m.set_content(fixture("finn_alert_dealer.txt"))
        m.add_alternative(fixture("finn_alert_images.html"), subtype="html")
        msg = finn.message_from_eml(m.as_bytes())
        self.assertEqual((msg["from"], msg["subject"], msg["message_id"], msg["date"]),
                         ("agent@finn.no", "Nye annonser: apple tv 4k", "<test-1@finn.no>", "2026-12-19T03:03:26Z"))
        self.assertEqual(len(msg["images"]), 2)
        self.assertEqual(len(finn.parse_alert(msg["text"], msg["images"])["ads"]), 6)


class DbTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.tmp = tmp
        self.addCleanup(tmp.cleanup)  # kjøres sist, etter at tilkoblingene er lukket
        old = os.environ.get("PRICEWATCH_DATA")
        self.addCleanup(lambda: os.environ.pop("PRICEWATCH_DATA") if old is None
                        else os.environ.__setitem__("PRICEWATCH_DATA", old))
        os.environ["PRICEWATCH_DATA"] = tmp.name

    def db(self) -> sqlite3.Connection:
        con = store.db()
        self.addCleanup(con.close)
        return con


class StoreTest(DbTestCase):
    def msg(self, text: str, message_id: str = "<a@finn.no>", date: str = "2026-12-01T03:05:50Z") -> dict:
        return {"v": 1, "from": "agent@finn.no", "subject": "Nye annonser: x", "date": date,
                "message_id": message_id, "text": text, "images": []}

    def store(self, con, msg: dict) -> bool:
        return finn.store_alert(con, msg, finn.parse_alert(msg["text"], msg["images"]))

    def test_store_and_dedup(self):
        con = self.db()
        msg = self.msg(fixture("finn_alert_dealer.txt"))
        self.assertTrue(self.store(con, msg))
        self.assertFalse(self.store(con, msg))  # samme mail levert to ganger
        self.assertEqual(con.execute("select count(*) from snapshots").fetchone()[0], 1)
        self.assertEqual(con.execute("select count(*) from observations").fetchone()[0], 6)
        watch = con.execute("select uuid, label, source, tags from watches").fetchone()
        self.assertEqual(watch, ("finn:22222222", "apple tv 4k", "finn", "[]"))
        snap = con.execute("select n_products, hits_total, message_id from snapshots").fetchone()
        self.assertEqual(snap, (6, 6, "<a@finn.no>"))
        model, price, title, extra = con.execute(
            "select model, price, title, extra from observations where item_id = '482056094'").fetchone()
        self.assertEqual((model, price), (finn.UNCLASSIFIED, 17990))
        self.assertEqual(json.loads(extra)["seller"], "Bergen Hifi")

    def test_same_second_and_classification_kept(self):
        con = self.db()
        text = fixture("finn_alert_dealer.txt")
        self.store(con, self.msg(text, "<a@finn.no>"))
        con.execute("update observations set model = 'Apple TV 4K 1. gen', name = 'Apple TV 4K 1. gen'"
                    " where item_id = '482042753'")
        con.commit()
        self.assertTrue(self.store(con, self.msg(text.replace("2 249 kr", "1 999 kr"), "<b@finn.no>")))
        rows = con.execute("select ts, model, price, name from observations where item_id = '482042753'"
                           " order by ts").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], rows[0][0] + 1)  # samme sekund: ett sekund lagt på
        self.assertEqual(rows[1][1:], ("Apple TV 4K 1. gen", 1999, "Apple TV 4K 1. gen"))

    def test_finn_watch_not_touched_by_changedetection_rules(self):
        con = self.db()
        self.store(con, self.msg(fixture("finn_alert_dealer.txt")))
        con.close()
        data = report.build_report_data(None)  # FINN-søket blir en egen kategori (kind finn), ikke en Philips-kategori
        self.assertEqual([c.get("kind") for c in data["categories"]], ["finn"])
        with self.assertRaises(ValueError):  # FINN-ID-er er ikke modeller for Prisjakt
            prisjakt.add_ref_price("482056094", 100)


class ImageProxyTest(DbTestCase):
    def test_fetch_once_and_only_known_ads(self):
        import images
        con = self.db()
        text = fixture("finn_alert_dealer.txt").replace("482042753", "482963527")
        msg = {"from": finn.SENDER, "subject": "Nye annonser: x", "date": "2026-12-01T03:05:50Z", "message_id": "<i@finn.no>",
               "text": text, "images": finn.image_urls(fixture("finn_alert_images.html"))}
        finn.store_alert(con, msg, finn.parse_alert(text, msg["images"]))
        calls = []
        fetch = lambda url: calls.append(url) or b"\xff\xd8jpeg"
        path = images.image_path("482963527", fetch=fetch)
        self.assertEqual(path.read_bytes(), b"\xff\xd8jpeg")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].startswith("https://images.finncdn.no/"))   # http i mailen hentes over https
        self.assertEqual(images.image_path("482963527", fetch=fetch), path)
        self.assertEqual(len(calls), 1)                                       # andre gang: fra disk
        self.assertIsNone(images.image_path("482056094", fetch=fetch))         # annonsen har ikke bilde
        self.assertIsNone(images.image_path("../etc/passwd", fetch=fetch))
        self.assertEqual(len(calls), 1)

    def test_fill_images(self):
        con = self.db()
        text = fixture("finn_alert_dealer.txt")
        msg = {"from": finn.SENDER, "subject": "Nye annonser: x", "date": "2026-12-01T03:05:50Z", "message_id": "<j@finn.no>",
               "text": text, "images": []}
        finn.store_alert(con, msg, finn.parse_alert(text))
        url = "https://images.finncdn.no/dynamic/t480/item/482042753/abc?format=jpg"
        self.assertEqual(finn.fill_images(con, [url, "https://example.com/x.jpg",
                                                "https://images.finncdn.no/dynamic/t480/item/999/x"]), 1)
        self.assertEqual(con.execute("select image_url from observations where item_id = '482042753'").fetchone()[0], url)
        self.assertEqual(finn.fill_images(con, [url.replace("abc", "def")]), 0)   # har bilde fra før: endres ikke


def ad_page(item: dict, meta: dict | None = None, **page) -> str:
    """En annonseside slik finn.no lager den: dataene som JSON i en JS-streng."""
    item = {**item, "meta": meta or {}}
    data = {"loaderData": {"root": {}, "item-recommerce": {"itemData": item, "meta": {"isInactive": False}, **page}}}
    return f"<html><script>window.__staticRouterHydrationData = JSON.parse({json.dumps(json.dumps(data))});</script></html>"


class AdStatusTest(DbTestCase):
    def test_parse_page(self):
        import finn_status
        sold = finn_status.parse_page(ad_page(
            {"title": "Apple TV 4K", "disposed": True, "disposedText": "Solgt", "price": 900, "description": " Pen \n",
             "extras": [{"id": "condition", "label": "Tilstand", "value": "Som ny"}],
             "location": {"postalCode": "9019", "postalName": "Tromsø"}},
            {"isInactive": True, "edited": "2026-12-15T13:27:18+01:00"},
            transactableData={"eligibleForShipping": True}))
        self.assertEqual(sold, {"status": "solgt", "status_text": "Solgt", "price": 900, "title": "Apple TV 4K",
                                "condition": "Som ny", "description": "Pen", "location": "9019 Tromsø",
                                "shipping": True, "edited": "2026-12-15T13:27:18+01:00"})
        status = lambda item, meta=None: finn_status.parse_page(ad_page(item, meta))["status"]
        self.assertEqual(status({"disposed": False}, {"isInactive": True}), "inaktiv")
        self.assertEqual(status({"title": "(Reservert) Apple TV"}), "reservert")
        self.assertEqual(status({"title": "Apple TV", "disposed": False}, {"isInactive": False}), "aktiv")
        with self.assertRaises(finn_status.CheckError):
            finn_status.parse_page("<html>ikke en annonse</html>")

    def test_check_and_manual(self):
        import finn_status
        con = self.db()
        text = fixture("finn_alert_dealer.txt")
        msg = {"from": finn.SENDER, "subject": "Nye annonser: x", "date": "2026-12-01T03:05:50Z",
               "message_id": "<s@finn.no>", "text": text, "images": []}
        finn.store_alert(con, msg, finn.parse_alert(text))
        page = finn_status.fetch("482042753", get=lambda _id: (200, ad_page({"title": "X", "price": 2000})))
        saved = finn_status.save_check(con, "482042753", page)
        self.assertEqual((saved["status"], saved["manual"], saved["info"]["price"]), ("aktiv", False, 2000))
        gone = finn_status.fetch("482042753", get=lambda _id: (404, ""))
        self.assertEqual(gone, {"status": "fjernet"})

        manual = finn_status.set_manual(con, "482042753", "solgt")
        self.assertEqual((manual["status"], manual["manual"], manual["info"]["price"]), ("solgt", True, 2000))
        self.assertIsNone(finn_status.set_manual(con, "482042753", None)["status"])
        for bad in [("482042753", "borte"), ("999", "solgt"), ("../x", "solgt")]:
            with self.assertRaises(finn_status.CheckError):
                finn_status.set_manual(con, *bad)

        finn_status.set_manual(con, "482042753", "reservert")
        ad = next(a for c in report.finn_categories(con) for p in c["products"] for a in p["ads"] if a["id"] == "482042753")
        self.assertEqual((ad["status"], ad["manual"], ad["info"]["price"]), ("reservert", True, 2000))


class MigrationTest(DbTestCase):
    def test_v0_to_v1(self):
        path = Path(self.tmp.name) / "pricewatch.sqlite"
        con = sqlite3.connect(path)
        con.executescript(store.SCHEMA)
        con.execute("insert into watches values ('w1', 'Luftrensere', 'https://x', '[\"t1\"]', 100)")
        con.execute("insert into snapshots values ('w1', 100, 1)")
        con.execute("insert into observations values ('w1', 100, 'AC0920/10R1', 'Renser', 1999, 2499)")
        con.execute("insert into observations values ('prisjakt', 200, 'AC0920/10R1', null, 2100, null)")
        con.commit()
        con.close()

        con = self.db()
        self.assertEqual(con.execute("pragma user_version").fetchone()[0], store.SCHEMA_VERSION)
        self.assertEqual(con.execute("select source from watches").fetchone()[0], "changedetection")
        self.assertEqual(con.execute("select item_id, price, list_price from observations where watch_uuid = 'w1'")
                         .fetchone(), ("", 1999, 2499))
        self.assertEqual(con.execute("select count(*) from observations").fetchone()[0], 2)
        con.close()
        con = self.db()  # andre gang: ingenting å gjøre
        self.assertEqual(con.execute("select count(*) from observations").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
