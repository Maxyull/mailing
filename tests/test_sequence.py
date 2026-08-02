from datetime import timedelta

from mailing.sequence import apres_envoi, appliquer_reponse, echeance

from conftest import MAINTENANT


def test_relance_programmee_apres_le_premier_envoi(base, campagne, destinataire):
    assert apres_envoi(base, campagne, destinataire, MAINTENANT) == "relance_programmee"
    a_jour = base.destinataire(destinataire.id)
    assert a_jour.etape == 1
    assert a_jour.prochaine_action_le == echeance(MAINTENANT, 3)


def test_deuxieme_relance_a_sept_jours(base, campagne, destinataire):
    base.maj_destinataire(destinataire.id, etape=1)
    destinataire.etape = 1
    apres_envoi(base, campagne, destinataire, MAINTENANT)
    assert base.destinataire(destinataire.id).prochaine_action_le == \
        echeance(MAINTENANT, 7)


def test_sequence_terminee_apres_la_derniere_etape(base, campagne, destinataire):
    base.maj_destinataire(destinataire.id, etape=2)
    destinataire.etape = 2
    assert apres_envoi(base, campagne, destinataire, MAINTENANT) == "termine"
    a_jour = base.destinataire(destinataire.id)
    assert a_jour.statut == "termine" and a_jour.prochaine_action_le == ""


def test_une_reponse_arrete_tout(base, destinataire, opposition):
    assert appliquer_reponse(base, opposition, destinataire, "interesse") == "repondu"
    assert base.destinataire(destinataire.id).statut == "repondu"
    assert base.destinataire(destinataire.id).prochaine_action_le == ""


def test_desinscription_inscrit_en_liste_d_opposition(base, destinataire, opposition):
    appliquer_reponse(base, opposition, destinataire, "desinscription")
    assert opposition.contient(destinataire.email)
    assert base.destinataire(destinataire.id).statut == "desinscrit"


def test_rebond_definitif_sort_l_adresse_des_campagnes(base, destinataire,
                                                       opposition):
    appliquer_reponse(base, opposition, destinataire, "rebond")
    assert base.destinataire(destinataire.id).statut == "injoignable"
    assert opposition.contient(destinataire.email)


def test_absence_du_bureau_decale_sans_arreter(base, destinataire, opposition):
    assert appliquer_reponse(base, opposition, destinataire, "auto",
                             MAINTENANT) == "reporte"
    a_jour = base.destinataire(destinataire.id)
    assert a_jour.statut == "actif"
    assert a_jour.prochaine_action_le == echeance(MAINTENANT, 7)


def test_reponse_incomprise_met_en_pause_plutot_que_de_relancer(base, destinataire,
                                                                opposition):
    assert appliquer_reponse(base, opposition, destinataire, "inconnu") == "a_relire"
    assert base.destinataire(destinataire.id).statut == "repondu"


def test_echeance_calcule_bien_les_jours():
    assert echeance(MAINTENANT, 3) == \
        (MAINTENANT + timedelta(days=3)).isoformat(timespec="seconds")
