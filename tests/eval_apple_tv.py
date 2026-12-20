"""Evaluering av klassifiseringen for Apple TV-søket mot OpenAI (ikke en del av unittest).

63 ekte annonsetitler fra FINN-varsler 1.–20. desember 2026, med fasit ut fra tittelen. Kjøres for hånd etter
endringer i katalogen, instruksjonene eller modellen. Krever OPENAI_API_KEY (.env). Bruker finn.example.json.

    python tests/eval_apple_tv.py [--runs 2]

Fasit: W4 = 4. generasjon, WE = 3. gen Wi-Fi + Ethernet, W3 = 3. gen Wi-Fi, W2 = 2. generasjon,
U = Uønsket: 1. generasjon og eldre,
I = irrelevant, ? = ukjent (tittelen sier for lite).
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pricewatch" / "app"))

import classify  # noqa: E402
import openai_client  # noqa: E402

# (item_id, tittel, pris, fasit)
ADS = [
 ("483108766", "Universal fjernkontroll til Apple TV", 100, "I"),
 ("483090679", "Apple TV 4k 32GB", 1900, "?"),
 ("483134502", "Apple USB-C digital AV-multiportadapter (A2119) - HDMI og USB-A - Nypris: 999", 499, "I"),
 ("483085246", "Apple TV 4K 3. generasjon 64 GB Wi‑Fi med Siri Remote", 2300, "W3"),
 ("483091016", "Apple TV 4K 128 GB Wi‑Fi + Ethernet og strømtilførsel inkludert", 2600, "WE"),
 ("483080129", "Ematic Android TV 4K streamingboks med fjernkontroll", 450, "I"),
 ("483091312", "Google Chromecast med Google TV 4K Uåpnet", 1099, "I"),
 ("483040467", "Apple TV 4K med Siri Remote", 1890, "?"),
 ("483044430", "Org. Samsung HDMI-kabel 4K 1,5 m High Speed med Ethernet", 120, "I"),
 ("482963527", "ASUS RT-BE86U WiFi 7 Toppmodell – Ekstrem rekkevidde, 10G-port (Som ny)", 2800, "I"),
 ("482919305", "Samsung 75” Smart TV med 4K Apple TV", 4500, "I"),
 ("482940663", "Apple TV 4K 128 GB Wi‑Fi + Ethernet strømmeenhet", 2500, "WE"),
 ("482941086", "Apple TV 4k med hdmi kabel (Gratis frakt)", 2000, "?"),
 ("482944903", "Pedestals Apple TV 4K Mount", 250, "I"),
 ("482948037", "Apple TV mod A1427 (3. generasjon) med fjernkontroll og HDMI kabel", 500, "U"),
 ("482949915", "Apple Tv 4K 32 GB", 1800, "?"),
 ("482872266", "Apple TV 4K 32 Gb 4. gn (Md:A1842)", 2100, "U"),
 ("482892155", "Apple TV 4K – A1842 64 GB", 1800, "U"),
 ("482901953", "Apple TV 4K (1. generasjon)", 1000, "U"),
 ("482893160", "Apple 4K 64GB (A1842) med fjernkontroll.", 1850, "U"),
 ("482905592", "Apple TV 4K med fjernkontroll og HDMI-kabel 64 giga (a1842)", 1700, "U"),
 ("482811436", "Apple TV 4K 32 GB (A1842)", 1700, "U"),
 ("482755805", "Apple TV 4K holder – 3. og 4. gen (2022/2026)", 59, "I"),
 ("482769614", "Apple TV 4K 2nd Gen - 64GB", 2700, "W2"),
 ("482780114", "Apple TV 4K 2nd Gen 32GB", 2200, "W2"),
 ("d12a", "Apple TV 4K (4. gen) Den nyeste generasjonen", 3640, "W4"),
 ("d12b", "Apple TV 4K gen 4 første man til mølla", 2599, "W4"),
 ("d12c", "Apple TV 4K Wi‑Fi + Ethernet originalemballasje", 2499, "WE"),
 ("d12d", "Apple TV 4K 64 GB med fjernkontroll", 1290, "?"),
 ("482637816", "Veggholder til Apple TV HD og 4K (1. og 2. gen) (A)", 199, "I"),
 ("482660345", "Apple TV 4K 3. gen 128 GB Wi‑Fi + Ethernet", 1600, "WE"),
 ("482665887", "Apple TV HD 4 generasjon 32gb selges billig!!!", 1999, "U"),
 ("482675016", "Apple Tv 4K 32 GB", 1900, "?"),
 ("482685896", "Apple TV 4K 3 gen 64GB wifi selges", 2300, "W3"),
 ("482633261", "Veggholder til Apple TV 4K (3. gen og nyere)", 199, "I"),
 ("482546533", "Apple TV", 2500, "?"),
 ("482533710", "Philips Hue Play HDMI Sync Box 4K", 800, "I"),
 ("428460309", "Apple TV 4K gen 3 RESERVERT", 2500, "W3"),
 ("482433347", "Holder til Apple TV 4K.", 70, "I"),
 ("482434317", "Selger en Apple TV 4K 1. generasjon (A1842) som fungerer helt som den skal.", 1800, "U"),
 ("482436056", "Apple TV 4K 3. gen 64 GB – Smart Home/HomeKit, Siri Remote og strømkabel", 2500, "W3"),
 ("482438762", "Apple TV 4K (3. gen) 64 GB Wi-Fi – pent brukt", 2499, "W3"),
 ("482445783", "Apple TV", 2700, "?"),
 ("482452164", "Apple TV 4K 2. generasjon 32 GB (A2169)", 2200, "W2"),
 ("482456897", "Apple TV 4K", 1500, "?"),
 ("481671202", "Android TV 4K box med Chromecast", 370, "I"),
 ("482347190", "Apple TV 4K A1842", 950, "U"),
 ("482366455", "Apple TV 4K med Siri Remote", 2200, "?"),
 ("482369446", "Apple TV 4K gen1 64GB", 1500, "U"),
 ("482372280", "APPLE TV 4K 3 GENERASJON A2843 128 GB (WiFi+Ethernet)", 3099, "WE"),
 ("482369834", "Apple TV 3.gen modell A1427", 250, "U"),
 ("482379052", "Apple TV 4K (3rd gen) Wi-Fi + Ethernet [128 GB]", 2500, "WE"),
 ("482270854", "Apple TV 4K 32GB A1842 - Komplett i eske!", 1850, "U"),
 ("482325091", "Apple TV 4K 64GB med Ethernet", 2699, "?"),
 ("479718774", "APPLE TV 4K 3 GENERASJON A2737 64 GB", 2899, "W3"),
 ("482260951", "APPLE TV 4K 32GB A1842 PENT BRUKT.", 1999, "U"),
 ("482267612", "Veggfeste for Apple TV 4K 3. gen.", 99, "I"),
 ("374829816", "Holder Apple TV 4k 2022", 200, "I"),
 ("477521090", "Apple TV 4K med HDMI kabel (Gratis frakt)", 2000, "?"),
 ("482194653", "Apple TV 4K 3. generasjon – med fjernkontroll og original eske", 2000, "W3"),
 ("482145946", "Apple TV 4K 3.gen 64GB A2737 - Komplett boks.", 2500, "W3"),
 ("482142736", "STORT FLYTTESALG – MØBLER, ELEKTRONIKK OG PREMIUMUTSTYR", 123, "I"),
 ("482042753", "APPLE TV 4K 64GB A1842 PENT BRUKT", 2249, "U"),
]

CODES = ["W4", "WE", "W3", "W2", "U"]  # i samme rekkefølge som modellene i katalogen


def run_once(entry: dict) -> dict:
    names = list(entry["models"])
    code = {**dict(zip(names, CODES)), classify.IRRELEVANT: "I", classify.UNKNOWN: "?"}
    got = {}
    for i in range(0, len(ADS), classify.BATCH):
        batch = ADS[i:i + classify.BATCH]
        data = "\n".join(json.dumps({"item_id": a, "title": t, "price": p, "seller": "privat"}, ensure_ascii=False)
                         for a, t, p, _ in batch)
        answer = openai_client.respond_json(classify._instructions("apple tv 4k", entry), data, "finn_classification",
                                            classify._schema([b[0] for b in batch], names))
        got.update({a["item_id"]: (code[a["model"]], a["reason"]) for a in answer["ads"]})
    return got


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=int, default=1, help="antall runder (en annonse er riktig bare hvis alle rundene er riktige)")
    args = p.parse_args()
    entry = json.loads((ROOT / "finn.example.json").read_text(encoding="utf-8"))["89786112"]
    runs = [run_once(entry) for _ in range(args.runs)]
    ok = 0
    for item_id, title, _, expected in ADS:
        answers = [r.get(item_id, ("-", "")) for r in runs]
        if all(a[0] == expected for a in answers):
            ok += 1
        else:
            print(f"FEIL {title[:55]:55} fasit {expected:2}  fikk {'/'.join(a[0] for a in answers)} | {answers[0][1]}")
    print(f"\n{ok} av {len(ADS)} riktige i {args.runs} runde(r)")
    print("Fordeling (første runde):", dict(Counter(v[0] for v in runs[0].values())))


if __name__ == "__main__":
    main()
