"""Parseurs des alertes email (LinkedIn, HelloWork), sur de vrais emails anonymisés (tests/fixtures/).
Lancer depuis la racine : python -m unittest discover -s tests"""
import email
import os
import re
import sys
import imaplib
import unittest
from datetime import date
from email import policy
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import alerts  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures")
KEYS = {"source", "id", "title", "company", "location", "contract", "salary", "url", "description"}


def raw(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def html(name):
    return alerts.html_of(email.message_from_bytes(raw(name), policy=policy.default))


class LinkedIn(unittest.TestCase):
    def setUp(self):
        self.offers = alerts.parse_message(raw("linkedin_1.eml"))

    def test_toutes_les_cartes(self):
        self.assertEqual([o["id"] for o in self.offers],
                         ["4494694175", "4494781976", "4478789764", "4493456168", "4486302870", "4494692140"])

    def test_champs_de_la_premiere_offre(self):
        self.assertEqual(self.offers[0], {
            "source": "linkedin", "id": "4494694175", "title": "Data Scientist (H/F)", "company": "Allianz France",
            "location": "Paris (Hybride)", "contract": "", "salary": "",
            "url": "https://www.linkedin.com/jobs/view/4494694175/", "description": ""})

    def test_titre_sans_le_reste_de_la_carte(self):
        for o in self.offers:
            self.assertNotIn("·", o["title"])
            self.assertNotIn("Recrutement actif", o["title"])
        self.assertEqual(self.offers[5]["company"], "Ministère de l'Europe et des Affaires étrangères")

    def test_secours_si_le_gabarit_change(self):
        h = html("linkedin_1.eml").replace('data-test-id="job-card"', "")
        self.assertEqual(alerts.parse_linkedin(h), [])
        secours = alerts.parse_linkedin_fallback(h)
        self.assertEqual([o["id"] for o in secours], [o["id"] for o in self.offers])
        self.assertEqual(secours[0]["title"], "Data Scientist (H/F)")


class HelloWork(unittest.TestCase):
    def setUp(self):
        self.offers = alerts.parse_message(raw("hellowork_1.eml"))

    def test_toutes_les_cartes_des_deux_sections(self):
        self.assertEqual(len(self.offers), 16)  # 7 « nouvelles offres » + 9 « on a pensé à vous »
        self.assertEqual(self.offers[0]["id"], "85595397")
        self.assertEqual(self.offers[-1]["id"], "82666447")

    def test_champs_de_la_premiere_offre(self):
        self.assertEqual(self.offers[0], {
            "source": "hellowork", "id": "85595397", "title": "Data Integrity Pharma H/F", "company": "HOUSE OF ABY",
            "location": "Paris 8e - 75", "contract": "CDI", "salary": "35 000 € / an",
            "url": "https://www.hellowork.com/fr-fr/emplois/85595397.html", "description": ""})

    def test_entreprise_sans_badge_ni_salaire(self):
        o = next(o for o in self.offers if o["id"] == "85607534")  # carte avec « Super recruteur »
        self.assertEqual((o["company"], o["salary"]), ("Consort Group", "70 000 - 75 000 € / an"))
        o = next(o for o in self.offers if o["id"] == "85887547")  # carte sans salaire
        self.assertEqual((o["company"], o["location"], o["salary"]), ("Start People", "Meudon - 92", ""))

    def test_lien_de_suivi_decode(self):
        h = html("hellowork_1.eml")
        href = re.search(r'href="(https://emails\.hellowork\.com/clic/[^"]+)"[^>]*>\s*Data Integrity', h).group(1)
        self.assertTrue(alerts.hellowork_target(href).startswith("https://www.hellowork.com/fr-fr/emplois/85595397.html"))
        self.assertEqual(alerts.hellowork_target("https://emails.hellowork.com/clic/x/1/ab/%%%"), "")

    def test_secours_si_le_gabarit_change(self):
        h = html("hellowork_1.eml").replace("bg-dark-cards", "autre-classe")
        self.assertEqual(alerts.parse_hellowork(h), [])
        secours = alerts.parse_hellowork_fallback(h)
        self.assertEqual([o["id"] for o in secours], [o["id"] for o in self.offers])
        self.assertEqual(secours[0]["title"], "Data Integrity Pharma H/F")


class Aiguillage(unittest.TestCase):
    def test_format_commun_et_urls_propres(self):
        for name in ("linkedin_1.eml", "hellowork_1.eml"):
            for o in alerts.parse_message(raw(name)):
                self.assertEqual(set(o), KEYS)
                self.assertTrue(o["title"] and o["id"].isdigit())
                self.assertNotIn("?", o["url"])  # aucun paramètre de suivi
                self.assertNotIn("anonyme", o["url"])

    def test_expediteur_inconnu(self):
        r = raw("linkedin_1.eml").replace(b"jobalerts-noreply@linkedin.com", b"pirate@example.com")
        self.assertEqual(alerts.parse_message(r), [])

    def test_mode_degrade_signale(self):
        msg = email.message_from_bytes(raw("linkedin_1.eml"), policy=policy.default)
        part = msg.get_body(preferencelist=("html",))
        part.set_content(part.get_content().replace('data-test-id="job-card"', ""), subtype="html")
        logs = []
        offers = alerts.parse_message(msg.as_bytes(), log=logs.append)
        self.assertEqual(len(offers), 6)
        self.assertEqual(len(logs), 1)
        self.assertIn("mode dégradé", logs[0])



class FakeImap:
    """Faux serveur IMAP : chaque expéditeur a une liste d'emails (bytes). Garde la trace des appels."""
    boxes, calls, refuse_login, folders = {}, [], False, {"INBOX"}

    def __init__(self, host, timeout=None):
        FakeImap.calls.append(("connect", host))

    def login(self, user, password):
        FakeImap.calls.append(("login", user, password))
        if FakeImap.refuse_login:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, folder, readonly=False):
        FakeImap.calls.append(("select", folder, readonly))
        return ("OK" if folder.strip('"') in FakeImap.folders else "NO"), [b""]

    def uid(self, cmd, *args):
        FakeImap.calls.append((cmd, *args))
        if cmd == "search":
            sender = args[2].strip('"')
            n = len(FakeImap.boxes.get(sender, []))
            return "OK", [" ".join(f"{sender}#{i}" for i in range(n)).encode()]
        sender, i = args[0].decode().split("#")
        return "OK", [(b"1 (BODY[] {9})", FakeImap.boxes[sender][int(i)]), b")"]

    def logout(self):
        FakeImap.calls.append(("logout",))


