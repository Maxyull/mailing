"""Parcours complet dans l'interface, sans reseau ni envoi reel."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mailing.web import app as module_web


@pytest.fixture
def client(tmp_path, monkeypatch, base_leads):
    monkeypatch.setattr(module_web, "CHEMIN_BASE", tmp_path / "mailing.db")
    monkeypatch.setattr(module_web, "CHEMIN_REGLAGES", tmp_path / "reglages.json")
    monkeypatch.setattr(module_web, "CHEMIN_OPPOSITION", tmp_path / "opposition.txt")
    monkeypatch.setattr(module_web, "CHEMIN_LEADS", base_leads)
    monkeypatch.setattr(module_web, "DOSSIER_BOITE_TEST", tmp_path / "boite-test")
    return TestClient(module_web.app)


def _creer_campagne(client) -> int:
    reponse = client.post("/campagnes", data={
        "nom": "Notaires Vendee", "segment": "notaires",
        "proposition": "L'outil retire les donnees personnelles avant l'IA",
        "objectif": "un appel de quinze minutes", "relances": "3,7",
        "quota_jour": 0}, follow_redirects=False)
    assert reponse.status_code == 303
    return int(reponse.headers["location"].split("/campagnes/")[1].split("?")[0])


def test_fermetures_enregistrees_depuis_la_page_campagne(client, tmp_path):
    from mailing.storage import Base

    identifiant = _creer_campagne(client)
    reponse = client.post(f"/campagnes/{identifiant}/fermetures",
                          data={"fermetures": "08-01:08-24"},
                          follow_redirects=False)
    assert reponse.status_code == 303

    base = Base(tmp_path / "mailing.db")
    assert base.campagne(identifiant).fermetures == "08-01:08-24"
    base.fermer()

    page = client.get(f"/campagnes/{identifiant}")
    assert "08-01:08-24" in page.text


def test_fermetures_illisibles_refusees_par_l_interface(client, tmp_path):
    from mailing.storage import Base

    identifiant = _creer_campagne(client)
    reponse = client.post(f"/campagnes/{identifiant}/fermetures",
                          data={"fermetures": "cet ete"},
                          follow_redirects=False)
    assert reponse.status_code == 303
    assert "format%20attendu" in reponse.headers["location"] \
        or "format attendu" in reponse.headers["location"]

    base = Base(tmp_path / "mailing.db")
    assert base.campagne(identifiant).fermetures == ""     # rien n'a ete ecrit
    base.fermer()


def test_accueil_affiche_l_etat(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "essai a blanc" in page.text          # aucun transport configure
    assert "quota" in page.text


def test_tableau_de_bord_sur_une_base_vide(client):
    """Le tableau de bord doit tenir debout avant le moindre envoi."""
    page = client.get("/")
    assert "Tableau de bord" in page.text
    assert "envoyes aujourd'hui" in page.text
    assert "Aucun envoi pour l'instant" in page.text
    assert "0 %" in page.text                    # taux de reponse, pas de division par zero


def test_tableau_de_bord_compte_ce_qui_est_parti(client, tmp_path, monkeypatch):
    from mailing.models import Message
    from mailing.storage import Base

    identifiant = _creer_campagne(client)
    client.post(f"/campagnes/{identifiant}/importer",
                data={"segments": "notaires", "score_min": 55, "limite": 3})

    base = Base(tmp_path / "mailing.db")
    dest = base.destinataires(identifiant)[0]
    message_id = base.creer_message(Message(destinataire_id=dest.id, etape=1,
                                            objet="Une question", corps="Corps"))
    base.marquer_envoye(message_id, "<a@exemple.fr>", "2026-08-04T10:00:00+00:00")
    base.fermer()

    page = client.get("/")
    assert "Activite des 14 derniers jours" in page.text
    assert "envoyes au total" in page.text
    assert "Aucun envoi pour l'instant" not in page.text


def test_les_reponses_a_traiter_remontent_en_haut(client, tmp_path):
    from mailing.models import Reponse
    from mailing.storage import Base

    identifiant = _creer_campagne(client)
    client.post(f"/campagnes/{identifiant}/importer",
                data={"segments": "notaires", "score_min": 55, "limite": 3})

    base = Base(tmp_path / "mailing.db")
    dest = base.destinataires(identifiant)[0]
    base.enregistrer_reponse(Reponse(
        destinataire_id=dest.id, recu_le="2026-08-05T09:00:00+00:00",
        expediteur=dest.email, objet="Re", extrait="Oui, ce sujet nous interesse",
        categorie="interesse"), imap_uid="1")
    base.fermer()

    page = client.get("/")
    assert "Ce qui attend votre reponse" in page.text
    assert "Oui, ce sujet nous interesse" in page.text


def test_parcours_import_redaction_validation(client):
    identifiant = _creer_campagne(client)

    page = client.get(f"/campagnes/{identifiant}")
    assert page.status_code == 200
    assert "Question rapide" in page.text        # variantes creees d'office

    client.post(f"/campagnes/{identifiant}/importer",
                data={"segments": "notaires", "score_min": 55, "limite": 10})
    page = client.get(f"/campagnes/{identifiant}")
    assert "contact@etude-alpha.fr" in page.text
    assert "marie.durand@etude-alpha.fr" not in page.text   # doublon de structure

    client.post(f"/campagnes/{identifiant}/rediger", data={"limite": 10})
    page = client.get(f"/campagnes/{identifiant}")
    assert "brouillon" in page.text

    lien = page.text.split('href="/messages/')[1].split('"')[0]
    page_message = client.get(f"/messages/{lien}")
    assert page_message.status_code == 200
    assert "Pour ne plus recevoir de message de ma part" in page_message.text

    client.post(f"/campagnes/{identifiant}/valider-tout")
    page = client.get(f"/campagnes/{identifiant}")
    assert "valide" in page.text


def test_message_modifie_a_la_main_ne_peut_pas_perdre_le_bloc_legal(client):
    identifiant = _creer_campagne(client)
    client.post(f"/campagnes/{identifiant}/importer",
                data={"segments": "notaires", "score_min": 55, "limite": 2})
    client.post(f"/campagnes/{identifiant}/rediger", data={"limite": 2})
    page = client.get(f"/campagnes/{identifiant}")
    message_id = page.text.split('href="/messages/')[1].split('"')[0]

    reponse = client.post(f"/messages/{message_id}", data={
        "action": "valider", "objet": "Une question",
        "corps": "Bonjour, achetez mon logiciel."}, follow_redirects=True)
    assert "envoi impossible" in reponse.text
    page = client.get(f"/messages/{message_id}")
    assert "bloquant" in page.text


def test_envoi_refuse_si_la_campagne_n_est_pas_active(client):
    identifiant = _creer_campagne(client)
    reponse = client.post(f"/campagnes/{identifiant}/envoyer",
                          data={"limite": 5}, follow_redirects=True)
    assert "campagne non active" in reponse.text


def test_desinscription_publique_inscrit_en_opposition(client, tmp_path):
    identifiant = _creer_campagne(client)
    client.post(f"/campagnes/{identifiant}/importer",
                data={"segments": "notaires", "score_min": 55, "limite": 5})
    reponse = client.post("/desinscription",
                          data={"email": "contact@etude-alpha.fr"},
                          follow_redirects=True)
    assert "vous ne recevrez plus rien" in reponse.text
    assert "contact@etude-alpha.fr" in \
        (tmp_path / "opposition.txt").read_text(encoding="utf-8")
    page = client.get(f"/campagnes/{identifiant}?filtre=desinscrit")
    assert "contact@etude-alpha.fr" in page.text


def test_reglages_enregistres_sans_secret(client, tmp_path):
    reponse = client.post("/reglages", data={
        "expediteur_nom": "Prenom Nom",
        "expediteur_email": "contact@exemple.fr",
        "fournisseur": "smtp", "smtp_hote": "ssl0.ovh.net", "smtp_port": "587",
        "quota_jour": "25", "ia_active": "1"}, follow_redirects=True)
    assert reponse.status_code == 200
    contenu = (tmp_path / "reglages.json").read_text(encoding="utf-8")
    assert '"quota_jour": 25' in contenu
    assert "mot_de_passe" not in contenu       # jamais de secret dans ce fichier
    # la configuration incomplete est signalee, pas silencieuse
    assert "mot de passe SMTP absent" in client.get("/").text


def test_le_formulaire_reprend_les_consignes_de_la_derniere_campagne(client):
    """Sinon chaque nouvelle campagne reperd les arbitrages deja tranches."""
    client.post("/campagnes", data={
        "nom": "Avocats", "consignes": "1. Jamais d'appel telephonique.",
        "relances": "3,7", "quota_jour": 0})
    page = client.get("/campagnes/nouvelle")
    assert page.status_code == 200
    assert "Jamais d&#39;appel telephonique." in page.text


def test_le_tableau_de_bord_ne_porte_pas_le_formulaire(client):
    """« Sans truc inutile » : la page d'accueil ne montre que des chiffres."""
    page = client.get("/")
    assert 'action="/campagnes"' not in page.text
    assert "/campagnes/nouvelle" in page.text


def test_pages_annexes(client):
    assert client.get("/reponses").status_code == 200
    assert client.get("/journal").status_code == 200
    assert client.get("/desinscription").status_code == 200
