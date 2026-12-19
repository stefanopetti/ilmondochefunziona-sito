#!/usr/bin/env python3
"""Costruisce il sito di "Il Mondo che Funziona".

Usa solo la libreria standard di Python. Legge:
  - il feed RSS del podcast (titoli, date, descrizioni, audio);
  - la cartella del repository privato, con:
      episodi.json              numero -> slug
      trascrizioni/<slug>.md    trascrizione integrale
      illustrazioni/<slug>.svg  disegno dell'episodio (facoltativo)
  - static/ e contenuti/ di questo repository.
Scrive il sito finito nella cartella indicata con --out.

Pubblica soltanto gli episodi presenti nel feed, cioè già usciti.

Uso:
  python3 build.py --feed https://anchor.fm/s/1164663bc/podcast/rss --privato privato --out _site
"""
import argparse
import datetime as dt
import email.utils
import html
import json
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

QUI = Path(__file__).resolve().parent
SITO = "https://ilmondochefunziona.it"
EMAIL = "ciao@ilmondochefunziona.it"
SPOTIFY = "https://open.spotify.com/show/40xhKICSillElIIXbrpXTO"
APPLE = "https://podcasts.apple.com/it/podcast/il-mondo-che-funziona/id6803854391"
AMAZON = "https://music.amazon.it/podcasts/c3137b1a-11f0-423e-9a30-bb504de3b4e4/il-mondo-che-funziona"
ROMA = ZoneInfo("Europe/Rome")
NS = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}
MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
        "agosto", "settembre", "ottobre", "novembre", "dicembre"]
MESI3 = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]

# Palette della copertina: (cielo, sole, collina 1, collina 2, box del titolo)
PALETTE = [
    ("#E8DCC0", "#D9A441", "#C2583F", "#2F3B2D", "#2F3B2D"),
    ("#C9DAE0", "#F2E3B3", "#5E7056", "#2F3B2D", "#3E5A6B"),
    ("#F1DCCB", "#C2583F", "#D9A441", "#5E7056", "#9C4330"),
    ("#DDE5CF", "#D9A441", "#5E7056", "#2F3B2D", "#4B5C44"),
    ("#ECE4D2", "#7FA3B8", "#C2583F", "#2F3B2D", "#2F3B2D"),
]

e = html.escape


def anni_copyright():
    """"2026" nel primo anno, poi "2026–<anno in corso>": si aggiorna da solo a ogni ricostruzione."""
    anno = dt.datetime.now(ZoneInfo("Europe/Rome")).year
    return "2026" if anno <= 2026 else f"2026–{anno}"


def offusca(testo):
    """Scrive l'indirizzo email come entità HTML: per chi legge non cambia nulla,
    ma i programmi più semplici che raccolgono indirizzi per lo spam non lo riconoscono."""
    codice = lambda t: "".join(f"&#{ord(c)};" for c in t)
    testo = testo.replace(f"mailto:{EMAIL}", codice(f"mailto:{EMAIL}"))
    return testo.replace(EMAIL, codice(EMAIL))


def avviso(msg):
    print("ATTENZIONE: " + msg, file=sys.stderr)


# ---------------------------------------------------------------- feed

