"""Tester for Philips-parseren, rapportdataene og history. Kjør fra rotmappen: python -m unittest discover -s tests"""

import contextlib
import io
import unittest
from unittest import mock

from test_finn import DbTestCase, fixture  # legger også app-mappen til sys.path

import changedetection  # noqa: E402
import prisjakt  # noqa: E402
import report  # noqa: E402
from config import PricewatchError  # noqa: E402


class ParseProductsTest(unittest.TestCase):
    def test_new_format(self):
        products = changedetection.parse_products(fixture("philips_snapshot_new.txt"))
        self.assertEqual([p["model"] for p in products], ["AC0920/10R1", "AC0951/13R1", "AMF870/15R1", "HU2510/10R1"])
        self.assertEqual(products[2], {"model": "AMF870/15R1", "list_price": 6499.0, "price": 4549.3,
                                       "name": "Air Performer 8000-serien 3-i-1 luftrenser, vifte og varmeapparat"})
        self.assertEqual((products[3]["price"], products[3]["list_price"]), (1199.0, None))  # ikke på tilbud

    def test_old_format_with_noise(self):
        # Eldre snapshots: meny og filtre først, «kr» foran tallet, prisene to ganger, stjerner og «Sammenlign»
        products = changedetection.parse_products(fixture("philips_snapshot_old.txt"))
        self.assertEqual([(p["model"], p["price"], p["list_price"]) for p in products], [
            ("AC3737/10R1", 2312.8, 5782.0), ("AC0951/13R1", 879.6, 2199.0),
            ("AC0920/10R1", 647.59, 1618.97), ("AC0651/10R1", 601.2, 1503.0)])
        self.assertEqual(products[0]["name"], "3000-serien 2-i-1 luftrenser og luftfukter")
        self.assertIsNone(products[3]["name"])  # linjen over er «4.5 av 5 stjerner…», ikke et navn

    def test_price_formats(self):
        text = "Navn\nAB1234/10\nForeslått utsalgspris 1.299,00 kr\n999,- \n"
        self.assertEqual(changedetection.parse_products(text)[0],
                         {"model": "AB1234/10", "name": "Navn", "list_price": 1299.0, "price": 999.0})

    def test_empty_category(self):
        self.assertTrue(changedetection.is_empty_category("\n  Beklager, vi fant ingen resultater for \n"))
        self.assertFalse(changedetection.is_empty_category(""))                      # ukjent: kan være en feilside
        self.assertFalse(changedetection.is_empty_category("Noe gikk galt"))
        self.assertFalse(changedetection.is_empty_category(fixture("philips_snapshot_new.txt")))


class SyncTest(DbTestCase):
    def test_empty_category_is_stored(self):
        texts = {100: "Navn\nAB1234/10\nForeslått utsalgspris 1 000 kr\n500 kr", 200: "Feilside",
                 300: "Beklager, vi fant ingen resultater for"}

        def api_get(path, as_json=True):
            if path == "/tags":
                return {}
            return {str(ts): "" for ts in texts} if path.endswith("/history") else texts[int(path.rsplit("/", 1)[1])]
        with mock.patch.object(changedetection, "api_get", api_get), contextlib.redirect_stdout(io.StringIO()):
            changedetection.sync(["w1"], {"w1": {"title": "Espresso"}})
        con = self.db()
        self.addCleanup(con.close)
        self.assertEqual(con.execute("select ts, n_products, hits_total from snapshots order by ts").fetchall(),
                         [(100, 1, None), (200, 0, None), (300, 0, 0)])
        [cat] = report.build_report_data(None)["categories"]
        self.assertEqual(cat["products"][0]["timeline"], [[100, 500, 1000, "a"], [300, None, None, "x"]])


