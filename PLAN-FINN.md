# Plan: FINN-søkevarsler i Pricewatch

Endret 2026-12-21: fase 5 og 7 er løst enklere enn beskrevet under. Workeren lagrer e-posten rått i KV, og appen
henter den over HTTPS (`finn_mail.py`). Det er ingen kø, og `cf_*`/`mail_interval_minutes` er erstattet av
`finn_mail_url` og `finn_mail_key`. Avsnittene om kø-polleren er utgått. Fase 4 og 6 er deployet.

Status (2026-12-20): planen er godkjent. Fase 1–3 er ferdige og committet: migreringen,
parseren (`pricewatch/app/finn.py`), lagringen og CLI-en `finn import`/`finn list`. Testene ligger i
`tests/` (`python -m unittest discover -s tests`). Migreringen er deployet til HA i v1.4.1. Fire ekte varsler
fra Gmail er importert i en kopi av databasen. Hovedprisen per modell er siste pris.
Endret 2026-12-20: klassifiseringen er forenklet (bare `uklassifisert` klassifiseres, ny klassifisering av
historikken startes for hånd) og kommer før kø-polleren. Fase 4 (klassifisering) er ferdig og testet lokalt
mot OpenAI med de fire ekte varslene (`data/finn-mails/`, gitignored), men ikke deployet. Modell: `gpt-6-luna`.
Apple TV-katalogen (`finn.example.json`) har fire klasser: 4. gen, 3. gen Wi-Fi + Ethernet (også 128 GB uten
generasjon), «Uønsket: Apple TV 4K 32/64 GB» og eldre modeller. AI-en gir en kort begrunnelse (`extra.reason`).
`tests/eval_apple_tv.py`: 63 av 63 riktige på ekte titler fra desember, uten bilder. Bilder brukes ikke foreløpig;
de løste bare noen få av annonsene som blir `ukjent`.
Fase 6 (rapport) er ferdig og sjekket med skjermbilde (1300 og 375 px), men ikke deployet. Fase 5 tas etter fase 6.
Til fase 5 er på plass, mates appen for hånd: `POST finn` tar imot ett varsel eller en liste i kømeldingsformatet.
`data/finn-mails/desember.json` (gitignored) har varslene fra Gmail 26. nov.–20. des. med `message_id = gmail:<id>`.
Når fase 5 leser de samme mailene med ekte Message-ID, må disse radene slettes først, ellers blir de dobbelt.
Bygger på overleveringen «E-post inn til pricewatch (FINN-søkevarsler)». Flyten fra Gmail via Cloudflare
Email Routing og Worker til køen er uendret. Det som er nytt, er hvordan dataene lagres, klassifiseres og vises.

## Mål

Følge prisutviklingen for en bestemt modell (f.eks. Apple TV 4K 3. gen 128 GB) over tid, ut fra
FINN-annonsene som kommer i søkevarslene.

## Modell

| Pricewatch i dag | FINN |
|---|---|
| watch (kategori) | lagret søk. `uuid = finn:<search_id>`, `label` = søkenavnet |
| snapshot | én mail (ett varsel) |
| produkt (`model`) | modell fra katalogen til watchen, satt av AI ut fra annonseteksten |
| observasjon | én annonse i én mail |

Watchen identifiseres av `search_id` (`stored-id` i lenkene), ikke av tittelen. Da følger historikken med
hvis du gir søket nytt navn på FINN. `label` oppdateres fra siste mail.

En FINN-watch opprettes automatisk første gang det kommer en mail for søket.

## Databasen (versjon 0 → 1)

Skjemaet får versjonsnummer med `PRAGMA user_version`. `db()` kjører migreringene som mangler, i én
transaksjon per steg.

**`watches`**
- Ny kolonne `source text not null default 'changedetection'`. FINN-watcher har `source = 'finn'`.
- For FINN: `url` = `https://www.finn.no/search/savedsearch?alertId=<search_id>` (uten sporingsparametre),
  `tags` = `[]` og `last_checked` = tidspunktet for siste mail.

**`snapshots`**
- Nye kolonner `message_id text` (unik indeks; null for changedetection) og `hits_total integer`
  (N i «Du har N nye treff»). `n_products` = antall annonser i mailen.
