# Il Mondo che Funziona — sito

Sito del podcast "Il Mondo che Funziona": https://ilmondochefunziona.it

- `build.py` costruisce il sito (solo libreria standard di Python) dal feed RSS e dal materiale
  degli episodi già usciti.
- `.github/workflows/sito.yml` lo ricostruisce e lo pubblica in automatico.
- `static/` contiene stile, caratteri (Lora e IBM Plex Mono, licenza SIL Open Font License,
  testi in `static/fonts/`) e immagini; `contenuti/` i testi fissi.

Il sito non usa cookie, script o risorse di terze parti.
