"""Tester for klassifiseringen og OpenAI-klienten (med mock, uten nettverk)."""

import json
import os
import unittest
from pathlib import Path

from test_finn import DbTestCase, fixture  # legger også app-mappen til sys.path

import classify  # noqa: E402
import finn  # noqa: E402
import openai_client  # noqa: E402
import report  # noqa: E402
from config import PricewatchError  # noqa: E402

CATALOG = {"22222222": {"description": "Apple TV-bokser.", "models": {
    "Apple TV 4K 3. gen 128 GB": "A2843", "Apple TV 4K 1. gen": "A1842"}}}


class FakeAI:
    """Svarer med modellen i answers[item_id], eller utelater annonsen hvis den mangler."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []

    def __call__(self, instructions, data, name, schema):
        ads = [json.loads(line) for line in data.splitlines()]
        self.calls.append({"instructions": instructions, "ads": ads, "schema": schema})
        return {"ads": [{"item_id": a["item_id"], "model": self.answers[a["item_id"]], "reason": "fordi"}
                        for a in ads if a["item_id"] in self.answers]}


class ClassifyTest(DbTestCase):
    def setUp(self):
        super().setUp()
        os.environ["PRICEWATCH_FINN_CONFIG"] = str(Path(self.tmp.name) / "finn.json")
        self.addCleanup(os.environ.pop, "PRICEWATCH_FINN_CONFIG")
        self.write_catalog(CATALOG)
        self.con = self.db()
        self.store("<a@finn.no>", fixture("finn_alert_dealer.txt"))

    def write_catalog(self, catalog: dict) -> None:
        classify.catalog_path().write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")

    def store(self, message_id: str, text: str, date: str = "2026-12-01T03:05:50Z") -> None:
        msg = {"from": finn.SENDER, "subject": "Nye annonser: x", "date": date, "message_id": message_id,
               "text": text, "images": []}
        finn.store_alert(self.con, msg, finn.parse_alert(text))

    def models(self) -> dict:
        return dict(self.con.execute("select item_id, model from observations"))

    def test_classify_waiting_ads(self):
        ai = FakeAI({"482042753": "Apple TV 4K 1. gen", "482056094": "irrelevant"})
        self.assertEqual(classify.classify(self.con, respond=ai), {"finn:22222222": 2})
        [call] = ai.calls
        self.assertEqual(len(call["ads"]), 6)
        self.assertIn("A2843", call["instructions"])
        ad_schema = call["schema"]["properties"]["ads"]["items"]["properties"]
        self.assertEqual(ad_schema["model"]["enum"],
                         ["Apple TV 4K 3. gen 128 GB", "Apple TV 4K 1. gen", "ukjent", "irrelevant"])
        self.assertEqual(sorted(ad_schema["item_id"]["enum"]), sorted(a["item_id"] for a in call["ads"]))
        private = next(a for a in call["ads"] if a["item_id"] == "482042753")
        self.assertEqual((private["seller"], private["price"]), ("privat", 2249))
        models = self.models()
        self.assertEqual((models["482042753"], models["482056094"]), ("Apple TV 4K 1. gen", "irrelevant"))
        self.assertEqual(list(models.values()).count(finn.UNCLASSIFIED), 4)  # ikke besvart: venter til neste runde
        name, reason = self.con.execute("select name, json_extract(extra, '$.reason') from observations"
                                        " where item_id = '482042753'").fetchone()
        self.assertEqual((name, reason), ("Apple TV 4K 1. gen", "fordi"))
        self.assertIn("reason", call["schema"]["properties"]["ads"]["items"]["required"])

        # Neste runde sender bare de som venter
        ai2 = FakeAI({})
        classify.classify(self.con, respond=ai2)
        self.assertEqual(len(ai2.calls[0]["ads"]), 4)

    def test_new_mail_keeps_model_and_all_reclassifies(self):
        classify.classify(self.con, respond=FakeAI({"482042753": "Apple TV 4K 1. gen"}))
        text = fixture("finn_alert_dealer.txt").replace("2 249 kr", "1 999 kr")
        self.store("<b@finn.no>", text, "2026-12-02T03:05:50Z")
        rows = self.con.execute("select model, json_extract(extra, '$.reason') from observations"
                                " where item_id = '482042753'").fetchall()
        self.assertEqual(rows, [("Apple TV 4K 1. gen", "fordi")] * 2)  # ny mail arver modell og begrunnelse

        ai = FakeAI({"482042753": "Apple TV 4K 3. gen 128 GB"})
        classify.classify(self.con, all_=True, respond=ai)
        self.assertEqual(len(ai.calls[0]["ads"]), 6)  # én per annonse, selv om den er i to mailer
        self.assertEqual(next(a["price"] for a in ai.calls[0]["ads"] if a["item_id"] == "482042753"), 1999)
        rows = self.con.execute("select model from observations where item_id = '482042753'").fetchall()
        self.assertEqual(rows, [("Apple TV 4K 3. gen 128 GB",)] * 2)

    def test_catalog_by_name_and_without_catalog(self):
        self.write_catalog({})
        ai = FakeAI({})
        self.assertEqual(classify.classify(self.con, respond=ai), {})
        self.assertEqual(ai.calls, [])
        self.write_catalog({"apple tv 4k": CATALOG["22222222"]})  # søkenavnet fra mailen
        classify.classify(self.con, respond=ai)
        self.assertEqual(len(ai.calls), 1)
        [w] = classify.watches_status(self.con)
        self.assertEqual((w["search_id"], w["catalog"], w["ads"], w["unclassified"]), ("22222222", True, 6, 6))

    def test_watch_filter(self):
        ai = FakeAI({})
        classify.classify(self.con, watch="99999999", respond=ai)
        self.assertEqual(ai.calls, [])
        classify.classify(self.con, watch="22222222", respond=ai)
        self.assertEqual(len(ai.calls), 1)


class FinnReportTest(ClassifyTest):
    def test_rows_per_model(self):
        self.write_catalog({"22222222": {**CATALOG["22222222"], "min_price": 2000}})
        classify.classify(self.con, respond=FakeAI({
            "482042753": "Apple TV 4K 1. gen",     # 2 249 kr
            "482089904": "Apple TV 4K 1. gen",     # 3 000 kr
            "482056094": "irrelevant",            # 17 990 kr, skjules
            "482037813": "ukjent"}))
        # Samme annonse kommer igjen med lavere pris dagen etter
        self.store("<b@finn.no>", fixture("finn_alert_dealer.txt").replace("2 249 kr", "2 099 kr"), "2026-12-02T03:05:50Z")
        self.con.commit()
        [cat] = report.finn_categories(self.con)
        rows = {p["model"]: p for p in cat["products"]}
        self.assertNotIn("irrelevant", rows)
        gen1 = rows["Apple TV 4K 1. gen"]
        self.assertEqual((gen1["n"], gen1["price"], gen1["min"], gen1["max"], gen1["rest"]), (2, 2099, 2099, 3000, False))
        self.assertEqual(gen1["median"], round((2099 + 3000) / 2))
        ad = next(a for a in gen1["ads"] if a["id"] == "482042753")
        self.assertEqual((ad["prices"][0][1], ad["price"], ad["reason"]), (2249, 2099, "fordi"))
        self.assertTrue(rows["ukjent"]["rest"])
        # Under min_price (2000): annonsene teller ikke med
        self.assertTrue(all(p["min"] >= 2000 for p in cat["products"]))

    def test_search_without_catalog(self):
        self.write_catalog({})
        [cat] = report.finn_categories(self.con)
        self.assertFalse(cat["catalog"])
        [row] = cat["products"]   # én vanlig rad med alle annonsene
        self.assertEqual((row["model"], row["rest"], row["n"]), (finn.UNCLASSIFIED, False, 6))
        [w] = classify.watches_status(self.con)
        self.assertEqual((w["catalog"], w["ads"], w["unclassified"]), (False, 6, 0))   # ingen venter


class OpenAIClientTest(unittest.TestCase):
    def setUp(self):
        old = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test"
        self.addCleanup(lambda: os.environ.__setitem__("OPENAI_API_KEY", old) if old
                        else os.environ.pop("OPENAI_API_KEY"))

    def call(self, response: dict):
        sent = []
        result = openai_client.respond_json("instr", "data", "x", {"type": "object"},
                                            post=lambda body: sent.append(body) or response)
        return result, sent[0]

    def test_request_and_answer(self):
        result, body = self.call({"status": "completed", "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": '{"ads": []}'}]}]})
        self.assertEqual(result, {"ads": []})
        self.assertEqual(body["text"]["format"], {"type": "json_schema", "name": "x", "schema": {"type": "object"},
                                                  "strict": True})
        self.assertIs(body["store"], False)
        self.assertEqual((body["instructions"], body["input"]), ("instr", "data"))

    def test_refusal_and_incomplete(self):
        with self.assertRaises(PricewatchError):
            self.call({"status": "completed", "output": [
                {"type": "message", "content": [{"type": "refusal", "refusal": "nei"}]}]})
        with self.assertRaises(PricewatchError):
            self.call({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}})

    def test_missing_key(self):
        os.environ.pop("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = ""
        self.assertFalse(openai_client.enabled())
        with self.assertRaises(PricewatchError):
            self.call({})


if __name__ == "__main__":
    unittest.main()
