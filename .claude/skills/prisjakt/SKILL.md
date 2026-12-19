---
name: prisjakt
description: Slå opp laveste Prisjakt-pris for ny modell av Philips-produktene i Pricewatch og lagre den i appen på Home Assistant. Bruk når brukeren vil oppdatere, hente eller legge inn Prisjakt-priser, for én modell (f.eks. "AC0920/10R1") eller for alle produkter som ligger ute nå.
---

# Oppdater Prisjakt-priser

Prisjakt-prisen er laveste pris for en **ny** utgave av modellen. Philips-produktene i Pricewatch er
renoverte (`R1` på slutten av modellnummeret), og Prisjakt kjenner dem bare uten `R1`.
Lagring skjer i appen på HA (`local_pricewatch`), som lagrer prisen og lager rapporten på nytt.

## 1. Finn modellene

- Har brukeren oppgitt modellnummer, bruk dem (store bokstaver, som i rapporten, f.eks. `AC0920/10R1`).
- Ellers: hent produktene fra appen og ta dem som ligger ute nå (`state == "a"`):
  ```
  ha_manage_app(slug="local_pricewatch", path="/products",
                python_transform='response = [p for p in response if p["state"] == "a"]')
  ```
  Hvert produkt har `model`, `name`, `price`, `prisjakt` (siste innlagte pris eller null) og `prisjakt_ts`.
  Hopp over produkter som fikk en Prisjakt-pris i dag, med mindre brukeren ber om noe annet.

## 2. Slå opp på Prisjakt (innebygd nettleser)

For hver modell, med `base` = modellnummeret uten `R` + sifre på slutten (`AC0920/10R1` → `AC0920/10`):

1. Åpne `https://www.prisjakt.no/search?search=<base, URL-kodet>`. Velg **Kun nødvendige** hvis det kommer
   en dialog om informasjonskapsler.
2. Finn produktlenkene med `javascript_tool`:
   ```js
   [...document.querySelectorAll('main a[href*="/product.php?p="]')].map(a => ({
     name: a.innerText.replace(/\s+/g, ' ').trim(), url: new URL(a.getAttribute('href'), location.href).href }))
     .filter(x => x.name)
   ```
   Velg treffet der navnet inneholder `base` (uten forskjell på store og små bokstaver, f.eks. «Ac4221/11»).
   Nabomodeller som `AC4220/12` for `AC4221/11` er **ikke** treff.
   Har ingen navn hele `base`, men et navn slutter på første del (før `/`, f.eks. «… AC0951» for
   `AC0951/13`): åpne produktsiden og godta treffet bare hvis sideteksten inneholder `base`
   (`document.body.innerText.toUpperCase().includes(base)`, typisk i butikktilbudene). Si i tabellen at
   treffet er bekreftet slik. Ellers: noter «ikke funnet» og gå videre.
3. Åpne produktsiden og les prisen fra sidetittelen, som er `«<navn> - fra 1 779 kr»`:
   ```js
   document.title.match(/fra ([\d\s\u00a0]+(?:,\d+)?) kr/)?.[1]
   ```
   Bruk **ikke** prisen fra søkesiden: «+2 butikker fra 648 kr» der kan være renoverte eller brukte tilbud.

## 3. Bekreft med brukeren

Vis en tabell før du lagrer: modell, produktnavn på Prisjakt, ny pris, forrige innlagte pris (`prisjakt`),
og Philips-prisen (`price`). Ta med modeller som ikke ble funnet. Spør om prisene skal lagres. Lagring
endrer databasen i appen på brukerens HA, så den skal godkjennes først.

## 4. Lagre

For hver godkjent pris:
```
ha_manage_app(slug="local_pricewatch", path="/prisjakt", method="POST",
              body={"model": "AC0920/10R1", "price": 1779, "name": "Philips PureProtect Mini 900 Series AC0920/10"})
```
Svaret er `{"model", "ts", "price"}`. HTTP 400 betyr ugyldig pris eller ukjent modell (feilteksten står i
`response.error`). Et feilinnlegg slettes med `body={"model": ..., "delete": <ts>}`.

Til slutt: sjekk med `path="/products"` at `prisjakt` er oppdatert, og rapporter hva som ble lagret.

## Lokalt (uten HA)

Mot den lokale databasen i `data/` brukes CLI-en i stedet for steg 4:
```
python pricewatch/app/pricewatch.py prisjakt AC0920/10R1 1779 --navn "Philips PureProtect Mini 900 Series AC0920/10"
```
Den lokale databasen er en annen enn den i HA.
