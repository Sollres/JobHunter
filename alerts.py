"""Lecture des alertes emploi reçues par email (LinkedIn, HelloWork).

Ces sites n'ont pas d'API publique : on lit les alertes qu'ils t'envoient eux-mêmes. Chaque parseur
transforme le HTML d'un email en offres au même format que fetch_france_travail() :
{source, id, title, company, location, contract, salary, url, description}.

Les gabarits d'emails changent de temps en temps : chaque site a un parseur précis (par carte d'offre)
et un parseur de secours (simples liens vers les offres) pour ne pas renvoyer zéro offre en silence.
"""
import base64
import binascii
import email
import imaplib
import json
import os
import re
import time
from datetime import date, timedelta
from email import policy
from email.utils import parseaddr

import requests
from bs4 import BeautifulSoup

CONTRACTS = {"cdi", "cdd", "intérim", "interim", "freelance", "indépendant", "stage", "alternance",
             "apprentissage", "temps partiel", "saisonnier"}


def _text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""


def _offer(source, job_id, title, url, company="", location="", contract="", salary=""):
    return {"source": source, "id": str(job_id), "title": title, "company": company, "location": location,
            "contract": contract, "salary": salary, "url": url, "description": ""}


def _dedupe(offers):
    seen, out = set(), []
    for o in offers:
        if o["id"] not in seen:
            seen.add(o["id"])
            out.append(o)
    return out


# ---------- LinkedIn ----------
LI_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")


def _li_url(job_id):
    return f"https://www.linkedin.com/jobs/view/{job_id}/"  # sans les paramètres de suivi de l'email


def parse_linkedin(html):
    """Une carte par offre (<td data-test-id="job-card">) : titre, puis « Entreprise · Lieu (mode) »."""
    soup = BeautifulSoup(html, "html.parser")
    offers = []
    for card in soup.select('[data-test-id="job-card"]'):
        links = [a for a in card.find_all("a", href=True) if LI_JOB.search(a["href"]) and _text(a)]
        if not links:
            continue
        # un lien englobe toute la carte : on prend le titre en gras, sinon le lien au texte le plus court
        link = next((a for a in links if "font-bold" in (a.get("class") or [])),
                    min(links, key=lambda a: len(_text(a))))
        job_id = LI_JOB.search(link["href"]).group(1)
        company, _, location = _text(card.find("p")).partition(" · ")
        offers.append(_offer("linkedin", job_id, _text(link), _li_url(job_id), company, location))
    return _dedupe(offers)


def parse_linkedin_fallback(html):
    """Secours : tout lien vers /jobs/view/<id> qui porte du texte devient une offre (titre seul)."""
    soup = BeautifulSoup(html, "html.parser")
    best = {}  # id -> texte le plus court (le lien englobant la carte contient aussi entreprise, lieu…)
    for a in soup.find_all("a", href=True):
        if (m := LI_JOB.search(a["href"])) and (t := _text(a)) and len(t) < len(best.get(m.group(1), t + "_")):
            best[m.group(1)] = t
    return [_offer("linkedin", job_id, title, _li_url(job_id)) for job_id, title in best.items()]


# ---------- HelloWork ----------
HW_JOB = re.compile(r"hellowork\.com/fr-fr/emplois/(\d+)\.html")


def hellowork_target(href):
    """Les liens passent par emails.hellowork.com/clic/…/<base64>, où le base64 contient
    « adresse email 🪢 URL réelle ». Renvoie l'URL réelle, ou '' si le lien n'est pas décodable."""
    if "emails.hellowork.com/clic/" not in href:
        return href
    seg = href.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    seg += "=" * (-len(seg) % 4)
    try:
        decoded = base64.urlsafe_b64decode(seg).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return ""
    i = decoded.find("https://")
    return decoded[i:] if i >= 0 else ""


def _hw_id(href):
    m = HW_JOB.search(hellowork_target(href))
    return m.group(1) if m else None


def _hw_url(job_id):
    return f"https://www.hellowork.com/fr-fr/emplois/{job_id}.html"


def parse_hellowork(html):
    """Une carte par offre (<td class="bg-dark-cards">) : titre (lien), entreprise, puis étiquettes
    lieu / contrat / salaire (<a class="bg-dark-tags">)."""
    soup = BeautifulSoup(html, "html.parser")
    offers = []
    for card in soup.select("td.bg-dark-cards"):
        link = next((a for a in card.find_all("a", href=True) if _hw_id(a["href"]) and _text(a)
                     and "cards-cta" not in (a.get("class") or [])), None)
        if not link:
            continue
        location = contract = salary = ""
        for tag in (_text(t) for t in card.select("a.bg-dark-tags")):
            if "€" in tag:
                salary = tag
            elif tag.lower() in CONTRACTS:
                contract = tag
            elif not location:
                location = tag
        job_id = _hw_id(link["href"])
        offers.append(_offer("hellowork", job_id, _text(link), _hw_url(job_id),
                             _text(card.find("td", class_="dark-style-color")), location, contract, salary))
    return _dedupe(offers)