class ReportDataTest(DbTestCase):
    """Én kategori med fire snapshots:

    ts 100: A 900/1000, B 500/800, C uten veil. pris
    ts 150: tomt (feilside), ignoreres
    ts 200: A 850/1000, B uten veil. pris, C uten veil. pris
    ts 300: A 850/1000 (B er borte)
    """

    def setUp(self):
        super().setUp()
        con = self.db()
        con.execute("insert into tags values ('t1', 'Philips'), ('t2', 'Annet')")
        con.execute("insert into watches (uuid, label, url, tags, last_checked)"
                    " values ('w1', 'Luftrensere', 'https://x', '[\"t1\"]', 400)")
        snaps = {
            100: [("AA1000/10", "Renser A", 900, 1000), ("BB2000/10", "Renser B", 500, 800),
                  ("CC3000/10", "Renser C", 700, None)],
            150: [],
            200: [("AA1000/10", "Renser A", 850, 1000), ("BB2000/10", None, 450, None),
                  ("CC3000/10", "Renser C", 700, None)],
            300: [("AA1000/10", "Renser A ny", 850, 1000)],
        }
        for ts, products in snaps.items():
            con.execute("insert into snapshots (watch_uuid, ts, n_products) values ('w1', ?, ?)", (ts, len(products)))
            con.executemany("insert into observations (watch_uuid, ts, model, name, price, list_price)"
                            " values ('w1', ?, ?, ?, ?, ?)", [(ts, *p) for p in products])
        # En FINN-watch skal ikke bli en kategori her
        con.execute("insert into watches (uuid, label, tags, source) values ('finn:1', 'apple tv', '[]', 'finn')")
        con.execute("insert into snapshots (watch_uuid, ts, n_products) values ('finn:1', 100, 1)")
        con.execute("insert into observations (watch_uuid, ts, model, price, item_id)"
                    " values ('finn:1', 100, 'uklassifisert', 500, '123')")
        con.commit()
        con.close()

    def products(self, tag=None) -> dict:
        data = report.build_report_data(tag)
        return {p["model"]: p for c in data["categories"] if c.get("kind") != "finn" for p in c["products"]}

    def test_categories(self):
        cat, finn_cat = report.build_report_data(None)["categories"]   # FINN-søkene kommer etter Philips
        self.assertEqual((finn_cat["kind"], finn_cat["label"]), ("finn", "apple tv"))
        self.assertEqual((cat["uuid"], cat["label"], cat["start"], cat["end"]), ("w1", "Luftrensere", 100, 400))

    def test_products(self):
        products = self.products()
        self.assertEqual(set(products), {"AA1000/10", "BB2000/10"})  # C har aldri hatt gyldig pris
        a, b = products["AA1000/10"], products["BB2000/10"]
        self.assertEqual((a["name"], a["price"], a["list_price"], a["min"], a["max"], a["state"]),
                         ("Renser A ny", 850, 1000, 850, 900, "a"))
        self.assertEqual(a["timeline"], [[100, 900, 1000, "a"], [200, 850, 1000, "a"]])
        self.assertEqual((a["first_seen"], a["last_seen"]), (100, 300))
        # B: navnet fra siste observasjon med navn, siste gyldige pris, så «uten gyldig pris» og «ikke på siden»
        self.assertEqual((b["name"], b["price"], b["list_price"], b["state"]), ("Renser B", 500, 800, "x"))
        self.assertEqual(b["timeline"], [[100, 500, 800, "a"], [200, None, None, "u"], [300, None, None, "x"]])

    def test_prisjakt(self):
        prisjakt.add_ref_price("aa1000/10", "1 234,50", "Philips A", ts=500)
        self.assertEqual(self.products()["AA1000/10"]["ref"], [[500, 1234.5, "Philips A"]])
        with self.assertRaises(ValueError):
            prisjakt.add_ref_price("ZZ9999/10", 100)
        self.assertTrue(prisjakt.delete_ref_price("AA1000/10", 500))
        self.assertEqual(self.products()["AA1000/10"]["ref"], [])

    def test_tag(self):
        self.assertEqual(len(self.products("philips")), 2)
        self.assertEqual(self.products("Annet"), {})
        with self.assertRaises(PricewatchError):
            report.build_report_data("Finnes ikke")

    def test_history(self):
        rows = report.history()
        self.assertEqual([(r["timestamp"], r["model"], r["price"]) for r in rows],
                         [(100, "AA1000/10", 900), (100, "BB2000/10", 500), (200, "AA1000/10", 850),
                          (300, "AA1000/10", 850)])
        self.assertEqual(rows[0]["watch"], "Luftrensere")
        changes = report.only_changes(report.history(model="aa1000/10"))
        self.assertEqual([(r["timestamp"], r["price"]) for r in changes], [(100, 900), (200, 850)])
        self.assertEqual(report.history(tag="Annet"), [])


if __name__ == "__main__":
    unittest.main()
