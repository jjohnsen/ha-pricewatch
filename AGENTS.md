# AGENTS.md: Pricewatch

Henter prishistorikk fra en changedetection.io-instans, trekker ut produkter og priser fra
Philips-kategorisider og viser dem som sorterbare tabeller per kategori. Kjøres som CLI
eller som Home Assistant-app ("app" er HAs nye navn på add-on).

Brukeren skriver norsk. Svar og skriv brukertekster (UI, docs) på norsk bokmål.

## Struktur

```
repository.yaml                 HA app-repository (bare name)
pricewatch/                     HA-appen (Docker build context)
  config.yaml                   app-manifest: ingress, options/schema
  Dockerfile                    FROM ghcr.io/home-assistant/base-python:3.14-alpine3.24
  DOCS.md, README.md            vises i HA
  icon.png                      appikon i HA, 128x128 (kilde: docs/icon.svg)
  translations/{en,nb}.yaml     navn/beskrivelse for innstillingene
  app/pricewatch.py             CLI (argparse); selve logikken ligger i modulene under
  app/config.py                 leser .env, data_dir()
  app/store.py                  SQLite: skjema, migreringer (PRAGMA user_version), db()
  app/changedetection.py        API (api_get), parsing av Philips-snapshots, sync
  app/prisjakt.py               Prisjakt-priser lagt inn for hånd
  app/report.py                 build_report_data, write_report
  app/finn.py                   FINN-søkevarsler: parser og lagring
  app/classify.py               klassifisering av FINN-annonser mot katalogen (finn.json)
  app/openai_client.py          OpenAI Responses API med strict JSON-skjema (urllib)
  app/finn_mail.py              henter FINN-varsler fra Cloudflare-Workeren
  app/images.py                 bildeproxy for FINN-annonser (cache i /data/images)
  app/finn_status.py            status per FINN-annonse: sjekk mot finn.no eller satt for hånd
  app/report_template.html      rapporten; data injiseres i /*__DATA__*/null
  app/server.py                 app-server: sync-løkke + HTTP for Ingress
cloudflare/email-worker/        Worker som tar imot FINN-varsler (Email Routing -> KV)
tests/                          unittest: python -m unittest discover -s tests
finn.example.json               eksempel på katalog for FINN-klassifisering (lokalt: data/finn.json)
.env / .env.example             nøkler for lokal CLI (.env er gitignored)
.mcp.json                       ha-mcp-URL (hemmelig, gitignored)
.claude/skills/prisjakt/         skill: slå opp og lagre laveste Prisjakt-pris
data/pricewatch.sqlite          lokal database (gitignored)
report.html                     generert rapport (gitignored)
```

## Kommandoer (fra rotmappen)

```powershell
python pricewatch/app/pricewatch.py list
python pricewatch/app/pricewatch.py snapshot <uuid> [timestamp]
python pricewatch/app/pricewatch.py sync --tag Philips       # inkrementell, bare nye snapshots
python pricewatch/app/pricewatch.py report --tag Philips     # -> report.html
python pricewatch/app/pricewatch.py history --tag Philips --changes --csv x.csv   # fra databasen
python pricewatch/app/pricewatch.py prisjakt AC4221/11R1 5307    # laveste Prisjakt-pris (uten pris: vis)
python pricewatch/app/pricewatch.py finn import data/finn-mails/*.json   # FINN-varsler (.eml, .json, .txt)
python pricewatch/app/pricewatch.py finn fetch                    # hent varsler fra Cloudflare-Workeren
python pricewatch/app/pricewatch.py finn list                     # søk, katalog og annonser som venter
python pricewatch/app/pricewatch.py finn classify [--all]         # klassifiser med OpenAI
python tests/eval_apple_tv.py [--runs 2]                         # 63 ekte Apple TV-titler mot fasit (OpenAI)
```

Sett `PYTHONIOENCODING=utf-8` i Git Bash, ellers blir æøå feil i konsollen.