- `ts` = `Date` i mailen, eller `received_at` hvis den mangler. Kolliderer `(watch_uuid, ts)` med en annen
  mail, legges det på ett sekund.
- Dette erstatter tabellen `mails` fra overleveringen. Det blir heller ingen `failed_mails`: mailer som
  ikke kan leses, logges med `message_id` og feilen (aldri teksten) og fjernes fra køen. Originalen ligger i Gmail.

**`observations`** (bygges på nytt, siden SQLite ikke kan endre en primærnøkkel)
```sql
create table observations (
    watch_uuid text, ts integer, model text, name text, price real, list_price real,
    item_id text not null default '',   -- FINN-ID; '' for Philips og Prisjakt
    title text,                         -- annonseteksten slik den står (uten «(Reservert) »)
    image_url text,
    extra text,                         -- JSON: seller, location, reserved
    primary key (watch_uuid, ts, model, item_id)
);
```
- Eksisterende rader kopieres med `item_id = ''`.
- For FINN: `model` = navnet på modellen i katalogen, eller `ukjent`, `irrelevant` eller `uklassifisert`.
  `name` = `model`. `list_price` = null.
- Annonselenken lagres ikke. Den lages som `https://www.finn.no/<item_id>`.
- Prisen lagres ved hver avlesning, som for Philips. Det blir ingen egen prishistorikk-tabell.

**Kode som må endres samtidig**
- `insert ... values (?, ?, ?)` uten kolonnenavn i `sync()` og `add_ref_price()` og `select * from watches` i
  `build_report_data()` går i stykker når kolonner legges til. Alle får kolonnenavn.
- `sync()` setter tags for alle watches. Den skal bare røre `source = 'changedetection'`.
- `add_ref_price()` skal bare godta modeller fra changedetection-watcher.

**Kontroll:** Rapportdataene for Philips (`build_report_data`) skal være identiske før og etter migreringen
på en kopi av `data/pricewatch.sqlite`.

## Klassifisering med AI

Hver FINN-watch kan ha en katalog med modeller. AI-en (OpenAI, structured outputs med JSON-skjema) velger
modell for hver annonse. Den kan bare svare med en modell fra katalogen, `ukjent` eller `irrelevant`, fordi
feltet er en `enum` i skjemaet. Da blir navnene stabile og tidsserien henger sammen.

**Katalogen** ligger i `finn.json` i appens konfigurasjonsmappe (`addon_config`, `/config` i containeren).
Du kan redigere den via Samba. Lokalt: `PRICEWATCH_FINN_CONFIG` eller `data/finn.json`.
```json
{
  "22222222": {
    "description": "Apple TV-bokser. Ikke HomePod, receivere eller TV-er.",
    "min_price": 50,
    "models": {
      "Apple TV 4K 4. gen": "2026. Selgerne skriver «4. gen» eller «nyeste generasjon».",
      "Apple TV 4K 3. gen 128 GB": "A2843, Wi-Fi + Ethernet, 2022",
      "Apple TV 4K 3. gen 64 GB": "A2737, bare Wi-Fi, 2022",
      "Apple TV 4K 2. gen": "A2169, 2021, 32/64 GB",
      "Apple TV 4K 1. gen": "A1842, 2017, 32/64 GB",
      "Apple TV HD": "A1625, 2015, uten 4K"
    }
  }
}
```
Nøkkelen er `search_id` eller søkenavnet slik det står i mailen. `search_id` vises i rapporten og i `GET status`.

**Slik kjøres klassifiseringen**
- Lagring avhenger aldri av AI. En mail lagres med `model = 'uklassifisert'` og fjernes fra køen. Deretter
  kjører en egen runde.
- Runden finner bare annonser som er `uklassifisert`, og sender ett kall per 30 annonser per watch
  (FINN-ID, tittel, pris, privat eller forhandler). Resultatet skrives til alle observasjonene for annonsen.
