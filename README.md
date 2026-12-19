# Pricewatch

Prishistorikk fra changedetection.io som sorterbare tabeller per kategori.

## Som Home Assistant-app

Mappen [`pricewatch/`](pricewatch/) er en Home Assistant-app (tidligere «add-on»).

- **Lokalt:** kopier mappen `pricewatch/` til `/addons/pricewatch` på Home Assistant (f.eks. via Samba- eller SSH-appen).
  Gå til **Innstillinger → Apper → Appbutikk**, velg ⋮ → **Se etter oppdateringer**, og installer «Pricewatch» under **Lokale apper**.
- **Fra git:** push repoet til en git-tjeneste Home Assistant når, og legg URL-en til under ⋮ → **Repositorier** i appbutikken.

Fyll inn innstillingene (se [`pricewatch/DOCS.md`](pricewatch/DOCS.md)), start appen og åpne **Prisoversikt** i sidemenyen.

## Som kommandolinjeverktøy

```powershell
copy .env.example .env      # fyll inn nøkler
python pricewatch/app/pricewatch.py sync --tag Philips
python pricewatch/app/pricewatch.py report --tag Philips
start report.html
```

Se `python pricewatch/app/pricewatch.py --help` for flere kommandoer.