Test app-serveren lokalt uten Home Assistant:
```bash
PRICEWATCH_OPTIONS=<mappe>/options.json PRICEWATCH_DATA=<mappe> PRICEWATCH_PORT=18099 \
  python -u pricewatch/app/server.py
```
`options.json` har samme nøkler som `config.yaml` (`base_url`, `api_key`, `cf_access_client_id`,
`cf_access_client_secret`, `tag`, `interval_minutes`, `openai_api_key`, `openai_model`, `finn_mail_url`, `finn_mail_key`). Når `PRICEWATCH_OPTIONS` er satt, slipper
serveren alle til. I HA godtar den bare Ingress-proxyen (172.30.32.2). Endepunkter: `GET /`,
`GET status`, `GET products`, `POST sync`, `POST prisjakt`, `POST classify`, `POST finn` (varsler inn), `POST images` (bildeadresser for annonser uten bilde), `GET img/<id>` (bildeproxy), `POST check/<id>` (sjekk annonsen på finn.no), `POST ad/<id>` (`{status}` for hånd), alle relative fordi Ingress legger på et prefiks.

## Konfigurasjon

| Env (CLI) | App-option | Merknad |
|---|---|---|
| `CD_BASE_URL` | `base_url` | standard `https://changedetection.jjohnsen.no` |
| `CD_API_KEY` | `api_key` | changedetection → Settings → API (header `x-api-key`) |
| `CF_ACCESS_CLIENT_ID` / `_SECRET` | `cf_access_client_*` | valgfritt, må settes sammen |
| `PRICEWATCH_DATA` | (alltid `/data`) | standard `./data` |
| `OPENAI_API_KEY` | `openai_api_key` | valgfritt; uten nøkkel klassifiseres ingenting. Restricted-nøkkel med bare Responses: Write |
| `OPENAI_MODEL` | `openai_model` | standard `gpt-6-luna` |
| `FINN_MAIL_URL` / `FINN_MAIL_KEY` | `finn_mail_url` / `finn_mail_key` | valgfritt, må settes sammen; uten dem hentes ingen FINN-varsler |
| `PRICEWATCH_FINN_CONFIG` | (alltid `/config/finn.json`) | katalogen; standard `<data>/finn.json`. I HA: Samba-share `app_configs` |

`.env` finnes i gjeldende mappe eller en mappe over skriptet. Ikke skriv ut eller logg verdiene.

## Domeneregler (bevisste valg, ikke endre uten å spørre)

- **Cloudflare Access**, ikke WAF. Service token krever en policy med action **Service Auth**
  (ikke Allow). En 302 til `*.cloudflareaccess.com` betyr at tokenet ble avvist; `api_get` gir da en tydelig feil.
- **Snapshot-format** (Philips): blokker av `navn`, `modellnr` (`^[A-Z]{2,4}\d{3,5}/\d{2}[A-Z0-9]*$`),
  `Foreslått utsalgspris <x> kr`, `<pris> kr`. Eldre snapshots har `kr` foran tallet og støylinjer
  (`4.4 av 5 stjerner…`, `(249)`, `Renovert`, `Sammenlign`) som filtreres bort av `_NOT_NAME`.
- **Gyldig observasjon = både pris OG foreslått utsalgspris.** Mangler én av dem, har siden vist
  feil. Observasjonen blir da state `u` («uten gyldig pris»). Produkter som aldri har vært gyldige utelates.
  Regelen brukes ved rapportering (`build_report_data`) og i `history`; databasen lagrer rådata.
- **Tilgjengelighet per snapshot:** `a` = med gyldig pris, `u` = uten gyldig pris, `x` = ikke på
  siden. Snapshots med 0 produkter (feilside/meny) ignoreres helt, **unntatt** når de inneholder
  «Beklager, vi fant ingen resultater»: da er kategorien tom, og alle produktene blir `x`. Lagres som `hits_total = 0` i
  `snapshots`. Krever `.no-results .sorry` i filteret til Philips-gruppen i changedetection, ellers lages det ikke noe
  snapshot av en tom side (changedetection melder bare «no filters were found»).
- **«Salgspris»** (kolonnen) = Philips' *Foreslått utsalgspris* (veiledende) ved siste pris.
- **Sidegrense:** hver watch følger bare `currentPage=0`, maks 12 produkter. «Ikke på siden» kan
  bety side 2. Kjent begrensning; løsningen er flere watches i samme gruppe.
