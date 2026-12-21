# Handover: Pricewatch som Home Assistant-app

Sist oppdatert: 2026-12-21 (v1.9.3, tomme Philips-kategorier). Les [AGENTS.md](AGENTS.md) først for oppbygning og regler.

## Mål

Få Pricewatch-appen (`pricewatch/`) installert og kjørende på brukerens Home Assistant
(`http://pve-ha.local:8123`), med rapporten synlig under **Prisoversikt** i sidemenyen.

## Status

**Ferdig og verifisert på Home Assistant (2026-12-19)**
- Appen er installert som `local_pricewatch` (nå v1.9.3) og kjører. Bygget med
  `base-python:3.14-alpine3.24` gikk uten feil. boot: auto, ingress_panel: på (vises som **Prisoversikt**).
- Første sync fra HA: 397 snapshots i 3 kategorier, rapport med 107 produkter.
- Via Ingress-proxyen: `GET /` gir rapporten (med «Oppdater nå»), `GET status` gir OK, og `POST sync`
  gir 202 og fullført sync. IP-sjekken mot 172.30.32.2 stemmer.
- Options er satt fra `.env` (Cloudflare-adressen brukes; intern adresse er ikke vurdert ennå).
- Samba share (`core_samba`) ble startet for å kopiere koden. Den sto stoppet før (boot manual).
  Brukeren vil ha den på inntil videre (startet igjen 2026-12-20 etter at den var stoppet). Windows må være logget
  inn på sharen (`net use \\192.168.1.76\app_configs /user:homeassistant`, brukeren skriver passordet selv).
- v1.1.0: HA-native design. Rapporten leser temavariablene til HA fra
  foreldrevinduet (Ingress har samme opprinnelse) og følger lys/mørk modus og primærfarge. Elementene er
  bygget som ha-card, ha-data-table, søkefelt, ha-switch og chips, med MDI-ikoner. Verktøylinjen skjules under 870px,
  der HA viser sin egen. Testet med skjermbilde lokalt (lyst, og mørkt via en testside), og oppdatert på HA.
- v1.2.0: produktvisning og mobilvisning. Søk, «Tilgjengelige» og «Oppdater nå» på én linje (siste henting
  i tooltip), kategoristatus ved tittelen. Klikk på et produkt åpner `#p/<kategori>|<modell>` med nøkkeltall,
  graf med krysshår, alle endringer og tilbakeknapp. Under 600px: kompakt liste og filtre bak søkeknappen.
  Testet lokalt i nettleseren (1280px og 375px), deployet til HA og sjekket via Ingress (`GET /`, `status`).
- v1.3.0/1.3.1: endringslister skjuler oppføringer uten gyldig pris («Ikke på siden» vises), og
  like påfølgende rader slås sammen; grå prikket linje i grafen over hull i prisen;
  kategoripillene ligger i søkelinjen og kan sveipes/dras; «Oppdater nå» viser siste henting ved første
  trykk og henter ved andre. Testet lokalt (1280, 900 og 375px), deployet og sjekket via Ingress.
- v1.4.0: Prisjakt-priser lagt inn for hånd (`observations` med `watch_uuid='prisjakt'`). Produktsiden har
  boks med siste pris, sammenligning, historikk, prisfelt og sletting (`POST prisjakt`); oransje linje i grafen;
  kolonne «Prisjakt» i tabellen; CLI `prisjakt`. Testet lokalt på kopi av databasen (CLI, lagring, feil, sletting,
  1280px og 375px).
- v1.4.1 (2026-12-20): koden er delt i moduler (`config`, `store`, `changedetection`, `prisjakt`, `report`,
  `finn`), og databasen er migrert til versjon 1 for FINN (fase 1–3 i [PLAN-FINN.md](PLAN-FINN.md)). Deployet med
  app-backup først (`3cbd3820`, v1.4.0). Via Ingress: 107 produkter og de 5 Prisjakt-prisene er uendret, og sync er OK.
- v1.5.0 (2026-12-20): FINN fase 4 (klassifisering med OpenAI, se [PLAN-FINN.md](PLAN-FINN.md)) og `POST finn`.
  Deployet med app-backup først. Katalogen ligger i `app_configs/local_pricewatch/finn.json` (Samba). 23 varsler
  (26. nov.–20. des., 187 Apple TV-annonser + 14 Lenovo) er matet inn med `POST finn`. `openai_api_key` må settes
  i appens innstillinger før de klassifiseres. Nøkkelen er lagt inn, og alle 187 er klassifisert.
- v1.5.1: kortere kolonnenavn i oversikten (Modell, Pris, Salgspris, Høy, Lav).
- v1.6.0 (2026-12-20): FINN fase 6. FINN-søkene vises som egne kort med én rad per modell og en
  produktvisning med prikkgraf og annonseliste. Deployet med app-backup; sjekket via Ingress (`GET /`, `status`).
- v1.6.1: bildeproxy (`GET img/<id>`, cache i `/data/images`) og merknaden om prisantydninger fjernet.
  Sjekket via Ingress: `img/483091016` gir JPEG.
- v1.6.2/1.6.3: `POST images` fyller inn bildeadresser for annonser uten bilde (liste eller `{"urls": [...]}`).
  86 Apple TV-annonser fra 26. nov.–18. des. fikk bilde (hentet fra HTML-delen i Gmail).
