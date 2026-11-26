"""Dédoublonnage des offres. Lancer depuis la racine : python -m unittest discover -s tests"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)  # jobhunter.py lit config.yaml au chargement
sys.path.insert(0, ROOT)
import jobhunter as jh  # noqa: E402

# Les tests ne doivent jamais toucher tes comptes, quels que soient tes réglages : pas de boîte mail
# (config.yaml du projet) ni d'identifiants réels (.env du projet, chargé à l'import).
jh.CFG["email_alerts"] = {"enabled": False}
for _k in [k for k in os.environ if k.startswith(("FT_", "LLM_API", "IMAP_", "ADZUNA_", "TELEGRAM_"))]:
    del os.environ[_k]


def offer(i=None, title="Data Scientist F/H", company="", url="", source="france_travail"):
    o = {"source": source, "title": title, "company": company, "location": "75", "contract": "CDI",
         "salary": "", "url": url, "description": ""}
    if i is not None:
        o["id"] = str(i)
    return o


class Dedupe(unittest.TestCase):
    def setUp(self):
        self.tmp, self.cwd = tempfile.TemporaryDirectory(), os.getcwd()
        os.chdir(self.tmp.name)  # base offers.db jetable
        self.db = jh.init_db()

    def tearDown(self):
        self.db.close()
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def store(self, fp, url="", title="t", company="c"):
        self.db.execute("INSERT INTO offers (fp, title, company, location, url, score, verdict, resume, seen_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (fp, title, company, "l", url, 5, "", "", ""))
        self.db.commit()

    def test_meme_titre_sans_entreprise_mais_ids_differents(self):
        kept = jh.prefilter([offer(1), offer(2)], self.db)
        self.assertEqual(len(kept), 2)  # avant : la 2e offre était perdue

    def test_meme_offre_trouvee_par_deux_mots_cles(self):
        self.assertEqual(len(jh.prefilter([offer(1), offer(1)], self.db)), 1)

    def test_offre_deja_en_base(self):
        self.store("france_travail:1")
        kept = jh.prefilter([offer(1), offer(2)], self.db)
        self.assertEqual([o["id"] for o in kept], ["2"])

    def test_ancienne_empreinte_reconnue_par_url(self):
        self.store("data scientist f h|acme", url="https://x.fr/offre/9")
        kept = jh.prefilter([offer(9, company="Acme", url="https://x.fr/offre/9")], self.db)
        self.assertEqual(kept, [])  # déjà scorée avant la migration : pas de re-scoring

    def test_ancienne_empreinte_meme_titre_autre_url_pas_fusionnee(self):
        self.store("data scientist f h|acme", url="https://x.fr/offre/9")
        kept = jh.prefilter([offer(10, company="Acme", url="https://x.fr/offre/10")], self.db)
        self.assertEqual(len(kept), 1)

    def test_sans_id_retour_au_titre_et_entreprise(self):
        kept = jh.prefilter([offer(title="Data Scientist", company="ACME"),
                             offer(title="data  scientist", company="Acme")], self.db)
        self.assertEqual(len(kept), 1)

    def test_meme_poste_sur_deux_sources_garde_le_premier(self):
        ft = offer(1, title="Data Scientist H/F", company="Docaposte")
        hw = offer(85883, title="Data Scientist (F/H/X)", company="DOCAPOSTE", source="hellowork")
        logs = []
        kept = jh.prefilter([ft, hw], self.db, log=logs.append)
        self.assertEqual([o["source"] for o in kept], ["france_travail"])
        self.assertEqual(logs, ["1 offre(s) en double entre sources ignorée(s)"])

    def test_homonymes_de_la_meme_source_avec_entreprise(self):
        kept = jh.prefilter([offer(1, company="ACME"), offer(2, company="ACME")], self.db)
        self.assertEqual(len(kept), 2)  # deux postes réels (ex. deux villes) : pas de fusion

    def test_meme_poste_deja_en_base_via_une_autre_source(self):
        self.store("france_travail:5", title="Data Scientist Confirmé H/F", company="CNP Assurances")
        kept = jh.prefilter([offer(9, title="Data Scientist Confirme H/F", company="CNP assurances",
                                   source="hellowork")], self.db)
        self.assertEqual(kept, [])

    def test_sans_entreprise_pas_de_fusion_entre_sources(self):
        kept = jh.prefilter([offer(1, title="Data Scientist"), offer(2, title="Data Scientist", source="linkedin")],
                            self.db)
        self.assertEqual(len(kept), 2)  # offres anonymes : le titre seul ne suffit pas

    def test_ancienne_empreinte_ignoree_pour_les_doublons_entre_sources(self):
        self.store("data scientist|acme", title="Data Scientist", company="ACME")
        kept = jh.prefilter([offer(3, title="Data Scientist", company="ACME", source="linkedin")], self.db)
        self.assertEqual(len(kept), 1)  # source d'origine inconnue

    def test_empreinte_par_source(self):
        self.assertNotEqual(jh.fingerprint(offer(1)), jh.fingerprint(offer(1, source="adzuna")))


class Stockage(unittest.TestCase):
    def setUp(self):
        self.tmp, self.cwd = tempfile.TemporaryDirectory(), os.getcwd()
        os.chdir(self.tmp.name)

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def test_migration_ajoute_les_colonnes_a_une_ancienne_base(self):
        import sqlite3
        old = sqlite3.connect("offers.db")
        old.execute("CREATE TABLE offers (fp TEXT PRIMARY KEY, title TEXT, company TEXT, location TEXT, url TEXT, "
                    "score INTEGER, verdict TEXT, resume TEXT, seen_at TEXT)")
        old.execute("INSERT INTO offers (fp, title) VALUES ('a|b', 'Ancienne offre')")
        old.commit()
        old.close()
        db = jh.init_db()
        cols = {c[1] for c in db.execute("PRAGMA table_info(offers)")}
        self.assertTrue({"description", "contract", "salary", "letter"} <= cols)
        self.assertEqual(db.execute("SELECT title FROM offers").fetchone()[0], "Ancienne offre")  # rien de perdu
        db.close()

    def test_run_conserve_la_description_complete(self):
        o = offer(7, title="Data Scientist F/H", company="ACME", url="https://x.fr/7")
        o.update(description="Texte complet de l'offre. " * 300, salary="45 k€")
        res = {"score": 8, "verdict": "postuler", "points_forts": ["Python"], "manques": [], "resume": "ok"}
        saved = (jh.fetch_france_travail, jh.fetch_adzuna, jh.score_offer)
        jh.fetch_france_travail, jh.fetch_adzuna, jh.score_offer = (lambda log=print: [o]), (lambda: []), (lambda x: res)
        try:
            jh.CFG["llm"]["delay_seconds"] = 0
            jh.run(log=lambda m: None)
        finally:
            jh.fetch_france_travail, jh.fetch_adzuna, jh.score_offer = saved
        db = jh.init_db()
        desc, contract, salary = db.execute("SELECT description, contract, salary FROM offers").fetchone()
        self.assertEqual(desc, o["description"])  # complète, pas tronquée à 3500 caractères
        self.assertEqual((contract, salary), ("CDI", "45 k€"))


class AlertesEmail(unittest.TestCase):
    def setUp(self):
        self.tmp, self.cwd = tempfile.TemporaryDirectory(), os.getcwd()
        os.chdir(self.tmp.name)
        self.saved = (jh.fetch_france_travail, jh.fetch_adzuna, jh.fetch_email_alerts, jh.score_offer,
                      jh.CFG.get("email_alerts"), jh.CFG["llm"].get("delay_seconds"))

    def tearDown(self):
        (jh.fetch_france_travail, jh.fetch_adzuna, jh.fetch_email_alerts, jh.score_offer,
         jh.CFG["email_alerts"], jh.CFG["llm"]["delay_seconds"]) = self.saved
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def test_source_desactivee_par_defaut(self):
        jh.CFG["email_alerts"] = {"enabled": False}
        self.assertEqual(jh.fetch_email_alerts(log=self.fail), [])

    def test_run_inclut_les_alertes_et_ignore_les_doublons(self):
        ft = offer(1, title="Data Scientist H/F", company="Docaposte", url="https://ft/1")
        ft["description"] = "Description France Travail"
        double = offer(85883, title="Data Scientist (H/F)", company="Docaposte", source="hellowork",
                       url="https://www.hellowork.com/fr-fr/emplois/85883.html")
        neuve = offer(4494, title="AI Engineer", company="Mirakl", source="linkedin",
                      url="https://www.linkedin.com/jobs/view/4494/")
        res = {"score": 7, "verdict": "postuler", "points_forts": [], "manques": [], "resume": "ok"}
        jh.fetch_france_travail, jh.fetch_adzuna = (lambda log=print: [ft]), (lambda: [])
        jh.fetch_email_alerts, jh.score_offer = (lambda log=print: [double, neuve]), (lambda o: res)
        jh.CFG["llm"]["delay_seconds"] = 0
        logs = []
        import alerts
        with mock.patch.object(alerts, "DescriptionFetcher", lambda log: (lambda o: "Description de la page")):
            scored = jh.run(log=logs.append)
        self.assertEqual([o["fp"] for o in scored], ["france_travail:1", "linkedin:4494"])
        self.assertIn("1 offre(s) en double entre sources ignorée(s)", logs)
        rows = dict(jh.init_db().execute("SELECT fp, url FROM offers").fetchall())
        self.assertEqual(rows["linkedin:4494"], "https://www.linkedin.com/jobs/view/4494/")


    def test_description_recuperee_avant_la_notation(self):
        import alerts
        neuve = offer(4494, title="AI Engineer", company="Mirakl", source="linkedin",
                      url="https://www.linkedin.com/jobs/view/4494/")
        ft = offer(1, title="Data Scientist", company="ACME", url="https://ft/1")
        seen = []
        jh.fetch_france_travail, jh.fetch_adzuna = (lambda log=print: [ft]), (lambda: [])
        jh.fetch_email_alerts = lambda log=print: [neuve]
        jh.score_offer = lambda o: seen.append(o["description"]) or {"score": 6}
        jh.CFG["llm"]["delay_seconds"] = 0
        fetched = []

        class Fetcher:
            def __init__(self, log): pass
            def __call__(self, o):
                fetched.append(o["source"])
                return "Description de la page LinkedIn"
        with mock.patch.object(alerts, "DescriptionFetcher", Fetcher):
            jh.run(log=lambda m: None)
        self.assertEqual(fetched, ["linkedin"])  # France Travail a déjà sa description : pas de requête
        self.assertEqual(seen, ["", "Description de la page LinkedIn"])
        stored = jh.init_db().execute("SELECT description FROM offers WHERE fp='linkedin:4494'").fetchone()[0]
        self.assertEqual(stored, "Description de la page LinkedIn")  # re-notation possible ensuite

    def test_prompt_signale_l_absence_de_description(self):
        sent = []

        class R:
            status_code = 200
            def raise_for_status(self): pass
            def json(self): return {"choices": [{"message": {"content": '{"score": 4}'}}]}
        with mock.patch("requests.post", lambda *a, **kw: sent.append(kw["json"]) or R()):
            jh.score_offer(offer(1, title="AI Engineer", company="Mirakl"))
        self.assertIn("Description: (non disponible", sent[0]["messages"][1]["content"])

    def test_offre_expiree_non_notee(self):
        import alerts
        expiree = offer(1, title="AI Engineer", company="Mirakl", source="linkedin", url="https://li/1")
        jh.fetch_france_travail, jh.fetch_adzuna = (lambda log=print: []), (lambda: [])
        jh.fetch_email_alerts = lambda log=print: [expiree]
        jh.score_offer = lambda o: self.fail("une offre expirée ne doit pas être notée")
        logs = []
        with mock.patch.object(alerts, "DescriptionFetcher", lambda log: (lambda o: alerts.EXPIRED)):
            self.assertEqual(jh.run(log=logs.append), [])
        self.assertIn("1 offre(s) d'alertes email expirée(s), non notée(s)", logs)

    def test_page_bloquee_offre_reportee_puis_reprise(self):
        import alerts
        li = offer(7, title="AI Engineer", company="Mirakl", source="linkedin", url="https://li/7")
        jh.fetch_france_travail, jh.fetch_adzuna = (lambda log=print: []), (lambda: [])
        jh.fetch_email_alerts = lambda log=print: [dict(li)]
        jh.score_offer = lambda o: {"score": 7}
        jh.CFG["llm"]["delay_seconds"] = 0
        logs = []
        with mock.patch.object(alerts, "DescriptionFetcher", lambda log: (lambda o: alerts.RETRY)):
            self.assertEqual(jh.run(log=logs.append), [])
        self.assertTrue(any("1 offre(s) d'alertes email reportée(s)" in m for m in logs))
        self.assertEqual(jh.init_db().execute("SELECT COUNT(*) FROM offers").fetchone()[0], 0)  # pas enregistrée
        with mock.patch.object(alerts, "DescriptionFetcher", lambda log: (lambda o: "Description lue")):
            self.assertEqual([o["fp"] for o in jh.run(log=lambda m: None)], ["linkedin:7"])  # reprise ensuite

    def run_with(self, offers, per_source, fetcher=lambda o: "Description"):
        import alerts
        jh.fetch_france_travail = lambda log=print: [o for o in offers if o["source"] == "france_travail"]
        jh.fetch_adzuna = lambda: []
        jh.fetch_email_alerts = lambda log=print: [o for o in offers if o["source"] != "france_travail"]
        jh.score_offer = lambda o: {"score": 6}
        jh.CFG["llm"]["delay_seconds"] = 0
        saved_max = jh.CFG.get("max_scored_per_run")
        jh.CFG["max_scored_per_run"] = per_source
        self.logs, self.progress = [], []
        try:
            with mock.patch.object(alerts, "DescriptionFetcher", lambda log: fetcher):
                return jh.run(log=self.logs.append, on_offer=lambda i, n, o: self.progress.append((i, n)))
        finally:
            jh.CFG["max_scored_per_run"] = saved_max

    def test_limite_par_plateforme_et_alternance(self):
        offers = ([offer(i, title=f"FT {i}", company=f"A{i}") for i in range(4)]
                  + [offer(i, title=f"LI {i}", company=f"B{i}", source="linkedin", url=f"https://li/{i}") for i in range(3)]
                  + [offer(i, title=f"HW {i}", company=f"C{i}", source="hellowork", url=f"https://hw/{i}") for i in range(1)])
        scored = self.run_with(offers, per_source=2)
        self.assertEqual([o["title"] for o in scored], ["FT 0", "LI 0", "HW 0", "FT 1", "LI 1"])
        self.assertEqual(self.progress[-1], (5, 5))  # 2 FT + 2 LinkedIn + 1 HelloWork attendues
        self.assertTrue(any("France Travail 4, LinkedIn 3, HelloWork 1" in m and "2 notées par plateforme" in m
                            for m in self.logs))

    def test_offre_expiree_ou_reportee_ne_consomme_pas_le_quota(self):
        import alerts
        offers = [offer(i, title=f"LI {i}", company=f"B{i}", source="linkedin", url=f"https://li/{i}") for i in range(4)]
        verdicts = {"https://li/0": alerts.EXPIRED, "https://li/1": alerts.RETRY}
        scored = self.run_with(offers, per_source=2, fetcher=lambda o: verdicts.get(o["url"], "Description"))
        self.assertEqual([o["title"] for o in scored], ["LI 2", "LI 3"])

    def test_alternance_garde_l_ordre_de_chaque_source(self):
        a = [offer(i, source="france_travail") for i in range(3)]
        b = [offer(i, source="hellowork") for i in range(1)]
        mixed = jh.interleave(a + b)
        self.assertEqual([(o["source"], o["id"]) for o in mixed],
                         [("france_travail", "0"), ("hellowork", "0"), ("france_travail", "1"), ("france_travail", "2")])

class Lettre(unittest.TestCase):
    def test_nettoyage_balises_de_reflexion_et_markdown(self):
        brut = "<think>je réfléchis</think>\n```text\nObjet : Candidature\n\nMadame, Monsieur,\n```"
        self.assertEqual(jh.clean_letter(brut), "Objet : Candidature\n\nMadame, Monsieur,")


if __name__ == "__main__":
    unittest.main()