- **Prisjakt-priser** (laveste pris for *ny* modell, lagt inn for hånd) lagres som `observations`-rader med
  `watch_uuid = 'prisjakt'` (`REF_SOURCE`), `price` = Prisjakt-pris, `list_price` = null. Den uuid-en finnes aldri
  i `watches`, så sync og kategoriene ser dem ikke. Bare `add_ref_price`/`delete_ref_price` skriver dem, og
  modellen må finnes hos en ekte watch. Prisjakt kjenner ikke `R1`-modellene: søk på modellnummeret uten `R1`.
  Prisene i HA ligger i appens database, ikke i lokal `data/`.
  Skillen `.claude/skills/prisjakt` slår opp prisene i nettleseren og lagrer dem via `POST prisjakt` i HA.
- **FINN-varsler inn:** Gmail-filter -> Email Routing på `jjohnsen.no` -> Workeren `pricewatch-finn-mail` -> KV (rå e-post,
  30 dager). `finn_mail.py` henter hvert 15. minutt og ved `POST sync`, og sletter e-posten fra KV når varselet er lagret.
  `message_id` i `snapshots` hindrer at et varsel lagres to ganger. E-poster som ikke kan leses, blir liggende og prøves
  igjen. Bare appen i HA sletter; lokal server og `finn fetch` leser uten å slette. Workeren har bare hashen av nøkkelen
  (`KEY_SHA256`), ikke nøkkelen. Mottakeradressen står bare i `.env`; ikke skriv den i repoet. DNS for
  `acdc.jjohnsen.no` hører til noe annet og skal ikke røres.
- Gruppetilhørighet (`watches.tags`) oppdateres for alle kjente watches ved hver sync, så watches
  som er fjernet fra gruppen forsvinner fra rapporten.

## Rapporten

Én HTML-fil uten eksterne avhengigheter. Sorterbare tabeller per kategori; bryteren «Tilgjengelige»
(bare produkter som ligger ute nå) er på som standard. Søk, bryter, kategoripiller og «Oppdater nå» står på
én linje; pillene kan sveipes/dras sidelengs. Første trykk på «Oppdater nå» viser siste henting i en boble,
trykk nummer to (innen 6 s) starter sync. Modellnummeret lenker til Google-søk
(`"<modell>"`). Ved siden av står en pill med alderen («3 dager», «2 uker»): tiden siden produktet sist ble
tilgjengelig med gyldig pris. Prisendringer nullstiller den ikke, og den vises bare for produkter som ligger ute nå. Når du holder musen over en rad (bare med mus), vises en graf (pris, stiplet veil. pris,
tilgjengelighetsbånd) og de 8 siste endringene. Et klikk åpner produktvisningen (`#p/<kategori-uuid>|<modell>`)
med nøkkeltall, graf med krysshår (grå prikket linje over hull i prisen) og alle endringer (uten state `u`; like påfølgende rader slås sammen), og en tilbakeknapp (også Esc og nettleserens tilbake).
Under 600px vises en kompakt liste (rabatt, navn på én linje, pris og veil. pris) i stedet for tabellen,
og søk/filter/sortering ligger bak søkeknappen. «Oppdater nå» vises bare når siden serveres over http (av appen). Designet etterligner HA (ha-card, data-tabell, ha-switch, MDI-ikoner) og
bruker HAs CSS-variabler. `syncTheme()` kopierer temaet fra foreldrevinduet når siden kjører i Ingress-iframen.
Utenfor HA brukes HAs standardfarger med lys og mørk modus etter systemet. Pass på at config.yaml lagres uten BOM
(PowerShell 5.1 `Set-Content -Encoding utf8` legger til BOM).