- Samme annonse med samme tittel i en ny mail får modellen den allerede har. Da trengs ikke noe nytt kall.
- Endrer du katalogen, gjelder den nye katalogen bare nye annonser. Historikken klassifiseres på nytt når du
  ber om det: `finn classify --all` lokalt eller `POST classify` med `{"all": true}` i appen. Da settes
  annonsene for watchen tilbake til `uklassifisert` og går gjennom runden. Det er ingen sjekksum av katalogen
  og ingen grense per runde: noen hundre korte titler koster lite.
- AI-en svarer bare med modell, ikke hvor sikker den er. `ukjent` betyr usikker.
- Watcher uten katalog blir ikke klassifisert. Annonsene vises samlet som «Alle annonser».
- Feiler OpenAI, logges feilen, og annonsene står som `uklassifisert` til neste runde.
- Bare tittel, pris og selgertype sendes til OpenAI. Hilsenen og lenkene kommer aldri så langt, siden
  parseren ikke tar vare på dem.
- CLI: `finn classify [--watch <id>] [--all]`.

## Rapporten for FINN-watcher

- FINN-watchene vises som egne kategorier uansett `tag`. Tag-filteret gjelder bare changedetection-watcher.
- **Gyldig observasjon:** har pris og `price >= min_price` (standard 10). Regelen om både pris og
  foreslått utsalgspris gjelder ikke FINN.
- Det blir ingen tidslinje med `a/u/x`, siden et varsel bare viser nye annonser.
- **Én rad per modell:** antall annonser, siste pris (prisen i den nyeste gyldige observasjonen), laveste og
  høyeste, og første og siste gang modellen er sett. `irrelevant` skjules. `ukjent` og `uklassifisert` vises som egne rader
  nederst, så du ser hva katalogen mangler.
- **Produktvisningen:** graf med én prikk per annonse og løpende median, og en liste med bilde, tittel,
  pris, selger, sted, dato og lenke til annonsen på finn.no.
- Bildene lastes av nettleseren din fra `images.finncdn.no` når du ser på rapporten. Appen laster ikke ned noe.
  Hvis HA åpnes over https (f.eks. utenfra), blokkeres `http://`-bilder. Derfor må https på
  `images.finncdn.no` bekreftes (se åpne spørsmål).
- Prisene er prisantydninger i nye annonser, ikke salgspriser. Det skal stå i rapporten.

## Nye innstillinger i appen

| Nøkkel | Type | Merknad |
|---|---|---|
| `cf_account_id` | `str?` | |
| `cf_queue_id` | `str?` | ID, ikke navnet |
| `cf_api_token` | `password?` | Queues Edit |
| `mail_interval_minutes` | `int(1,1440)` | standard 5 |
| `openai_api_key` | `password?` | uten nøkkel: ingen klassifisering |
| `openai_model` | `str?` | standard bestemmes i fase 4 |

Alle er valgfrie. `openai_*` kommer i fase 4 og `cf_*`/`mail_interval_minutes` i fase 5.
Køen polles bare når de tre `cf_*`-feltene er satt. Uten dem fungerer appen som i dag.
I tillegg kommer `map: addon_config` i `config.yaml` for katalogfilen. Navn og beskrivelser legges inn i
`translations/{en,nb}.yaml`.

## Kø-polleren

Egen tråd i `server.py` med egen SQLite-tilkobling (`timeout=30`). Den bruker ikke den globale låsen.

1. Pull med `batch_size` 10 og `visibility_timeout_ms` 120000. Gjentas til køen er tom.
2. `body`: `CF-Content-Type` = `text` leses med `json.loads`, og `json` dekodes fra base64 først.
   Ukjent format logges og fjernes fra køen.
3. Avsender er ikke `agent@finn.no`, eller emnet starter ikke med `Nye annonser:`: logges og fjernes fra køen.
4. `message_id` finnes allerede i `snapshots`: fjernes fra køen.
5. Parserfeil logges med `message_id` og feilen, og meldingen fjernes fra køen.
6. Databasen er låst: meldingen sendes tilbake til køen (`retries`, `delay_seconds` 300).
7. Nettverksfeil logges, og neste forsøk er ved neste intervall. Tokenet logges aldri.
8. Etter en runde med nye data kjører klassifiseringen, og rapporten skrives på nytt (under låsen).

## Filer

