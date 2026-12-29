"""Lit les flux RSS des sources et fabrique la page public/index.html."""
import calendar, html, re, sys, time, unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import feedparser
import requests

# Pour chaque source : (nom, adresse). L'adresse peut être la page d'accueil
# (le flux est alors cherché automatiquement) ou directement celle du flux RSS.
SOURCES = {
    "Science": [
        ("Futura", "https://www.futura-sciences.com/"),
        ("Trust My Science", "https://trustmyscience.com/"),
        ("Techno-Science", "https://www.techno-science.net/fr"),
        ("Science & Vie", "https://www.science-et-vie.com/"),
    ],
    "IA": [
        ("ActuIA", "https://www.actuia.com/"),
        ("NewsIA", "https://newsia.fr/"),
        ("IA News", "https://www.ia-news.fr/"),
        ("Le Monde Informatique", "https://www.lemondeinformatique.fr/"),
    ],
    "Jeux vidéo": [
        ("IGN France", "https://fr.ign.com/"),
        ("ActuGaming", "https://www.actugaming.net/"),
        ("JeuxActu", "https://www.jeuxactu.com/"),
    ],
    "Sports": [
        ("L'Équipe", "https://www.lequipe.fr/"),
        ("Eurosport", "https://www.eurosport.fr/"),
        ("RMC Sport", "https://rmcsport.bfmtv.com/fil-sport/"),
        ("Le Figaro Sport", "https://www.lefigaro.fr/sports"),
        ("Sports.fr", "https://www.sports.fr/"),
    ],
}
PAR_SOURCE = 8          # articles gardés par source
AGE_MAX = 3 * 86400     # on ignore ce qui a plus de 3 jours
ENTETES = {"User-Agent": "News24/1.0 (agregateur de titres)"}


def telecharger(url):
    r = requests.get(url, headers=ENTETES, timeout=20)
    r.raise_for_status()
    return r


def trouver_flux(url):
    """Renvoie les entrées du flux, en le cherchant si l'adresse est une page."""
    reponse = telecharger(url)
    flux = feedparser.parse(reponse.content)
    if flux.entries:
        return flux.entries
    candidats = []
    for balise in re.findall(r"<link\b[^>]*>", reponse.text, re.I):
        if re.search(r"application/(rss|atom)\+xml", balise, re.I):
            href = re.search(r"href\s*=\s*[\"']([^\"']+)", balise, re.I)
            if href and "comment" not in href.group(1):
                candidats.append(urljoin(reponse.url, html.unescape(href.group(1))))
    racine = "{0.scheme}://{0.netloc}".format(urlsplit(reponse.url))
    candidats += [racine + c for c in ("/feed", "/rss", "/rss.xml", "/feed.xml")]
    for candidat in candidats:
        try:
            flux = feedparser.parse(telecharger(candidat).content)
        except requests.RequestException:
            continue
        if flux.entries:
            return flux.entries
    raise ValueError("aucun flux RSS trouvé")


def lire_source(nom, url):
    maintenant = time.time()
    articles = []
    for e in trouver_flux(url):
        date = e.get("published_parsed") or e.get("updated_parsed")
        titre = html.unescape(e.get("title", "")).strip()
        lien = e.get("link", "")
        if not (date and titre and lien.startswith(("http://", "https://"))):
            continue
        t = min(calendar.timegm(date), maintenant)
        if maintenant - t <= AGE_MAX:
            articles.append({"titre": titre, "lien": lien, "date": t, "source": nom})
    articles.sort(key=lambda a: a["date"], reverse=True)
    return articles[:PAR_SOURCE]


def mots(titre):
    sans_accents = unicodedata.normalize("NFKD", titre.lower()).encode("ascii", "ignore").decode()
    return {m for m in re.findall(r"[a-z0-9]+", sans_accents) if len(m) > 3}


def regrouper(articles):
    """Réunit les titres proches ; un sujet repris par plusieurs sources passe devant."""
    groupes = []
    for a in sorted(articles, key=lambda a: a["date"], reverse=True):
        m = mots(a["titre"])
        for g in groupes:
            commun = m & g["mots"]
            if len(commun) >= 3 and len(commun) / len(m | g["mots"]) >= 0.35:
                if a["lien"] != g["article"]["lien"] and a["source"] != g["article"]["source"]:
                    g["autres"].setdefault(a["source"], a["lien"])
                break
        else:
            groupes.append({"article": a, "mots": m, "autres": {}})
    groupes.sort(key=lambda g: (len(g["autres"]), g["article"]["date"]), reverse=True)
    return groupes