FINN-søk (`kind: "finn"` i dataene) vises etter Philips-kategoriene, uansett tag, med én rad per modell: antall
annonser, pris i nyeste annonse, median, lav og høy. En pill bak modellnavnet viser tiden siden
nyeste annonse (sist sett). Alderen vises likt for Philips og FINN (`fmtAge`): dager under 14 dager, så uker, måneder
(fra 30 dager) og år. På brede skjermer (Philips fra 1160 px, FINN fra 900 px) står den i en egen sorterbar kolonne
(«Alder» / «Sist sett») i stedet for pillen. `irrelevant` skjules; «Ukjent modell» og «Ikke
klassifisert» ligger alltid nederst. Søk uten katalog (bevisst: «Lenovo, Stasjonær PC») klassifiseres ikke og vises som
én rad, «Alle annonser». Gyldig = pris ≥ `min_price` i katalogen (standard 10). «Tilgjengelige» gjelder
ikke FINN. Produktvisningen (`#p/finn:<id>|<modell>`) har prikkgraf (én prikk per annonse, farget etter status:
aktiv, reservert, solgt, inaktiv, fjernet eller ikke sjekket, samme farger (`--st-*`) som pillene i listen; stiplet median siste 30 dager; klikk på en prikk går til
annonsen i listen og setter `#p/finn:<id>|<modell>/ad-<annonse-ID>`) og annonseliste med bilde, lenke til finn.no, selger, sted, dato og AI-ens begrunnelse. Bildene lastes av
appen via `img/<annonse-ID>` (`images.py`): første gang hentes bildet fra `images.finncdn.no` (bare adressen som er
lagret for annonsen) og lagres i `/data/images/<ID>.jpg`. Åpnes rapporten som fil, lastes bildene rett fra FINN.

Hver annonse har knappen «Sjekk» og en statusvelger (bare når siden serveres av appen). «Sjekk» (`POST check/<id>`) henter
annonsesiden fra finn.no og leser `window.__staticRouterHydrationData` (`finn_status.py`): `itemData.disposed` = solgt,
`itemData.meta.isInactive` = inaktiv, «(Reservert)» i tittelen = reservert, 404 = fjernet, ellers aktiv. Samtidig lagres
gjeldende pris, tilstand, beskrivelse, sted, frakt og sist endret (vises under annonsen). Velgeren (`POST ad/<id>`) setter
status for hånd. Siste handling gjelder. Lagres i tabellen `finn_ads` (migrering 2). Statusen påvirker ikke statistikken ennå.

Etter endringer i malen: kjør `report` og ta et skjermbilde med headless Edge
(`msedge --headless=new --screenshot=... --window-size=1300,1500 file:///...`) og se på det. Headless Edge har
en minste vindusbredde på rundt 500 px: test mobil (375 px) med rapporten i en `<iframe width="375">`.

## Home Assistant

- HA: `http://pve-ha.local:8123` (192.168.1.76). Appen er installert som `local_pricewatch`.
- **Deploy av endringer:** Samba share-appen (`core_samba`, boot manual) må kjøre. Kopier med
  `robocopy C:\repos\pricewatch\pricewatch \\192.168.1.76\local_apps\pricewatch /E /XD __pycache__ data`
  (exit code 1 = filer kopiert). Deretter `ha_manage_app(action="check_updates")`, og enten
  `action="update"` (hvis `version` i config.yaml er økt) eller `action="rebuild"` + `restart`.
  Samba-brukeren står i appens options; ikke gjenta passordet i docs.
- Ingress kan testes uten nettleser: `ha_manage_app(slug="local_pricewatch", path="/status")`.
- Loggen i appen bruker UTC.
- ha-mcp (v9.5.0) er konfigurert i `.mcp.json` og godkjent i `.claude/settings.local.json`.
  Relevante verktøy: `ha_get_app`, `ha_manage_app`, `ha_get_logs`. ha-mcp kan **ikke** skrive filer til `/addons`.
- HA-docs ligger nå på `contributors.home-assistant.io/apps/...`. `build.yaml` er utgått;
  `BUILD_FROM` sendes ikke lenger av Supervisor (fast `FROM` i Dockerfile).

## Arbeidsregler

- I appen: bare standardbiblioteket. Et bibliotek kan tas inn når det erstatter mye kode som er vanskelig
  å få riktig, og bare etter at brukeren har godkjent det. Utviklingsverktøy (f.eks. `pytest`, `ruff`) er
  greit, så lenge de ikke havner i Docker-bildet.
- `ha_get_app(slug="local_pricewatch")` skriver ut appens options med alle nøklene i klartekst. Ikke bruk den; versjonen
  står i `check_updates` og `config.yaml`, og tilstanden i `GET status`.
- Hemmeligheter (`.env`, `.mcp.json`, options) skal aldri committes, skrives ut eller legges i docs.
- Commit bare når brukeren ber om det. Commit-meldinger på norsk.
- Installasjon av apper eller endringer på brukerens HA krever brukerens godkjenning først.