CFG = {"imap_host": "imap.example.com", "folder": "INBOX", "since_days": 7,
       "senders": ["jobalerts-noreply@linkedin.com", "notification@emails.hellowork.com"]}
CREDS = {"IMAP_USER": "moi@example.com", "IMAP_PASSWORD": "abcd efgh ijkl mnop"}


@mock.patch("imaplib.IMAP4_SSL", FakeImap)
class Boite(unittest.TestCase):
    def setUp(self):
        FakeImap.boxes = {"jobalerts-noreply@linkedin.com": [raw("linkedin_1.eml"), raw("linkedin_1.eml")],
                          "notification@emails.hellowork.com": [raw("hellowork_1.eml")]}
        FakeImap.calls, FakeImap.refuse_login, FakeImap.folders = [], False, {"INBOX"}
        self.logs = []

    def fetch(self, cfg=CFG, env=CREDS):
        with mock.patch.dict(os.environ, env, clear=False):
            for k in {"IMAP_USER", "IMAP_PASSWORD"} - set(env):
                os.environ.pop(k, None)
            return alerts.fetch_email_alerts(cfg, log=self.logs.append)

    def test_lit_les_deux_sites_sans_doublons(self):
        offers = self.fetch()
        self.assertEqual(len(offers), 6 + 16)  # le même email LinkedIn reçu deux fois ne double pas les offres
        self.assertEqual({o["source"] for o in offers}, {"linkedin", "hellowork"})
        self.assertIn("22 offres lues dans 3 email(s)", self.logs[-1])

    def test_lecture_seule_sans_marquer_comme_lu(self):
        self.fetch()
        self.assertIn(("select", '"INBOX"', True), FakeImap.calls)
        fetches = [c for c in FakeImap.calls if c[0] == "fetch"]
        self.assertTrue(fetches and all(c[2] == "(BODY.PEEK[])" for c in fetches))
        self.assertEqual(FakeImap.calls[-1], ("logout",))

    def test_mot_de_passe_sans_espaces_et_recherche_par_expediteur(self):
        self.fetch()
        self.assertIn(("login", "moi@example.com", "abcdefghijklmnop"), FakeImap.calls)
        searches = [c for c in FakeImap.calls if c[0] == "search"]
        self.assertEqual([c[3] for c in searches], ['"jobalerts-noreply@linkedin.com"', '"notification@emails.hellowork.com"'])
        self.assertTrue(all(c[4] == "SINCE" for c in searches))

    def test_espaces_insecables_du_mot_de_passe_copie(self):
        self.fetch(env={**CREDS, "IMAP_PASSWORD": "abcd\xa0efgh\u202fijkl mnop"})
        self.assertIn(("login", "moi@example.com", "abcdefghijklmnop"), FakeImap.calls)

    def test_caractere_non_ascii_signale_sans_planter(self):
        self.assertEqual(self.fetch(env={**CREDS, "IMAP_PASSWORD": "abcdéfgh"}), [])
        self.assertIn("caractère inattendu", self.logs[0])
        self.assertEqual(FakeImap.calls, [])

    def test_identifiants_manquants(self):
        self.assertEqual(self.fetch(env={}), [])
        self.assertIn("manquants", self.logs[0])
        self.assertEqual(FakeImap.calls, [])  # aucune connexion tentée

    def test_connexion_refusee(self):
        FakeImap.refuse_login = True
        self.assertEqual(self.fetch(), [])
        self.assertIn("mot de passe d'application", self.logs[0])

    def test_dossier_introuvable(self):
        self.assertEqual(self.fetch(cfg={**CFG, "folder": "Emplois"}), [])
        self.assertIn("« Emplois » introuvable", self.logs[0])

    def test_serveur_injoignable(self):
        with mock.patch("imaplib.IMAP4_SSL", side_effect=OSError("nodename nor servname provided")):
            self.assertEqual(self.fetch(), [])
        self.assertIn("injoignable", self.logs[0])

    def test_date_imap_independante_de_la_langue(self):
        self.assertEqual(alerts.imap_date(date(2026, 3, 5)), "05-Mar-2026")



