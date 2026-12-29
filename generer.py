"""Lit les flux RSS et fabrique le site dans public/ : un accueil et une page par rubrique."""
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
        ("Trust My Science", "https://trustmyscience.com/feed/"),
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
        ("JeuxActu", "https://www.jeuxactu.com/rss/ja.rss"),
    ],
    "Cybersécurité": [
        ("FrenchBreaches", "https://frenchbreaches.com/"),
        ("Zataz", "https://www.zataz.com/"),
        ("Cyberattaque.org", "https://www.cyberattaque.org/"),
    ],
    "Economie": [
        ("BFM Business", "https://www.bfmtv.com/rss/economie/"),
        ("La Tribune", "https://www.latribune.fr/"),
        ("Le Monde", "https://www.lemonde.fr/economie/rss_full.xml"),
        ("Capital", "https://www.capital.fr/"),
    ],
    "High Tech": [
        ("Frandroid", "https://www.frandroid.com/feed"),
        ("Numerama", "https://www.numerama.com/feed/"),
        ("01net", "https://www.01net.com/feed/"),
    ],
    "Cinéma": [
        ("AlloCiné", "https://www.allocine.fr/rss/news-cine.xml"),
        ("FilmsActu", "https://cinema.jeuxactu.com/filmsactu-news.rss"),
    ],
    "Sports": [
        ("L'Équipe", "https://dwh.lequipe.fr/api/edito/rss?path=/"),
        ("RMC Sport", "https://rmcsport.bfmtv.com/rss/fil-sport/"),
        ("Sports.fr", "https://www.sports.fr/"),
    ],
}
PAR_SOURCE = 15         # articles gardés par source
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


def image_de(e, lien):
    """Adresse de la miniature indiquée par le flux, ou chaîne vide."""
    candidats = [m.get("url") for m in e.get("media_thumbnail", [])]
    candidats += [m.get("url") for m in e.get("media_content", [])
                  if m.get("medium") == "image" or m.get("type", "").startswith("image/")
                  or re.search(r"\.(jpe?g|png|webp|gif)(\?|$)", m.get("url", ""), re.I)]
    candidats += [l.get("href") for l in e.get("links", [])
                  if l.get("rel") == "enclosure" and l.get("type", "").startswith("image/")]
    textes = [c.get("value", "") for c in e.get("content", [])] + [e.get("summary", "")]
    for texte in textes:
        for balise in re.findall(r"<img\b[^>]*>", texte, re.I):
            if re.search(r"(width|height)\s*=\s*[\"']?1[\"'\s/>]", balise):
                continue  # pixel de suivi
            src = re.search(r"\ssrc\s*=\s*[\"']([^\"']+)", balise, re.I)
            if src:
                candidats.append(html.unescape(src.group(1)))
    for url in candidats:
        if url:
            url = urljoin(lien, url)
            if url.startswith(("http://", "https://")):
                return "https://" + url.split("://", 1)[1]
    return ""


# Indices d'un contenu publicitaire, cherchés dans le titre, l'adresse et les catégories
# (sans accents ni majuscules). Vous pouvez en ajouter ou en retirer.
PUBLICITE = [
    r"sponsorise", r"\bsponsored\b", r"\bsponso\b", r"publi[ -]?(redactionnel|reportage|communique|information)",
    r"en partenariat avec", r"contenu (partenaire|de marque)", r"article partenaire",
    # bons plans et promotions
    r"\bbons?[ -]plans?\b", r"\bpromos?\b", r"\bcodes?[ -]promo", r"en promotion", r"\bsoldes\b",
    r"black friday", r"cyber monday", r"french days", r"\bprix (casse|en chute|sacrifie)", r"-\s?\d{2}\s?%",
]


def est_publicite(e):
    categories = [c.get("term") or "" for c in e.get("tags", [])]
    texte = " | ".join([e.get("title", ""), e.get("link", "")] + categories)
    texte = unicodedata.normalize("NFKD", texte.lower()).encode("ascii", "ignore").decode()
    return any(re.search(motif, texte) for motif in PUBLICITE)