- v1.7.0 (2026-12-20): «Sjekk»-knapp og statusvelger per FINN-annonse (`POST check/<id>`, `POST ad/<id>`, tabell
  `finn_ads`). Deployet uten backup (brukerens valg). Via Ingress: `check/482872266` ga «solgt» med pris og tilstand.
- Katalog (2026-12-20, `d460414`): Apple TV 4K (2. generasjon) er egen ønsket modell; den uønskede gruppen heter
  «Uønsket: 1. generasjon og eldre», og titler med bare 32/64 GB uten generasjon blir ukjent. Evalueringen: 63 av 63
  i 2 runder. Kopiert til `app_configs/local_pricewatch/finn.json` og klassifisert på nytt (`POST classify`
  `{"all": true}`, 187 annonser). Annonser per modell i rapporten: 2 4. gen, 8 3. gen Wi-Fi + Ethernet, 10 3. gen Wi-Fi, 3 2. gen, 15 uønsket, 12 ukjent.
- v1.8.0 (2026-12-21): pill med alder ved modellnummeret (tid siden produktet sist ble tilgjengelig med gyldig pris).
  Testet med skjermbilder lokalt (1300 og 375px), deployet uten backup og sjekket via Ingress (`GET /`, `status`).
- v1.8.1 (2026-12-21): alderen vises likt for Philips og FINN (uker først fra 14 dager), som egen sorterbar kolonne på
  brede skjermer og ellers som pill. Testet med skjermbilder lokalt og deployet uten backup. Samba share var stoppet
  og ble startet igjen.
- v1.8.2 (2026-12-21): prikkene i FINN-grafen er farget etter status, og et klikk går til annonsen i listen
  (`.../ad-<annonse-ID>`). Testet lokalt (1200 og 375px, og fargebytte via app-serveren), deployet uten backup og
  sjekket via Ingress (`GET /`, `status`).
- v1.9.1 (2026-12-21): statuspillene i annonselisten har samme farger som prikkene i FINN-grafen (`--st-*`).
  Testet med skjermbilder lokalt (lyst og mørkt), deployet uten backup og sjekket via Ingress (`GET /`, `status`).
- FINN-varselet for Apple TV fra 2026-12-21 er lagt inn (7 annonser, 194 totalt). Varslene for «Lenovo, Stasjonær PC»
  ble først holdt utenfor, men skal med fra og med 2026-12-21, uten klassifisering (brukerens valg).
- v1.9.0 (2026-12-21): FINN-varsler hentes automatisk fra en Cloudflare-Worker
  (`cloudflare/email-worker`, `finn_mail.py`, CLI `finn fetch`). Cloudflare er satt opp: Worker og KV
  `pricewatch-finn-mail`, Email Routing på `jjohnsen.no` og én regel til Workeren. Bekreftelsen fra Gmail kom fram.
  Testet lokalt mot den ekte Workeren på en kopi av databasen. Deployet uten backup (brukerens valg) og sjekket via
  Ingress (`GET status`, `GET products`). Innstillingene er satt, og hentingen virker: bekreftelsen fra
  Gmail ble hentet og slettet fra KV.
- v1.9.2 (2026-12-21, deployet uten backup): søk uten katalog vises som én vanlig rad, «Alle annonser», i stedet for «Ikke
  klassifisert». Gmail-filteret må utvides til å ta med Lenovo-varslene.
- v1.9.3 (2026-12-22, deployet uten backup): en tom Philips-kategori («Beklager, vi fant ingen resultater») gjør alle
  produktene utilgjengelige. Bakgrunn: espresso-kategorien har vært tom siden 17. desember, men EP2331/10R1 sto fortsatt
  som tilgjengelig. Testet lokalt med et simulert tomt snapshot. Filteret `.no-results .sorry` er lagt til i
  Philips-gruppen i changedetection. Første tomme snapshot kom 2026-12-22 kl. 00:09, og varselet ble sendt til HA.
- Appikon (2026-12-22): `pricewatch/icon.png` (kilde `docs/icon.svg`), kopiert til HA uten ny versjon.

**Ikke verifisert**
- Et ekte FINN-varsel gjennom videresendingen fra Gmail (bare bekreftelsen fra Gmail er mottatt).
- Visuell sjekk av panelet i HA-grensesnittet og HA-appen på mobil (tooltip, produktvisning og
  tilbakeknapp inne i Ingress-iframen).
- Norske menynavn i README («Innstillinger → Apper → Appbutikk») er gjettet.
- `watchdog` er av; vurder å slå den på.

**Git**
- Alt er committet: `a50ff47` (CLI), `10dfa9a` (HA-app), `3373702` (v1.1.0), `40a095b` (v1.2.0), v1.3.x, v1.4.x og FINN fase 1–3.
  Ingen remote.

## Neste steg

1. Sjekk at det første ekte FINN-varselet kommer inn av seg selv (rundt kl. 03.15): `GET status` og loggen.
2. Brukeren sjekker panelet i HA-grensesnittet, også på mobil.
3. Eventuelt: intern adresse til changedetection (slipper Cloudflare), watchdog.

## Mulige forbedringer (ikke bestilt)

- Sensorer i HA (f.eks. laveste pris per produkt) eller varsel når en pris går under en grense.
- Støtte for flere sider per kategori (watches for `currentPage=1…`).
- `ha_manage_backup` før større endringer på HA.
