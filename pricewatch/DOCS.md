# Pricewatch

Henter snapshots fra changedetection.io, trekker ut produkter og priser (Philips-kategorisider:
navn, modellnummer, foreslått utsalgspris og pris) og viser dem som sorterbare tabeller per
kategori under **Prisoversikt** i sidemenyen.

## Innstillinger

| Innstilling | Beskrivelse |
|---|---|
| `base_url` | Adressen til changedetection.io. Kjører den på samme nettverk som Home Assistant, kan du bruke den interne adressen (f.eks. `http://192.168.1.10:5000`) og droppe Cloudflare. |
| `api_key` | changedetection.io → Settings → API. |
| `cf_access_client_id`, `cf_access_client_secret` | Service token, bare hvis adressen går via Cloudflare Access. Access-applikasjonen må ha en policy med action **Service Auth** for tokenet. |
| `tag` | Gruppen med watches, navn eller UUID (f.eks. `Philips`). Tom = alle watches. |
| `interval_minutes` | Hvor ofte nye snapshots hentes (5–1440). |
| `openai_api_key`, `openai_model` | Klassifisering av FINN-annonser. Uten nøkkel klassifiseres ingenting. |
| `finn_mail_url`, `finn_mail_key` | Cloudflare-Workeren som tar imot FINN-varsler, og nøkkelen til den. Er begge satt, hentes nye varsler hvert 15. minutt og når du trykker **Oppdater nå**. |

## Bruk

- Hold musen over en rad for å se pris, foreslått utsalgspris og tilgjengelighet over tid.
- Klikk eller trykk på et produkt for å åpne produktsiden med graf og alle endringer. Pilen øverst går tilbake.
- **Tilgjengelige** viser bare produkter som ligger ute nå.
- Kategoripillene ligger på samme linje som søket. Sveip eller dra dem sidelengs for å se alle.
- På mobil vises en kompakt liste; trykk på søkeknappen for å vise søk, filter og sortering.
- Grafen viser en grå prikket linje der produktet ikke var tilgjengelig. Endringslisten skjuler oppføringer uten gyldig pris.
- **Prisjakt**: produktsiden har en boks for laveste pris på Prisjakt for en *ny* utgave av modellen.
  «Søk på Prisjakt» søker på modellnummeret uten `R1`. Skriv inn prisen og trykk **Lagre**; tidligere
  innlegg vises under og kan slettes med ×. Prisen vises også som oransje linje i grafen og som kolonne i tabellen.
- **Oppdater nå**: første trykk viser når det sist ble hentet, trykk igjen for å hente nye snapshots med en gang.
- En pris teller bare når både pris og foreslått utsalgspris står på siden.
- «Ikke på siden» kan også bety at produktet ligger på side 2 i kategorien: hver watch følger bare én side.

Data lagres i appens `/data`-mappe (`pricewatch.sqlite`) og tas med i Home Assistant-backup.