def parse_hellowork_fallback(html):
    """Secours : tout lien décodable vers /emplois/<id>.html qui porte un titre devient une offre."""
    soup = BeautifulSoup(html, "html.parser")
    offers = [_offer("hellowork", job_id, _text(a), _hw_url(job_id))
              for a in soup.find_all("a", href=True)
              if (job_id := _hw_id(a["href"])) and _text(a) and _text(a) != "Voir l’offre"]
    return _dedupe(offers)


# ---------- Aiguillage ----------
PARSERS = {  # expéditeur -> (parseur précis, parseur de secours)
    "jobalerts-noreply@linkedin.com": (parse_linkedin, parse_linkedin_fallback),
    "notification@emails.hellowork.com": (parse_hellowork, parse_hellowork_fallback),
}


def html_of(msg):
    part = msg.get_body(preferencelist=("html",))
    return part.get_content() if part else ""


def parse_message(raw, log=print):
    """Email brut (bytes) -> offres. Expéditeur inconnu = aucune offre."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    sender = parseaddr(str(msg.get("From", "")))[1].lower()
    if sender not in PARSERS:
        return []
    precise, fallback = PARSERS[sender]
    html = html_of(msg)
    offers = precise(html)
    if not offers:
        offers = fallback(html)
        if offers:
            log(f"⚠️ Gabarit d'email {sender} inconnu : {len(offers)} offre(s) lue(s) en mode dégradé (titre seul)")
    return offers


# ---------- Lecture de la boîte mail (IMAP) ----------
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MAX_EMAILS_PER_SENDER = 50  # garde-fou si since_days est grand


class ImapError(Exception):
    """Erreur de configuration ou d'identifiants, avec un message lisible pour l'interface."""


def imap_date(d):
    return f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year}"  # format IMAP, indépendant de la langue du système


def imap_connect(cfg, timeout=30):
    """Ouvre la boîte en LECTURE SEULE : aucun email n'est modifié ni marqué comme lu.
    Lève ImapError (identifiants, dossier) ou OSError (réseau)."""
    # Google affiche le mot de passe d'application par groupes séparés d'espaces, souvent insécables
    # une fois copiés (\xa0) : on retire tous les blancs, Unicode compris.
    user = os.getenv("IMAP_USER", "").strip()
    password = re.sub(r"\s+", "", os.getenv("IMAP_PASSWORD", ""))
    if not user or not password:
        raise ImapError("Identifiants de la boîte mail manquants : renseigne-les dans Réglages")
    if not (user + password).isascii():
        raise ImapError("L'adresse ou le mot de passe de la boîte mail contient un caractère inattendu : "
                        "ressaisis-les dans Réglages")
    box = imaplib.IMAP4_SSL(cfg.get("imap_host") or "imap.gmail.com", timeout=timeout)
    try:
        box.login(user, password)
    except imaplib.IMAP4.error as e:
        box.logout()
        raise ImapError("Connexion à la boîte mail refusée : vérifie l'adresse et le mot de passe "
                        "d'application") from e
    folder = cfg.get("folder") or "INBOX"
    typ, _ = box.select(f'"{folder}"', readonly=True)
    if typ != "OK":
        box.logout()
        raise ImapError(f"Dossier « {folder} » introuvable dans la boîte mail")
    return box


def fetch_email_alerts(cfg, log=print):
    """Lit les alertes des expéditeurs connus reçues depuis since_days jours. Une erreur de boîte mail
    est signalée dans le journal sans interrompre la recherche (les autres sources continuent)."""
    try:
        box = imap_connect(cfg)
    except ImapError as e:
        log(f"⚠️ Alertes email : {e}")
        return []
    except (OSError, imaplib.IMAP4.error) as e:
        log(f"⚠️ Alertes email : serveur injoignable ({e})")
        return []
    since = imap_date(date.today() - timedelta(days=int(cfg.get("since_days", 7))))
    offers, n_emails = [], 0
    try:
        for sender in cfg.get("senders") or list(PARSERS):
            typ, data = box.uid("search", None, "FROM", f'"{sender}"', "SINCE", since)
            uids = data[0].split() if typ == "OK" and data and data[0] else []
            for uid in uids[-MAX_EMAILS_PER_SENDER:]:
                typ, parts = box.uid("fetch", uid, "(BODY.PEEK[])")  # PEEK : ne marque pas comme lu
                raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
                if typ == "OK" and raw:
                    n_emails += 1
                    offers += parse_message(raw, log)
    except (OSError, imaplib.IMAP4.error) as e:
        log(f"⚠️ Alertes email : lecture interrompue ({e})")
    finally:
        try:
            box.logout()
        except (OSError, imaplib.IMAP4.error):
            pass
    seen, unique = set(), []
    for o in offers:  # une même offre revient souvent dans plusieurs alertes
        if (o["source"], o["id"]) not in seen:
            seen.add((o["source"], o["id"]))
            unique.append(o)
    log(f"Alertes email : {len(unique)} offres lues dans {n_emails} email(s)")
    return unique


# ---------- Description depuis la page publique de l'offre ----------
# Les alertes ne contiennent pas la description : on lit la page publique de l'offre, une à la fois,
# uniquement pour les offres qui vont être notées. Pas de contournement : si le site demande une
# connexion ou limite les requêtes, on s'arrête pour ce site jusqu'à la fin de la recherche.
PAGE_SOURCES = {"linkedin", "hellowork"}
USER_AGENT = "JobHunter/3.0 (usage personnel)"
MAX_DESCRIPTION = 20000


def html_to_text(html):
    """HTML de description -> texte lisible, en gardant les paragraphes et les puces."""
    soup = BeautifulSoup(html or "", "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert(0, "• ")
    for el in soup.find_all(["p", "li", "div", "h1", "h2", "h3", "h4", "ul", "ol", "section"]):
        el.append("\n")
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in soup.get_text().splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _jsonld_jobposting(soup):
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for d in items:
            if isinstance(d, dict) and d.get("@type") == "JobPosting" and d.get("description"):
                return d["description"]
    return ""


def description_from_page(html):
    """Description d'une page d'offre : bloc schema.org JobPosting (HelloWork et la plupart des sites
    d'emploi), sinon le bloc de description de la page publique LinkedIn."""
    soup = BeautifulSoup(html, "html.parser")
    desc = _jsonld_jobposting(soup)
    if not desc:
        node = soup.select_one(".show-more-less-html__markup") or soup.select_one(".description__text")
        desc = str(node) if node else ""
    return html_to_text(desc)[:MAX_DESCRIPTION]


EXPIRED_TEXT = re.compile(r"n'est plus disponible|n’est plus disponible|no longer accepting applications", re.I)
EXPIRED = "offre expirée"     # résultats spéciaux de DescriptionFetcher (comparer avec `is`)
RETRY = "réessayer plus tard"


class DescriptionFetcher:
    """Récupère les descriptions pendant une recherche. Renvoie :
    - le texte de la description ;
    - '' si la page a été lue mais ne contient pas de description reconnue (on note quand même) ;
    - EXPIRED si l'offre n'existe plus (404/410, ou « n'est plus disponible ») : inutile de la noter ;
    - RETRY si la page est momentanément inaccessible (site qui limite l'accès, réseau, erreur serveur) :
      l'offre est reportée à la recherche suivante plutôt que notée à l'aveugle.
    Un site qui limite l'accès (connexion demandée, 429, 403) n'est plus sollicité jusqu'à la fin de la recherche."""

    def __init__(self, log=print, timeout=15, pause=1.0, session=None):
        self.log, self.timeout, self.pause = log, timeout, pause
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "fr-FR,fr;q=0.9"})
        self.blocked = set()

    def __call__(self, o):
        source = o.get("source")
        if source not in PAGE_SOURCES or not o.get("url"):
            return ""
        if source in self.blocked:
            return RETRY
        try:
            r = self.session.get(o["url"], timeout=self.timeout)
        except requests.RequestException:
            return RETRY
        finally:
            time.sleep(self.pause)  # une page à la fois, sans insister
        if r.status_code in (429, 403, 999) or re.search(r"authwall|/login|/checkpoint", r.url):
            self.blocked.add(source)
            self.log(f"⚠️ {source} limite l'accès à ses pages d'offres : les offres suivantes de ce site "
                     "sont reportées à la prochaine recherche.")
            return RETRY
        if r.status_code in (404, 410):
            return EXPIRED
        if r.status_code != 200:
            return RETRY
        desc = description_from_page(r.text)
        return EXPIRED if not desc and EXPIRED_TEXT.search(r.text) else desc
