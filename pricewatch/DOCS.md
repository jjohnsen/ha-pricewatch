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

## Bruk

- Holdt musen over en rad viser pris, foreslått utsalgspris og tilgjengelighet over tid. Klikk for å feste.
- **Oppdater nå** henter nye snapshots med en gang.
- En pris teller bare når både pris og foreslått utsalgspris står på siden.
- «Ikke på siden» kan også bety at produktet ligger på side 2 i kategorien: hver watch følger bare én side.

Data lagres i appens `/data`-mappe (`pricewatch.sqlite`) og tas med i Home Assistant-backup.