def lire_source(nom, url):
    maintenant = time.time()
    articles = []
    for e in trouver_flux(url):
        date = e.get("published_parsed") or e.get("updated_parsed")
        titre = html.unescape(e.get("title", "")).strip()
        lien = e.get("link", "")
        if not (date and titre and lien.startswith(("http://", "https://"))):
            continue
        if est_publicite(e):
            continue
        t = min(calendar.timegm(date), maintenant)
        if maintenant - t <= AGE_MAX:
            articles.append({"titre": titre, "lien": lien, "date": t, "source": nom,
                             "image": image_de(e, lien)})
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
            if a["lien"] == g["article"]["lien"]:
                break  # même article reçu deux fois
            proche = len(commun) >= 3 and len(commun) / len(m | g["mots"]) >= 0.35
            if proche and a["source"] != g["article"]["source"] and a["source"] not in g["autres"]:
                g["autres"][a["source"]] = a["lien"]
                break
        else:
            groupes.append({"article": a, "mots": m, "autres": {}})
    groupes.sort(key=lambda g: (len(g["autres"]), g["article"]["date"]), reverse=True)
    return groupes


VISIBLES = 5            # articles par rubrique sur l'accueil
# Couleur et icône de chaque rubrique, retrouvées par son nom (l'ordre est libre).
STYLES = {
    "Science": ("#0ea5a4", "🔬"),
    "IA": ("#7c5cff", "🤖"),
    "Jeux vidéo": ("#f0508c", "🎮"),
    "Cybersécurité": ("#2f9e44", "🔒"),
    "Economie": ("#1c7ed6", "📈"),
    "High Tech": ("#ae3ec9", "💻"),
    "Cinéma": ("#e03131", "🎬"),
    "Sports": ("#f08c00", "🏆"),
}
STYLE_PAR_DEFAUT = ("#1c7ed6", "📰")

CSS = """
:root{--fond:#f3f4f8;--carte:#fff;--texte:#151826;--gris:#646a7e;--trait:#e6e8f0}
@media(prefers-color-scheme:dark){:root{--fond:#0e1017;--carte:#181b26;--texte:#eef0f7;--gris:#9298ad;--trait:#272b3a}}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--fond);color:var(--texte);font:15px/1.45 Inter,system-ui,-apple-system,"Segoe UI",sans-serif}
header{background:linear-gradient(120deg,#171a3a,#3b2a7a 55%,#a02f6e);color:#fff;padding:32px 20px}
.haut,main,footer,nav{max-width:1360px;margin:auto}
h1{margin:0;font-size:clamp(30px,6vw,46px);letter-spacing:-.03em}header p{margin:6px 0 0;opacity:.8}
.barre{position:sticky;top:0;z-index:2;background:var(--carte);border-bottom:1px solid var(--trait);padding:10px 20px}
nav{display:flex;gap:8px;overflow-x:auto}
nav a{white-space:nowrap;text-decoration:none;color:var(--texte);font-weight:600;padding:7px 14px;border-radius:99px;border:1px solid var(--trait)}
nav a:hover{border-color:var(--c);color:var(--c)}
main{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:18px;padding:22px 16px;align-items:start}
section{scroll-margin-top:70px;min-width:0;overflow-wrap:anywhere}
@media(max-width:1100px){main{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:640px){main{grid-template-columns:minmax(0,1fr)}}h2{display:flex;align-items:center;gap:8px;margin:0 0 12px;font-size:20px}
h2::after{content:"";flex:1;height:3px;border-radius:3px;background:var(--c)}
ul{list-style:none;margin:0;padding:0}
li{background:var(--carte);border:1px solid var(--trait);border-radius:14px;padding:13px 15px;margin-bottom:10px;transition:transform .15s,border-color .15s}
li:hover{transform:translateY(-2px);border-color:var(--c)}
.titre{display:block;color:var(--texte);text-decoration:none;font-weight:600}
small{display:block;margin-top:6px;color:var(--gris)}small span{color:var(--c);font-weight:700}small a{color:var(--gris)}
b{display:inline-block;background:var(--c);color:#fff;font-size:11px;padding:2px 8px;border-radius:99px;margin-bottom:6px}
.titre:hover{text-decoration:underline}
.haut a{color:inherit;text-decoration:none}
nav a.actif{background:var(--c);border-color:var(--c);color:#fff}
.tout{display:block;text-align:center;text-decoration:none;font-weight:700;color:var(--c);border:2px solid var(--c);border-radius:99px;padding:9px}
.vignette{text-decoration:none;position:relative;display:flex;align-items:center;justify-content:center;aspect-ratio:16/9;border-radius:9px;overflow:hidden;background:var(--trait);font-size:28px}
.vignette img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
main.accueil li{display:grid;grid-template-columns:72px minmax(0,1fr);gap:11px;align-items:start}
main.accueil .vignette{aspect-ratio:1;font-size:24px}main.accueil b{margin-bottom:4px}
main.rubrique{display:block}main.rubrique ul{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(280px,100%),1fr));gap:16px}
main.rubrique li{margin:0;display:flex;flex-direction:column;overflow-wrap:anywhere}main.rubrique .vignette{margin-bottom:11px;font-size:44px}
.bandeau{background:#fff;color:#171a3a;padding:8px 12px;border-radius:8px;opacity:1}
footer{color:var(--gris);font-size:13px;padding:0 16px 30px;text-align:center}
"""


