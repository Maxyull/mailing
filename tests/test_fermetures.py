"""Fermetures annuelles d'une campagne : le segment ne lit pas ses courriels.

Deux effets a garantir separement, parce qu'ils couvrent deux trous differents :

- les echeances de relance ne tombent jamais dans une fermeture ;
- pendant une fermeture, rien n'est redige et rien n'est envoye, ce qui est le
  seul moyen d'attraper le premier contact (`prochaine_action_le` vide, donc
  toujours du au sens de `a_rediger` et `a_envoyer`).
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from mailing import boucle
from mailing.envoi import ExpediteurConsole
from mailing.models import Campagne, analyser_fermetures
from mailing.sequence import (apres_envoi, appliquer_reponse, echeance,
                              echeance_campagne, fermeture_en_cours,
                              reouverture, reporter_hors_fermeture)

from conftest import MAINTENANT

AOUT = "08-01:08-24"


def _le(annee, mois, jour, heure=10) -> datetime:
    return datetime(annee, mois, jour, heure, tzinfo=timezone.utc)


# --- lecture du champ ---------------------------------------------------
def test_champ_vide_ne_ferme_rien():
    assert analyser_fermetures("") == ([], [])
    assert Campagne(nom="X").periodes_fermeture() == []


def test_plusieurs_periodes_et_espaces_superflus():
    periodes, erreurs = analyser_fermetures(" 08-01:08-24 , 12-20:01-05 ")
    assert erreurs == []
    assert periodes == [((8, 1), (8, 24)), ((12, 20), (1, 5))]


@pytest.mark.parametrize("mauvais", [
    "aout", "08-01", "08-01:08", "8-1:8-24", "13-01:13-05", "02-30:03-01",
])
def test_valeur_illisible_est_signalee(mauvais):
    periodes, erreurs = analyser_fermetures(mauvais)
    assert periodes == [] and len(erreurs) == 1


def test_le_29_fevrier_est_accepte_a_la_saisie():
    """Le champ se repete chaque annee : refuser le 29 fevrier serait faux."""
    periodes, erreurs = analyser_fermetures("02-29:03-02")
    assert erreurs == [] and periodes == [((2, 29), (3, 2))]


def test_un_morceau_invalide_n_emporte_pas_les_autres():
    """Le moteur ignore l'illisible plutot que d'interrompre un envoi."""
    campagne = Campagne(nom="X", fermetures="08-01:08-24,n'importe quoi")
    assert campagne.periodes_fermeture() == [((8, 1), (8, 24))]


# --- dans la periode ou non --------------------------------------------
def test_bornes_incluses_et_reouverture_le_lendemain():
    campagne = Campagne(nom="X", fermetures=AOUT)
    assert fermeture_en_cours(campagne, _le(2026, 8, 1)) is not None    # 1er jour
    assert fermeture_en_cours(campagne, _le(2026, 8, 24)) is not None   # dernier
    assert fermeture_en_cours(campagne, _le(2026, 7, 31)) is None
    assert fermeture_en_cours(campagne, _le(2026, 8, 25)) is None


def test_periode_de_fin_d_annee_franchit_le_1er_janvier():
    campagne = Campagne(nom="X", fermetures="12-20:01-05")
    assert fermeture_en_cours(campagne, _le(2026, 12, 24)) is not None
    assert fermeture_en_cours(campagne, _le(2027, 1, 3)) is not None
    assert fermeture_en_cours(campagne, _le(2026, 12, 19)) is None
    assert fermeture_en_cours(campagne, _le(2027, 1, 6)) is None


def test_reouverture_apres_le_nouvel_an_tombe_l_annee_suivante():
    """Depuis decembre, la fin de periode est en janvier de l'annee d'apres."""
    assert reouverture(_le(2026, 12, 24), (12, 20), (1, 5)).date().isoformat() \
        == "2027-01-06"
    # Depuis janvier, la meme periode se termine dans l'annee courante.
    assert reouverture(_le(2027, 1, 3), (12, 20), (1, 5)).date().isoformat() \
        == "2027-01-06"


def test_reouverture_garde_l_heure_de_l_echeance():
    quand = _le(2026, 8, 12, heure=7)
    assert reouverture(quand, (8, 1), (8, 24)).hour == 7


def test_29_fevrier_configure_se_replie_sur_le_28():
    """2027 n'est pas bissextile : la fermeture doit quand meme se terminer."""
    assert reouverture(_le(2027, 3, 1), (2, 20), (2, 29)).date().isoformat() \
        == "2027-03-01"


# --- report d'une echeance ---------------------------------------------
def test_echeance_hors_fermeture_reste_intacte():
    campagne = Campagne(nom="X", fermetures=AOUT)
    quand = _le(2026, 6, 1)
    assert reporter_hors_fermeture(campagne, quand) == quand


def test_echeance_dans_la_fermeture_est_repoussee_apres():
    campagne = Campagne(nom="X", fermetures=AOUT)
    repousse = reporter_hors_fermeture(campagne, _le(2026, 8, 11))
    assert repousse.date().isoformat() == "2026-08-25"


def test_deux_fermetures_collees_s_enchainent():
    campagne = Campagne(nom="X", fermetures="08-01:08-15,08-16:08-31")
    repousse = reporter_hors_fermeture(campagne, _le(2026, 8, 5))
    assert repousse.date().isoformat() == "2026-09-01"


