import random
from datetime import timedelta

from mailing import boucle
from mailing.envoi import ExpediteurConsole
from mailing.models import Destinataire
from mailing.variantes import objets_par_defaut

from conftest import MAINTENANT


def _peupler(base, campagne, combien=4):
    for i in range(combien):
        base.ajouter_destinataire(Destinataire(
            campagne_id=campagne.id, email=f"contact{i}@exemple{i}.fr",
            nom=f"Structure {i}", ville="Nantes", segment="notaires",
            score=90 - i))


def test_redaction_cree_un_brouillon_par_destinataire(base, reglages, campagne,
                                                      opposition):
    _peupler(base, campagne)
    bilan = boucle.rediger_lot(base, reglages, campagne, opposition,
                               limite=10, alea=random.Random(0), quand=MAINTENANT)
    assert bilan["rediges"] == 4
    for d in base.destinataires(campagne.id):
        messages = base.messages(d.id)
        assert len(messages) == 1
        assert messages[0]["statut"] == "brouillon"     # validation humaine requise


def test_un_lot_de_brouillons_repartit_les_objets(base, reglages, campagne,
                                                  opposition):
    """Sans repartition en cours de lot, l'A/B ne teste jamais rien."""
    _peupler(base, campagne, 6)
    boucle.rediger_lot(base, reglages, campagne, opposition, limite=6,
                       alea=random.Random(0), quand=MAINTENANT)
    objets = []
    for d in base.destinataires(campagne.id):
        objets.extend(m["objet"] for m in base.messages(d.id))
    # moins de brouillons que d'objets disponibles : aucun ne se repete
    assert len(set(objets)) == 6
    assert all(objets.count(o) == 1 for o in set(objets))

    # deuxieme lot : la repartition tient compte de ce qui existe deja
    for i in range(6, 12):
        base.ajouter_destinataire(Destinataire(
            campagne_id=campagne.id, email=f"contact{i}@exemple{i}.fr",
            nom=f"Structure {i}", score=50))
    boucle.rediger_lot(base, reglages, campagne, opposition, limite=6,
                       alea=random.Random(0), quand=MAINTENANT)
    objets = []
    for d in base.destinataires(campagne.id):
        objets.extend(m["objet"] for m in base.messages(d.id))
    disponibles = objets_par_defaut(campagne.nom, campagne.proposition, 1)
    comptes = [objets.count(o) for o in disponibles]
    assert sum(comptes) == 12                    # tout le monde a un objet
    assert max(comptes) - min(comptes) <= 1      # et le lot reste equilibre


def test_redaction_ecarte_les_adresses_en_opposition(base, reglages, campagne,
                                                     opposition):
    _peupler(base, campagne, 2)
    opposition.ajouter("contact0@exemple0.fr", "test")
    bilan = boucle.rediger_lot(base, reglages, campagne, opposition,
                               alea=random.Random(0), quand=MAINTENANT)
    assert bilan["ecartes"] == 1 and bilan["rediges"] == 1


def test_validation_automatique_si_demandee(base, reglages, campagne, opposition):
    reglages.validation_auto = True
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    dest = base.destinataires(campagne.id)[0]
    assert base.messages(dest.id)[0]["statut"] == "valide"


def _tout_valider(base, campagne):
    """Ce que fait le bouton « valider tous les brouillons » de l'interface."""
    for d in base.destinataires(campagne.id):
        for m in base.messages(d.id):
            if m["statut"] == "brouillon":
                base.maj_message(m["id"], statut="valide")


def test_envoi_respecte_le_quota_du_jour(base, reglages, campagne, opposition,
                                         tmp_path):
    reglages.quota_jour = 2
    _peupler(base, campagne, 4)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    expediteur = ExpediteurConsole(tmp_path / "boite")
    bilan = boucle.envoyer_lot(base, reglages, expediteur, opposition,
                               campagne.id, limite=10, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["envoyes"] == 2 and bilan["quota_atteint"]
    # deuxieme passage le meme jour : plus rien ne part
    bilan = boucle.envoyer_lot(base, reglages, expediteur, opposition,
                               campagne.id, limite=10, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["envoyes"] == 0 and bilan["quota_atteint"]


def test_rien_ne_part_hors_fenetre(base, reglages, campagne, opposition, tmp_path):
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    nuit = MAINTENANT.replace(hour=23)
    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, quand=nuit)
    assert bilan["hors_fenetre"] and bilan["envoyes"] == 0


def test_envoi_programme_la_relance_et_la_rattache(base, reglages, campagne,
                                                   opposition, tmp_path):
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    expediteur = ExpediteurConsole(tmp_path / "boite")
    boucle.envoyer_lot(base, reglages, expediteur, opposition, campagne.id,
                       quand=MAINTENANT, ignorer_fenetre=True)
    dest = base.destinataires(campagne.id)[0]
    assert dest.etape == 1
    assert dest.prochaine_action_le.startswith("2026-08-07")

    # trois jours plus tard : la relance est redigee puis envoyee, rattachee
    plus_tard = MAINTENANT + timedelta(days=3, hours=1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=plus_tard)
    _tout_valider(base, campagne)
    boucle.envoyer_lot(base, reglages, expediteur, opposition, campagne.id,
                       quand=plus_tard, ignorer_fenetre=True)
    messages = base.messages(dest.id)
    assert [m["etape"] for m in messages] == [1, 2]
    assert expediteur.envoyes[1]["In-Reply-To"] == expediteur.envoyes[0]["Message-ID"]


def test_message_non_conforme_est_bloque_avant_l_envoi(base, reglages, campagne,
                                                       opposition, tmp_path):
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    dest = base.destinataires(campagne.id)[0]
    message = base.messages(dest.id)[0]
    # quelqu'un supprime le bloc legal a la main
    base.maj_message(message["id"], corps="Bonjour, achetez mon logiciel.",
                     statut="valide")
    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["envoyes"] == 0 and bilan["bloques"] == 1
    assert base.message(message["id"])["statut"] == "erreur"


def test_opposition_de_derniere_minute_arrete_l_envoi(base, reglages, campagne,
                                                      opposition, tmp_path):
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    opposition.ajouter("contact0@exemple0.fr", "desinscription tardive")
    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["envoyes"] == 0 and bilan["ecartes"] == 1


def test_campagne_non_active_n_envoie_rien(base, reglages, campagne, opposition,
                                           tmp_path):
    base.maj_campagne(campagne.id, statut="pausee")
    _peupler(base, campagne, 1)
    boucle.rediger_lot(base, reglages, campagne, opposition,
                       alea=random.Random(0), quand=MAINTENANT)
    _tout_valider(base, campagne)
    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, quand=MAINTENANT,
                               ignorer_fenetre=True)
    assert bilan["envoyes"] == 0