def page(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


class DescriptionPage(unittest.TestCase):
    def test_hellowork_via_le_bloc_jobposting(self):
        d = alerts.description_from_page(page("page_hellowork.html"))
        self.assertTrue(d.startswith("Les missions du poste\nHOUSE OF ABY"))
        self.assertGreater(len(d), 3000)
        self.assertNotIn("<", d)

    def test_linkedin_via_le_bloc_de_description(self):
        d = alerts.description_from_page(page("page_linkedin.html"))
        self.assertTrue(d.startswith("Contexte\n\nAllianz France, depuis 2016"))
        self.assertIn("\n• Assurer l’implémentation de projets Data", d)

    def test_page_sans_description(self):
        self.assertEqual(alerts.description_from_page("<html><body><p>Offre expirée</p></body></html>"), "")

    def test_texte_lisible(self):
        self.assertEqual(alerts.html_to_text("<p>Missions&nbsp;:</p><ul><li>RAG</li><li>NLP</li></ul>Fin<br>ici"),
                         "Missions :\n• RAG\n• NLP\n\nFin\nici")


class FakeResponse:
    def __init__(self, status=200, text="", url="https://www.hellowork.com/fr-fr/emplois/1.html"):
        self.status_code, self.text, self.url = status, text, url


class FakeSession:
    def __init__(self, *responses):
        self.responses, self.urls, self.headers = list(responses), [], {}

    def get(self, url, timeout=None):
        self.urls.append(url)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Recuperation(unittest.TestCase):
    HW = {"source": "hellowork", "url": "https://www.hellowork.com/fr-fr/emplois/1.html"}
    LI = {"source": "linkedin", "url": "https://www.linkedin.com/jobs/view/1/"}

    def fetcher(self, *responses):
        self.logs = []
        self.session = FakeSession(*responses)
        return alerts.DescriptionFetcher(log=self.logs.append, pause=0, session=self.session)

    def test_description_recuperee_avec_un_user_agent_honnete(self):
        f = self.fetcher(FakeResponse(text=page("page_hellowork.html")))
        self.assertTrue(f(self.HW).startswith("Les missions du poste"))
        self.assertIn("JobHunter", self.session.headers["User-Agent"])

    def test_offre_expiree_sans_bloquer_le_site(self):
        f = self.fetcher(FakeResponse(404), FakeResponse(text=page("page_hellowork.html")))
        self.assertIs(f(self.HW), alerts.EXPIRED)
        self.assertTrue(f(self.HW))
        self.assertEqual(self.logs, [])

    def test_page_hellowork_offre_plus_disponible(self):
        vide = "<html><h1>Responsible ai Engineer</h1><p>Cette offre d'emploi chez ACME n'est plus disponible</p></html>"
        f = self.fetcher(FakeResponse(text=vide), FakeResponse(500))
        self.assertIs(f(self.HW), alerts.EXPIRED)
        self.assertIs(f(self.HW), alerts.RETRY)  # erreur serveur : à reprendre, pas expirée

    def test_page_lue_sans_description_reconnue(self):
        f = self.fetcher(FakeResponse(text="<html><p>Nouveau gabarit</p></html>"))
        self.assertEqual(f(self.HW), "")  # notée quand même, avec la mention « non disponible »

    def test_site_qui_limite_mis_de_cote_jusqu_a_la_fin(self):
        f = self.fetcher(FakeResponse(429))
        self.assertIs(f(self.LI), alerts.RETRY)
        self.assertIs(f(self.LI), alerts.RETRY)  # aucune nouvelle requête vers ce site
        self.assertEqual(len(self.session.urls), 1)
        self.assertEqual(len(self.logs), 1)

    def test_page_de_connexion_linkedin(self):
        f = self.fetcher(FakeResponse(200, "<html></html>", url="https://www.linkedin.com/authwall?trk=x"),
                         FakeResponse(text=page("page_hellowork.html")))
        self.assertIs(f(self.LI), alerts.RETRY)
        self.assertIn("linkedin", self.logs[0])
        self.assertTrue(f(self.HW))  # les autres sites continuent

    def test_erreur_reseau_ponctuelle(self):
        import requests
        f = self.fetcher(requests.ConnectionError("x"), FakeResponse(text=page("page_linkedin.html")))
        self.assertIs(f(self.LI), alerts.RETRY)
        self.assertTrue(f(self.LI))

    def test_autres_sources_ignorees(self):
        f = self.fetcher()
        self.assertEqual(f({"source": "france_travail", "url": "https://ft/1"}), "")
        self.assertEqual(self.session.urls, [])


if __name__ == "__main__":
    unittest.main()