def fichier(nom):
    """Nom de la page d'une rubrique, par exemple "Jeux vidéo" -> jeux-video.html."""
    brut = unicodedata.normalize("NFKD", nom.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", brut).strip("-") + ".html"


def carte(g, icone):
    x = html.escape
    a = g["article"]
    autres = "".join(f' · <a href="{x(l)}">{x(s)}</a>' for s, l in g["autres"].items())
    une = "<b>À la une</b>" if g["autres"] else ""
    date = time.strftime("%d/%m %H:%M UTC", time.gmtime(a["date"]))
    img = (f'<img src="{x(a["image"])}" alt="" loading="lazy" onerror="this.remove()">'
           if a.get("image") else "")
    return (f'<li><a class="vignette" href="{x(a["lien"])}" tabindex="-1" aria-hidden="true">{icone}{img}</a>'
            f'<div>{une}<a class="titre" href="{x(a["lien"])}">{x(a["titre"])}</a>'
            f'<small><span>{x(a["source"])}</span> · <time data-t="{int(a["date"])}">{date}</time>{autres}</small></div></li>')


def gabarit(rubriques, actif, contenu, pannes, bandeau):
    """Habillage commun à toutes les pages. actif = None pour l'accueil."""
    x = html.escape
    nav = f'<a href="index.html" style="--c:#3b2a7a"{"" if actif else " class=actif"}>🏠 Accueil</a>'
    for nom in rubriques:
        couleur, icone = STYLES.get(nom, STYLE_PAR_DEFAUT)
        classe = " class=actif" if nom == actif else ""
        nav += f'<a href="{fichier(nom)}" style="--c:{couleur}"{classe}>{icone} {x(nom)}</a>'
    avert = f"<p>Sources indisponibles : {x(', '.join(pannes))}</p>" if pannes else ""
    bandeau = f'<p class="bandeau">{x(bandeau)}</p>' if bandeau else ""
    maj = time.strftime("%d/%m %H:%M UTC", time.gmtime())
    titre = f"{actif} · News all day" if actif else "News all day"
    script = ('document.querySelectorAll("time[data-t]").forEach(e=>e.textContent=new Date(e.dataset.t*1000)'
              '.toLocaleString("fr-FR",{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"}));'
              'const n=document.querySelector("nav"),a=n.querySelector(".actif");n.scrollLeft=a.offsetLeft-n.offsetLeft-20')
    return ('<!doctype html><html lang="fr"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{x(titre)}</title>'
            f'<style>{CSS}</style></head><body><header><div class="haut">{bandeau}<h1><a href="index.html">News all day</a></h1>'
            f'<p>Mis à jour : <time data-t="{int(time.time())}">{maj}</time></p>'
            f'</div></header><div class="barre"><nav>{nav}</nav></div>{contenu}'
            f'<footer>{avert}<p>Les titres renvoient vers les articles des sites d\'origine.</p></footer>'
            f'<script>{script}</script></body></html>')


def pages(rubriques, pannes, bandeau=""):
    """Renvoie {nom de fichier: contenu HTML} pour tout le site."""
    x = html.escape
    site, accueil = {}, ""
    for nom, groupes in rubriques.items():
        couleur, icone = STYLES.get(nom, STYLE_PAR_DEFAUT)
        entete = f'<section style="--c:{couleur}"><h2>{icone} {x(nom)}</h2>'
        vide = "" if groupes else "<p>Aucun article récent.</p>"
        accueil += (entete + "<ul>" + "".join(carte(g, icone) for g in groupes[:VISIBLES]) + "</ul>" + vide
                    + f'<a class="tout" href="{fichier(nom)}">Tout voir ({len(groupes)})</a></section>')
        contenu = (f'<main class="rubrique">{entete}<ul>' + "".join(carte(g, icone) for g in groupes)
                   + f"</ul>{vide}</section></main>")
        site[fichier(nom)] = gabarit(rubriques, nom, contenu, pannes, bandeau)
    site["index.html"] = gabarit(rubriques, None, f'<main class="accueil">{accueil}</main>', pannes, bandeau)
    return site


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
    for nom_fichier, contenu in pages(rubriques, pannes).items():
        Path("public", nom_fichier).write_text(contenu, encoding="utf-8")


if __name__ == "__main__":
    main()