def test_fermeture_toute_l_annee_ne_boucle_pas_sans_fin():
    """Erreur de saisie : on rend la date, la garde a l'envoi bloquera."""
    campagne = Campagne(nom="X", fermetures="01-01:12-31")
    quand = _le(2026, 8, 11)
    assert reporter_hors_fermeture(campagne, quand) is not None


def test_echeance_campagne_sans_fermeture_vaut_l_echeance_simple():
    campagne = Campagne(nom="X")
    assert echeance_campagne(campagne, MAINTENANT, 3) == echeance(MAINTENANT, 3)


# --- effet sur la sequence ---------------------------------------------
def test_relance_programmee_saute_la_fermeture(base, destinataire):
    """J+3 depuis le 4 aout tomberait le 7 : la fermeture le repousse au 25."""
    campagne = Campagne(nom="Notaires", relances="3,7", statut="active",
                        fermetures=AOUT)
    campagne.id = base.creer_campagne(campagne)
    base.maj_destinataire(destinataire.id, etape=0)
    apres_envoi(base, campagne, destinataire, MAINTENANT)
    prochaine = base.destinataire(destinataire.id).prochaine_action_le
    assert prochaine.startswith("2026-08-25")


def test_absence_du_bureau_ne_retombe_pas_dans_la_fermeture(base, campagne,
                                                            destinataire,
                                                            opposition):
    """Le report forfaitaire de 7 jours tombait au 11/08, en pleine fermeture."""
    base.maj_campagne(campagne.id, fermetures=AOUT)
    assert appliquer_reponse(base, opposition, destinataire, "auto",
                             MAINTENANT) == "reporte"
    a_jour = base.destinataire(destinataire.id)
    assert a_jour.statut == "actif"
    assert a_jour.prochaine_action_le.startswith("2026-08-25")


def test_absence_du_bureau_hors_fermeture_garde_les_sept_jours(base, campagne,
                                                               destinataire,
                                                               opposition):
    """Sans fermeture declaree, le comportement d'avant ne change pas."""
    appliquer_reponse(base, opposition, destinataire, "auto", MAINTENANT)
    assert base.destinataire(destinataire.id).prochaine_action_le == \
        echeance(MAINTENANT, 7)


# --- gardes sur la redaction et l'envoi --------------------------------
def _peupler(base, campagne, combien=2):
    from mailing.models import Destinataire
    for i in range(combien):
        d = Destinataire(campagne_id=campagne.id, email=f"c{i}@exemple.fr",
                         nom=f"Cabinet {i}", segment="notaires", score=70)
        d.id = base.ajouter_destinataire(d)


def _tout_valider(base, campagne):
    for d in base.destinataires(campagne.id):
        for m in base.messages(d.id):
            if m["statut"] == "brouillon":
                base.maj_message(m["id"], statut="valide")


def test_pendant_une_fermeture_aucun_brouillon_n_est_redige(base, reglages,
                                                            campagne, opposition):
    base.maj_campagne(campagne.id, fermetures=AOUT)
    campagne.fermetures = AOUT
    _peupler(base, campagne)
    bilan = boucle.rediger_lot(base, reglages, campagne, opposition,
                               alea=random.Random(0), quand=MAINTENANT)
    assert bilan["fermeture"] is True and bilan["rediges"] == 0
    assert bilan["reprise_le"] == "2026-08-25"


def test_le_premier_contact_est_retenu_par_la_fermeture(base, reglages, campagne,
                                                        opposition, tmp_path):
    """Le cas que le calcul d'echeance ne peut pas couvrir : etape 1, echeance
    vide, donc toujours due. Sans la garde, tout le stock valide partirait."""
    _peupler(base, campagne)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    base.maj_campagne(campagne.id, fermetures=AOUT)

    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["fermeture"] is True and bilan["envoyes"] == 0
    assert "reprise le 2026-08-25" in " ".join(bilan["details"])


def test_un_envoi_global_respecte_la_fermeture_d_une_campagne(base, reglages,
                                                              campagne,
                                                              opposition,
                                                              tmp_path):
    """Sans campagne visee, la verification doit se faire message par message,
    sinon `python -m mailing envoyer` traverse la fermeture."""
    _peupler(base, campagne)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    base.maj_campagne(campagne.id, fermetures=AOUT)

    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne_id=None, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["envoyes"] == 0
    assert bilan["fermeture"] is True and bilan["ignores_fermeture"] == 2


def test_hors_fermeture_l_envoi_repart_normalement(base, reglages, campagne,
                                                   opposition, tmp_path):
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    base.maj_campagne(campagne.id, fermetures=AOUT)

    apres = MAINTENANT + timedelta(days=21)      # 25 aout
    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, quand=apres,
                               ignorer_fenetre=True)
    assert bilan["fermeture"] is False and bilan["envoyes"] == 1


# --- persistance -------------------------------------------------------
def test_les_fermetures_survivent_a_un_aller_retour_en_base(base):
    c = Campagne(nom="Experts", fermetures=AOUT)
    c.id = base.creer_campagne(c)
    assert base.campagne(c.id).fermetures == AOUT
    base.maj_campagne(c.id, fermetures="12-20:01-05")
    assert base.campagne(c.id).periodes_fermeture() == [((12, 20), (1, 5))]
    base.maj_campagne(c.id, fermetures="")
    assert base.campagne(c.id).periodes_fermeture() == []