def page(rubriques, pannes, bandeau=""):
    x = html.escape
    nav, corps = "", ""
    for i, (nom, groupes) in enumerate(rubriques.items()):
        nav += f'<a href="#r{i}">{x(nom)}</a>'
        corps += f'<section id="r{i}"><h2>{x(nom)}</h2><ul>'
        for g in groupes:
            a = g["article"]
            autres = "".join(f' · <a href="{x(l)}">{x(s)}</a>' for s, l in g["autres"].items())
            une = '<b>À la une</b> ' if g["autres"] else ""
            corps += (f'<li>{une}<a class="titre" href="{x(a["lien"])}">{x(a["titre"])}</a>'
                      f'<small>{x(a["source"])} · <time data-t="{int(a["date"])}">'
                      f'{time.strftime("%d/%m %H:%M UTC", time.gmtime(a["date"]))}</time>{autres}</small></li>')
        corps += "</ul>" + ("" if groupes else "<p>Aucun article récent.</p>") + "</section>"
    avert = f"<p>Sources indisponibles : {x(', '.join(pannes))}</p>" if pannes else ""
    bandeau = f'<p class="bandeau">{x(bandeau)}</p>' if bandeau else ""
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>News H24</title><style>
:root{{--fond:#f4f4f1;--carte:#fff;--texte:#181818;--gris:#666;--accent:#c8102e}}
@media(prefers-color-scheme:dark){{:root{{--fond:#121212;--carte:#1e1e1e;--texte:#eee;--gris:#999;--accent:#ff6b7d}}}}
body{{margin:0;background:var(--fond);color:var(--texte);font:16px/1.4 system-ui,sans-serif}}
header,main,footer{{max-width:1100px;margin:auto;padding:16px}}
h1{{margin:0;color:var(--accent)}}nav a{{margin-right:16px;color:var(--texte);font-weight:600}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px}}
section{{background:var(--carte);border-radius:10px;padding:16px}}
h2{{margin-top:0;border-bottom:3px solid var(--accent)}}ul{{list-style:none;padding:0}}
li{{margin-bottom:14px}}.titre{{color:var(--texte);text-decoration:none}}.titre:hover{{text-decoration:underline}}
small{{display:block;color:var(--gris)}}small a{{color:var(--gris)}}b{{color:var(--accent);font-size:12px}}
.bandeau{{background:var(--accent);color:var(--carte);padding:8px;border-radius:6px}}
footer{{color:var(--gris);font-size:14px}}</style></head><body>
<header>{bandeau}<h1>News H24</h1><p>Mis à jour : <time data-t="{int(time.time())}">{time.strftime("%d/%m %H:%M UTC", time.gmtime())}</time></p><nav>{nav}</nav></header>
<main>{corps}</main><footer>{avert}<p>Les titres renvoient vers les articles des sites d'origine.</p></footer>
<script>document.querySelectorAll("time[data-t]").forEach(e=>e.textContent=new Date(e.dataset.t*1000).toLocaleString("fr-FR",{{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"}}))</script>
</body></html>"""


def main():
    rubriques, pannes, total = {}, [], 0
    with ThreadPoolExecutor(8) as pool:
        for rubrique, sources in SOURCES.items():
            taches = [(n, pool.submit(lire_source, n, u)) for n, u in sources]
            articles = []
            for nom, tache in taches:
                try:
                    trouves = tache.result()
                    print(f"OK    {nom} : {len(trouves)} articles")
                    articles += trouves
                except Exception as erreur:
                    print(f"PANNE {nom} : {erreur}")
                    pannes.append(nom)
            total += len(articles)
            rubriques[rubrique] = regrouper(articles)
    if not total:
        sys.exit("Aucun article récupéré : la page précédente est conservée.")
    Path("public").mkdir(exist_ok=True)
    Path("public/index.html").write_text(page(rubriques, pannes), encoding="utf-8")


if __name__ == "__main__":
    main()