- `pricewatch/app/finn.py`: parser (ren funksjon) og lagring.
- `pricewatch/app/classify.py`: katalog og klassifiseringsrunde.
- `pricewatch/app/cfqueue.py`: pull og ack. HTTP-funksjonen kan byttes ut, så testene bruker en mock.
- `pricewatch/app/openai_client.py`: kall med JSON-skjema via `urllib`. Kan også byttes ut i tester.
- `pricewatch/app/store.py`: migrering. `changedetection.py` og `prisjakt.py`: endringene over.
- `pricewatch/app/report.py`: FINN i `build_report_data`.
- `pricewatch/app/pricewatch.py`: CLI `finn import <fil>` (les en kømelding eller tekstdel uten kø) og
  `finn classify`.
- `pricewatch/app/report_template.html`: visning av FINN-kategorier.
- `tests/`: `unittest` og fixtures fra overleveringen (avsnitt 7).
- `cloudflare/email-worker/`: Workeren (TypeScript, `postal-mime`, wrangler).

## Faser

1. **Migrering** og endringene i eksisterende SQL. Test fra en v0-database, og sammenlign Philips-dataene
   før og etter på en kopi av den lokale databasen.
2. **Parser** og enhetstester (7.1, 7.2, 7.3 og kanttilfellene).
3. **Lagring**: watchen opprettes automatisk, snapshot og observasjoner lagres i én transaksjon, og samme
   mail lagres ikke to ganger. Legger også til CLI `finn import`.
4. **Klassifisering**, katalogfil, CLI `finn classify`, `POST classify` og innstillingene `openai_*`.
   Testes mot en mock av OpenAI og deretter mot OpenAI med de fire ekte varslene. Modell og API sjekkes mot
   OpenAI-dokumentasjonen. Arven i `store_alert` forenkles (bare modellen, ikke `cat`/`conf`).
5. **Kø-poller** og innstillingene `cf_*`/`mail_interval_minutes`. Testes mot mock.
6. **Rapport** for FINN. Sjekkes med skjermbilde (1300px og 375px).
7. **Worker** og lokal test med `wrangler dev` og en syntetisk `.eml` laget fra fixturene.
   `ALLOWED_GMAIL` og `CONFIRM_FORWARD_TO` settes som secrets, ikke i `wrangler.toml`, så e-postadressene
   ikke havner i repoet.
8. **Dokumentasjon**: README, `DOCS.md`, domeneregler i `AGENTS.md`, oversettelser og versjon 1.5.0.

Brukeren ser over planen etter hver fase. Deploy til HA skjer bare etter godkjenning, med backup først
(`ha_manage_backup`). Oppsettet av Cloudflare og Gmail gjør brukeren selv.

## Åpne spørsmål

1. **Workeren:** egen mappe her (`cloudflare/email-worker/`) med wrangler, eller eget repo og `cf`?
   Forslag: mappe her og wrangler.
2. **https på `images.finncdn.no`:** sjekker du det selv, eller kan jeg gjøre ett kall? Det trengs for
   bilder når HA åpnes over https.
3. **Gmail-videresendingen:** hvordan envelope-avsenderen og `X-Forwarded-For` ser ut, sjekkes på første
   ekte mail.
4. **Bilder på forhandlerannonser:** sjekkes på ekte data etter at vi er i gang.
5. **`map: addon_config`:** syntaksen sjekkes mot HA-dokumentasjonen i fase 4.
6. **IMAP i stedet for Worker og kø:** appen kan lese varslene fra Gmail med `imaplib` (egen Gmail-konto eller
   etikett og app-passord). Da forsvinner fase 7 og det meste av fase 5. Avgjøres før fase 5.

## Kjente begrensninger

- Mailen har bare tittelen, ikke beskrivelsen, og annonsesidene hentes ikke. Titler uten GB eller
  modellnummer blir `ukjent`.
- Prisene er prisantydninger. Vi vet ikke når eller til hvilken pris noe blir solgt.
- Mailene har maks 30 annonser. Resten finnes ikke i mailen.
- Søk med veldig blandet innhold (f.eks. «Lenovo, Stasjonær PC») passer dårlig med en fast katalog. En modus
  som henter ut egenskaper i stedet, er utenfor denne planen.