def leggi_feed(sorgente):
    if re.match(r"https?://", sorgente):
        ultimo = None
        for tentativo in range(4):
            try:
                req = urllib.request.Request(sorgente, headers={"User-Agent": "ilmondochefunziona-sito/1.0"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.read()
            except Exception as err:  # rete instabile: riprova
                ultimo = err
                time.sleep(5 * (tentativo + 1))
        raise SystemExit(f"Feed non raggiungibile: {ultimo}")
    return Path(sorgente).read_bytes()


def durata(testo):
    parti = [int(x) for x in testo.split(":") if x.strip().isdigit()]
    secondi = 0
    for p in parti:
        secondi = secondi * 60 + p
    return secondi


def audio_feed(url):
    """Usa il link audio del feed così com'è ("anchor.fm/…/podcast/play/<n>/…mp3"): passa da Spotify,
    che conta l'ascolto come per qualsiasi app di podcast, e poi rimanda al file su CloudFront
    (decisione del 18/12/2026, dopo la verifica: nessun cookie, nessun altro servizio coinvolto)."""
    if url and not re.search(r"^https://anchor\.fm/s/[^/]+/podcast/play/\d+/https?%3A%2F%2F", url):
        avviso(f"link audio con una forma inattesa: {url[:80]}")
    return url if (url or "").startswith("https://") else ""


def host_audio(url):
    """Server che il browser contatta premendo play: quello del link e quello a cui rimanda.
    Servono entrambi nella regola di sicurezza (media-src), altrimenti il lettore resta muto."""
    host = {"https://" + urllib.parse.urlsplit(url).hostname}
    m = re.search(r"/play/\d+/(https?%3A%2F%2F.+)$", url)
    if m:
        dest = urllib.parse.urlsplit(urllib.parse.unquote(m.group(1)))
        if dest.scheme == "https" and re.fullmatch(r"[A-Za-z0-9.-]+", dest.hostname or ""):
            host.add("https://" + dest.hostname)
    return host


def episodi_dal_feed(xml_bytes):
    radice = ET.fromstring(xml_bytes)
    episodi = []
    adesso = dt.datetime.now(dt.timezone.utc)
    for item in radice.iter("item"):
        tipo = (item.findtext("itunes:episodeType", "", NS) or "").strip()
        num_txt = (item.findtext("itunes:episode", "", NS) or "").strip()
        if tipo == "trailer":
            numero = 0
        elif num_txt.isdigit():
            numero = int(num_txt)
        else:
            avviso(f"episodio senza numero nel feed, saltato: {item.findtext('title')}")
            continue
        data = email.utils.parsedate_to_datetime(item.findtext("pubDate"))
        if data > adesso:
            continue  # non ancora uscito
        enc = item.find("enclosure")
        episodi.append({
            "numero": numero,
            "titolo": (item.findtext("title") or "").strip(),
            "data": data,
            "secondi": durata(item.findtext("itunes:duration", "0", NS) or "0"),
            "audio": audio_feed(enc.get("url") if enc is not None else ""),
            "spotify": (item.findtext("link") or "").strip(),
            "descrizione_html": item.findtext("description") or "",
        })
    numeri = [x["numero"] for x in episodi]
    doppi = {n for n in numeri if numeri.count(n) > 1}
    if doppi:
        avviso(f"numeri ripetuti nel feed: {sorted(doppi)}")
    episodi.sort(key=lambda x: (x["data"], x["numero"]), reverse=True)
    return episodi


# ---------------------------------------------------------------- descrizione

URL_RE = re.compile(r"https?://[^\s<>\"']+")


def link_sicuro(url):
    url = url.rstrip(".,;:)»”\"'")
    return url if re.match(r"https?://", url) else None


class Descrizione(HTMLParser):
    """Ripulisce l'HTML del feed: tiene solo paragrafi, grassetti, corsivi,
    elenchi e link http(s). Separa l'elenco delle fonti ("Approfondimenti")."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paragrafi = []   # liste di pezzi di HTML già sicuro
        self.fonti = []       # voci dell'elenco "Approfondimenti"
        self.altre_liste = [] # elenchi che non sono fonti
        self.corrente = None
        self.in_li = False
        self.li = []
        self.dopo_fonti = False
        self.salta = 0  # dentro <script> o <style>: il contenuto si butta
        self.href = None

    def _pezzo(self, s):
        if self.in_li:
            self.li.append(s)
        else:
            if self.corrente is None:
                self.corrente = []
            self.corrente.append(s)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "iframe", "object", "noscript"):
            self.salta += 1
            return
        if tag == "p":
            self._chiudi_p()
            self.corrente = []
        elif tag == "li":
            self.in_li, self.li = True, []
        elif tag in ("strong", "b"):
            self._pezzo("<strong>")
        elif tag in ("em", "i"):
            self._pezzo("<em>")
        elif tag == "br":
            pass
        elif tag == "a":
            self.href = link_sicuro(dict(attrs).get("href") or "")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "iframe", "object", "noscript"):
            self.salta = max(0, self.salta - 1)
            return
        if tag == "p":
            self._chiudi_p()
        elif tag == "li":
            voce = "".join(self.li).strip()
            if voce:
                (self.fonti if self.dopo_fonti else self.altre_liste).append(voce)
            self.in_li = False
        elif tag in ("strong", "b"):
            self._pezzo("</strong>")
        elif tag in ("em", "i"):
            self._pezzo("</em>")
        elif tag == "a":
            self.href = None

    def handle_data(self, data):
        if self.salta:
            return
        if self.in_li:
            self.li.append(data)  # testo grezzo: le fonti si trattano dopo
            return
        testo = e(data, quote=False)
        if self.href:
            testo = f'<a href="{e(self.href)}">{testo}</a>'
        else:
            testo = URL_RE.sub(lambda m: f'<a href="{e(link_sicuro(m.group(0)) or "")}">{m.group(0)}</a>', testo)
        self._pezzo(testo)

    def _chiudi_p(self):
        if self.corrente is None:
            return
        testo = "".join(self.corrente).strip()
        self.corrente = None
        semplice = re.sub(r"<[^>]+>", "", testo).strip().rstrip(":").lower()
        if semplice == "approfondimenti":
            self.dopo_fonti = True
            return
        if semplice:
            self.paragrafi.append(testo)

    def close(self):
        super().close()
        self._chiudi_p()


def fonte_html(voce):
    """'Etichetta: https://...' -> link con l'etichetta; altrimenti testo."""
    voce = " ".join(voce.split())
    m = URL_RE.search(voce)
    if not m:
        return e(voce, quote=False)
    url = link_sicuro(m.group(0))
    etichetta = voce[:m.start()].strip().rstrip(":—–-").strip() or url
    resto = voce[m.end():].strip()
    out = f'<a href="{e(url)}">{e(etichetta, quote=False)}</a>'
    if resto:
        out += " " + e(resto, quote=False)
    return out


def analizza_descrizione(testo_html):
    p = Descrizione()
    p.feed(testo_html)
    p.close()
    paragrafi = p.paragrafi + [e(re.sub(r"\s+", " ", x), quote=False) for x in p.altre_liste]
    return paragrafi, [fonte_html(v) for v in p.fonti]


def testo_semplice(frammento):
    return html.unescape(re.sub(r"<[^>]+>", "", frammento)).strip()


# ---------------------------------------------------------------- trascrizione

def trascrizione_html(percorso):
    righe = percorso.read_text(encoding="utf-8").split("\n\n")
    out = []
    for blocco in righe:
        b = " ".join(blocco.split())
        if not b or b.startswith("# "):
            continue
        b = e(b, quote=False)
        b = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", b)
        out.append(f"<p>{b}</p>")
    return "\n".join(out)


# ---------------------------------------------------------------- illustrazioni

SVG_VIETATO = re.compile(r"<\s*(script|foreignObject|iframe|image|use|a)\b|\son\w+\s*=|href\s*=|url\s*\(|@import|javascript:", re.I)


def svg_valido(testo):
    if len(testo) > 40_000 or SVG_VIETATO.search(testo):
        return False
    try:
        r = ET.fromstring(testo)
    except ET.ParseError:
        return False
    return r.tag.endswith("svg")


def svg_riserva(n):
    cielo, sole, c1, c2, _ = PALETTE[n % 5]
    x = 20 + (n * 37) % 60
    h1, h2 = 55 + (n * 13) % 15, 68 + (n * 7) % 12
    raggi = []
    import math
    for a in (-60, -30, 0, 30, 60):
        r = math.radians(a)
        raggi.append(f'<line x1="{x+math.sin(r)*20:.1f}" y1="{h1-2-math.cos(r)*20:.1f}" '
                     f'x2="{x+math.sin(r)*25:.1f}" y2="{h1-2-math.cos(r)*25:.1f}"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60" preserveAspectRatio="xMidYMid slice">'
            f'<rect width="100" height="60" fill="{cielo}"/><circle cx="{x}" cy="{h1-2}" r="16" fill="{sole}"/>'
            f'<g stroke="{sole}" stroke-width="1.4" stroke-linecap="round">{"".join(raggi)}</g>'
            f'<path d="M0 {h1} C 20 {h1-8}, 35 {h1+4}, 55 {h1-3} S 85 {h1-9}, 100 {h1-2} V60 H0Z" fill="{c1}"/>'
            f'<path d="M0 {h2} C 25 {h2-6}, 45 {h2+3}, 70 {h2-4} S 95 {h2}, 100 {h2-3} V60 H0Z" fill="{c2}"/></svg>')


SOLE = ('<svg class="sole" viewBox="0 0 100 100" aria-hidden="true"><g fill="none" stroke="currentColor" '
        'stroke-width="3.4" stroke-linecap="round"><circle cx="50" cy="50" r="44"/><path d="M22 60h56"/>'
        '<path d="M50 26v9M34 31l4 7M66 31l-4 7M24 42l7 4M76 42l-7 4"/></g>'
        '<path d="M33 59a17 17 0 0 1 34 0z" fill="currentColor"/></svg>')


# ---------------------------------------------------------------- formati

def data_lunga(d):
    d = d.astimezone(ROMA)
    return f"{d.day} {MESI[d.month-1]} {d.year}"


def data_breve(d):
    d = d.astimezone(ROMA)
    return f"{d.day} {MESI3[d.month-1]} {d.year}"


def minuti(s):
    return f"{max(1, round(s/60))} min"


def minuti_secondi(s):
    return f"{s//60} min {s%60:02d} s"


def iso_durata(s):
    return f"PT{s//60}M{s%60}S"


def slug_url(slug):
    return slug.replace("_", "-")


# ---------------------------------------------------------------- modelli

HOST_AUDIO = set()


def pagina(*, titolo, descrizione, canonico, corpo, radice, jsonld=None, barra="", indicizza=True):
    ld = ""
    if jsonld:
        ld = '<script type="application/ld+json">' + json.dumps(jsonld, ensure_ascii=False).replace("</", "<\\/") + "</script>"
    robots = "" if indicizza else '<meta name="robots" content="noindex">'
    return offusca(f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; media-src {" ".join(sorted(HOST_AUDIO)) or "'none'"}; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<title>{e(titolo)}</title>
<meta name="description" content="{e(descrizione)}">
<link rel="canonical" href="{e(canonico)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Il Mondo che Funziona">
<meta property="og:title" content="{e(titolo)}">
<meta property="og:description" content="{e(descrizione)}">
<meta property="og:url" content="{e(canonico)}">
<meta property="og:locale" content="it_IT">
<meta property="og:image" content="{SITO}/copertina.jpg">
<meta name="twitter:card" content="summary">
<meta name="author" content="Stefano Petti">
{robots}
<link rel="icon" href="{radice}favicon.svg" type="image/svg+xml">
<link rel="alternate" type="application/rss+xml" title="Il Mondo che Funziona" href="https://anchor.fm/s/1164663bc/podcast/rss">
<link rel="preload" href="{radice}fonts/lora-latin-700-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="{radice}style.css">
{ld}
</head>
<body>
<a class="salta" href="#contenuto">Vai al contenuto</a>
<header class="hd"><a class="logo" href="{radice}">{SOLE}<b>Il Mondo<br>che<br>Funziona</b></a></header>
<nav class="sub" aria-label="Sezioni"><div class="l">{barra or f'<a href="{radice}#episodi">Episodi</a> <span aria-hidden="true">|</span> <a href="{radice}#chi-sono">Chi sono</a>'}</div>
<div class="r"><a href="{SPOTIFY}">Spotify</a><a href="{APPLE}">Apple</a><a href="{AMAZON}">Amazon</a></div></nav>
<main id="contenuto">
{corpo}
</main>
<footer class="ft"><span><a href="mailto:{EMAIL}">{EMAIL}</a></span><span><a href="{radice}privacy/">Privacy</a> · Nessun cookie su questo sito</span>
<p class="cr">© {anni_copyright()} Stefano Petti · Testi e trascrizioni: licenza <a href="https://creativecommons.org/licenses/by-nc-nd/4.0/deed.it" rel="license">CC BY-NC-ND 4.0</a> · Foto e disegni: tutti i diritti riservati</p></footer>
</body>
</html>
""")


def piattaforme(spotify_ep=None):
    s = spotify_ep or SPOTIFY
    return (f'<div class="plat"><a href="{e(s)}">Spotify</a><a href="{APPLE}">Apple Podcasts</a>'
            f'<a href="{AMAZON}">Amazon Music</a></div>')


def scheda(ep, radice, grande=False):
    tag = "h2" if grande else "h3"
    ill = f'<img class="art" src="{radice}illustrazioni/{e(ep["file_ill"])}" alt="" width="160" height="96" loading="lazy">'
    intro = f'<p>{ep["paragrafi"][0]}</p>' if grande and ep["paragrafi"] else ""
    meta = f'Episodio {ep["numero"]} · {data_breve(ep["data"])} · {minuti(ep["secondi"])}'
    if ep["ha_trascrizione"]:
        meta += " · trascrizione"
    classe = "feat" if grande else "card"
    return (f'<a class="{classe} c{ep["numero"] % 5}" href="{radice}episodi/{e(ep["url"])}/">'
            f'{ill}<div class="box"><{tag}>{e(ep["titolo"])}</{tag}><div class="m">{meta}</div>{intro}</div></a>')


# ---------------------------------------------------------------- costruzione

def costruisci(args):
    out = Path(args.out)
    privato = Path(args.privato) if args.privato else None
    contenuti = QUI / "contenuti"
    static = QUI / "static"

    episodi = episodi_dal_feed(leggi_feed(args.feed))
    if not episodi:
        raise SystemExit("Nessun episodio nel feed: interrompo per non pubblicare un sito vuoto.")

    mappa = {}
    if privato and (privato / "episodi.json").exists():
        grezza = json.loads((privato / "episodi.json").read_text(encoding="utf-8"))
        for k, v in grezza.items():
            slug = v["slug"] if isinstance(v, dict) else v
            if re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,80}", slug or ""):
                mappa[int(k)] = slug
            else:
                avviso(f"slug non valido per l'episodio {k}: {slug!r}")

    if out.exists():
        shutil.rmtree(out)
    (out / "episodi").mkdir(parents=True)
    (out / "illustrazioni").mkdir()
    shutil.copytree(static / "fonts", out / "fonts")
    for f in static.iterdir():
        if f.is_file():
            shutil.copy(f, out / f.name)

    for ep in episodi:
        if ep["audio"]:
            HOST_AUDIO.update(host_audio(ep["audio"]))
    for ep in episodi:
        n = ep["numero"]
        slug = mappa.get(n)
        if slug is None:
            avviso(f"episodio {n} senza slug: pagina provvisoria episodi/episodio-{n}/")
        ep["slug"] = slug
        ep["url"] = slug_url(slug) if slug else f"episodio-{n}"
        ep["paragrafi"], ep["fonti"] = analizza_descrizione(ep["descrizione_html"])
        tr = privato / "trascrizioni" / f"{slug}.md" if (privato and slug) else None
        ep["ha_trascrizione"] = bool(tr and tr.exists())
        ep["trascrizione"] = trascrizione_html(tr) if ep["ha_trascrizione"] else ""
        ill = privato / "illustrazioni" / f"{slug}.svg" if (privato and slug) else None
        nome_ill = f"{ep['url']}.svg"
        if ill and ill.exists() and svg_valido(ill.read_text(encoding="utf-8")):
            shutil.copy(ill, out / "illustrazioni" / nome_ill)
        else:
            if ill and ill.exists():
                avviso(f"illustrazione scartata (non sicura o non valida): {ill.name}")
            (out / "illustrazioni" / nome_ill).write_text(svg_riserva(n), encoding="utf-8")
        ep["file_ill"] = nome_ill

    serie = {"@type": "PodcastSeries", "name": "Il Mondo che Funziona", "url": SITO + "/",
             "webFeed": "https://anchor.fm/s/1164663bc/podcast/rss", "inLanguage": "it"}

    # --- pagine episodio
    for i, ep in enumerate(episodi):
        rad = "../../"
        piu_nuovo = episodi[i - 1] if i > 0 else None
        piu_vecchio = episodi[i + 1] if i + 1 < len(episodi) else None
        naviga = '<nav class="pn" aria-label="Altri episodi">'
        naviga += (f'<a href="{rad}episodi/{e(piu_vecchio["url"])}/"><span>← Episodio precedente</span>{e(piu_vecchio["titolo"])}</a>'
                   if piu_vecchio else "<span></span>")
        naviga += (f'<a class="dx" href="{rad}episodi/{e(piu_nuovo["url"])}/"><span>Episodio successivo →</span>{e(piu_nuovo["titolo"])}</a>'
                   if piu_nuovo else "<span></span>")
        naviga += "</nav>"
        canon = f"{SITO}/episodi/{ep['url']}/"
        descr = testo_semplice(ep["paragrafi"][0]) if ep["paragrafi"] else ep["titolo"]
        descr = descr[:300]
        altri = "".join(f"<p>{p}</p>" for p in ep["paragrafi"][1:])
        fonti = ("<ol>" + "".join(f"<li>{f}</li>" for f in ep["fonti"]) + "</ol>") if ep["fonti"] else "<p>Le fonti sono nella descrizione dell'episodio.</p>"
        if ep["ha_trascrizione"]:
            trascr = (f'<h2>Trascrizione</h2><p class="disc">Ricavata dal testo dell\'episodio: in qualche punto '
                      f'la voce può discostarsi di qualche parola.</p>{ep["trascrizione"]}')
        else:
            trascr = ('<h2>Trascrizione</h2><p class="disc">La trascrizione di questo episodio arriverà a breve. '
                      'Intanto puoi ascoltarlo qui accanto.</p>')
        audio = (f'<audio controls preload="none" src="{e(ep["audio"])}">Il tuo browser non riproduce l\'audio: '
                 f'<a href="{e(ep["audio"])}">scarica l\'episodio</a>.</audio>') if ep["audio"] else ""
        corpo = f"""<div class="ephero"><img class="art" src="{rad}illustrazioni/{e(ep['file_ill'])}" alt="" width="160" height="96"></div>
<div class="ephead"><h1>{e(ep['titolo'])}</h1>
<div class="row"><span>Episodio {ep['numero']} · {data_lunga(ep['data'])}</span><span>{minuti_secondi(ep['secondi'])}</span></div>
<p class="stand">{ep['paragrafi'][0] if ep['paragrafi'] else ''}</p></div>
<div class="cols">
<aside class="side" aria-label="Ascolta"><p class="k">Ascolta l'episodio</p>{audio}
<div class="pl"><a href="{e(ep['spotify'] or SPOTIFY)}">Spotify →</a><a href="{APPLE}">Apple Podcasts →</a><a href="{AMAZON}">Amazon Music →</a></div>
<div class="altro">{altri}</div></aside>
<article class="tx">{trascr}</article>
<aside class="src" aria-label="Fonti"><h2>Fonti</h2>{fonti}</aside>
</div>
{naviga}"""
        ld = {"@context": "https://schema.org", "@type": "PodcastEpisode", "url": canon,
              "name": ep["titolo"], "episodeNumber": ep["numero"],
              "datePublished": ep["data"].astimezone(ROMA).date().isoformat(),
              "description": testo_semplice(" ".join(ep["paragrafi"])), "inLanguage": "it",
              "timeRequired": iso_durata(ep["secondi"]),
              "associatedMedia": {"@type": "AudioObject", "contentUrl": ep["audio"],
                                  "duration": iso_durata(ep["secondi"])},
              "partOfSeries": serie,
              "author": {"@type": "Person", "name": "Stefano Petti"}}
        d = out / "episodi" / ep["url"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(pagina(
            titolo=f"{ep['titolo']} · Il Mondo che Funziona", descrizione=descr, canonico=canon,
            corpo=corpo, radice=rad, jsonld=ld,
            barra=f'<a href="{rad}#episodi">← Tutti gli episodi</a>'), encoding="utf-8")

    # --- indirizzi brevi e provvisori: rimandano sempre alla pagina giusta
    for ep in episodi:
        destinazione = f"{SITO}/episodi/{ep['url']}/"
        rinvio = (f'<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><title>Episodio {ep["numero"]}</title>'
                  f'<meta name="robots" content="noindex"><link rel="canonical" href="{destinazione}">'
                  f'<meta http-equiv="refresh" content="0; url={destinazione}"></head><body>'
                  f'<p><a href="{destinazione}">Vai all\'episodio {ep["numero"]}</a></p></body></html>')
        for percorso in (out / str(ep["numero"]), out / "episodi" / f"episodio-{ep['numero']}"):
            if percorso == out / "episodi" / ep["url"]:
                continue
            percorso.mkdir(parents=True, exist_ok=True)
            (percorso / "index.html").write_text(rinvio, encoding="utf-8")

    # --- home
    chi = (contenuti / "chi-sono.html").read_text(encoding="utf-8")
    apertura = (contenuti / "apertura.html").read_text(encoding="utf-8")
    foto = (static / "foto.jpg").exists()
    foto_html = ('<figure class="ritratto"><img src="foto.jpg" alt="Stefano Petti" width="800" height="1000"></figure>'
                 if foto else "")
    ultimo, resto = episodi[0], episodi[1:]
    corpo = f"""<section class="hero{' con-foto' if foto else ''}"><div><h1>Ciò che va bene, e perché conta.</h1>{apertura}{piattaforme()}</div>{foto_html}</section>
<section class="sec"><div class="lbl"><span>Ultimo episodio</span><span>{data_lunga(ultimo['data'])}</span></div>{scheda(ultimo, '', grande=True)}</section>
<section class="sec" id="episodi"><div class="lbl"><h2>Tutti gli episodi</h2><span>{len(episodi)}</span></div><div class="grid">{''.join(scheda(x, '') for x in resto)}</div></section>
<section class="sec" id="chi-sono"><div class="lbl"><h2>Chi sono</h2><span></span></div><div class="who">{chi}</div></section>"""
    ld = dict(serie, **{"@context": "https://schema.org", "description": testo_semplice(apertura),
                        "author": {"@type": "Person", "name": "Stefano Petti"},
                        "sameAs": [SPOTIFY, APPLE, AMAZON]})
    (out / "index.html").write_text(pagina(
        titolo="Il Mondo che Funziona · Ciò che va bene, e perché conta",
        descrizione="Un podcast settimanale: ogni lunedì una storia vera di qualcosa che funziona, con le fonti in chiaro e la trascrizione integrale.",
        canonico=SITO + "/", corpo=corpo, radice="", jsonld=ld), encoding="utf-8")

    # --- privacy e 404
    (out / "privacy").mkdir()
    (out / "privacy" / "index.html").write_text(pagina(
        titolo="Privacy · Il Mondo che Funziona", descrizione="Come questo sito tratta i dati di chi lo visita.",
        canonico=SITO + "/privacy/", radice="../", corpo='<article class="doc">' +
        (contenuti / "privacy.html").read_text(encoding="utf-8") + "</article>"), encoding="utf-8")
    (out / "404.html").write_text(pagina(
        titolo="Pagina non trovata · Il Mondo che Funziona", descrizione="Pagina non trovata.",
        canonico=SITO + "/", radice="/", indicizza=False,
        corpo='<article class="doc"><h1>Questa pagina non c\'è.</h1><p><a href="/">Torna alla pagina iniziale</a>, '
              'dove trovi tutti gli episodi.</p></article>'), encoding="utf-8")

    # --- per i motori di ricerca
    oggi = dt.date.today().isoformat()
    urls = [(SITO + "/", oggi), (SITO + "/privacy/", oggi)] + [
        (f"{SITO}/episodi/{x['url']}/", x["data"].date().isoformat()) for x in episodi]
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' +
        "".join(f"<url><loc>{e(u)}</loc><lastmod>{d}</lastmod></url>\n" for u, d in urls) + "</urlset>\n",
        encoding="utf-8")
    righe = ["# Il Mondo che Funziona", "",
             "> Podcast settimanale in italiano di Stefano Petti: ogni lunedì una storia vera e verificata "
             "di qualcosa che funziona, con le fonti e la trascrizione integrale di ogni episodio.", "",
             "## Episodi", ""]
    righe += [f"- [{x['titolo']}]({SITO}/episodi/{x['url']}/): episodio {x['numero']}, {data_lunga(x['data'])}"
              for x in episodi]
    righe += ["", "## Ascolta", "", f"- [Spotify]({SPOTIFY})", f"- [Apple Podcasts]({APPLE})",
              f"- [Amazon Music]({AMAZON})", "- [Feed RSS](https://anchor.fm/s/1164663bc/podcast/rss)", ""]
    (out / "llms.txt").write_text("\n".join(righe), encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITO}/sitemap.xml\n", encoding="utf-8")
    (out / "CNAME").write_text("ilmondochefunziona.it\n", encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")

    mancanti = [x["numero"] for x in episodi if not x["ha_trascrizione"]]
    print(f"Sito costruito: {len(episodi)} episodi, trascrizioni mancanti: {mancanti or 'nessuna'}")


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--feed", required=True)
    a.add_argument("--privato")
    a.add_argument("--out", default="_site")
    costruisci(a.parse_args())
