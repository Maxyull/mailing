from mailing.models import Destinataire, Message, Reponse, Variante
from mailing.storage import emails_connus

from conftest import MAINTENANT


def test_campagne_sans_relance_relue_sans_relance(base):
    """Une valeur vide ne doit pas retomber sur le defaut : sinon une campagne
    voulue en un seul envoi en fait trois."""
    from mailing.models import Campagne
    unique = Campagne(nom="Un seul envoi", relances="")
    unique.id = base.creer_campagne(unique)
    relue = base.campagne(unique.id)
    assert relue.relances == ""
    assert relue.jours_relance() == []
    assert relue.nb_etapes == 1
    # une valeur renseignee est evidemment conservee
    base.maj_campagne(unique.id, relances="2,5,9")
    assert base.campagne(unique.id).nb_etapes == 4


def test_pas_deux_fois_la_meme_adresse_dans_une_campagne(base, campagne):
    d = Destinataire(campagne_id=campagne.id, email="Contact@Exemple.fr")
    assert base.ajouter_destinataire(d) is not None
    doublon = Destinataire(campagne_id=campagne.id, email="contact@exemple.fr")
    assert base.ajouter_destinataire(doublon) is None
    assert emails_connus(base, ["CONTACT@exemple.fr"]) == {"contact@exemple.fr"}


def test_file_de_redaction_ignore_ce_qui_a_deja_un_brouillon(base, campagne,
                                                             destinataire):
    horodat = MAINTENANT.isoformat(timespec="seconds")
    assert [d.id for d in base.a_rediger(campagne.id, 3, horodat)] == [destinataire.id]
    base.creer_message(Message(destinataire_id=destinataire.id, etape=1,
                               objet="Objet", corps="Corps"))
    assert base.a_rediger(campagne.id, 3, horodat) == []


def test_file_d_envoi_exige_campagne_active_et_message_valide(base, campagne,
                                                              destinataire):
    horodat = MAINTENANT.isoformat(timespec="seconds")
    message_id = base.creer_message(Message(destinataire_id=destinataire.id,
                                            etape=1, objet="Objet", corps="Corps"))
    assert base.a_envoyer(campagne.id, horodat) == []      # encore brouillon
    base.maj_message(message_id, statut="valide")
    assert len(base.a_envoyer(campagne.id, horodat)) == 1
    base.maj_campagne(campagne.id, statut="pausee")
    assert base.a_envoyer(campagne.id, horodat) == []


def test_echeance_future_retient_l_envoi(base, campagne, destinataire):
    horodat = MAINTENANT.isoformat(timespec="seconds")
    message_id = base.creer_message(Message(destinataire_id=destinataire.id,
                                            etape=1, objet="Objet", corps="Corps"))
    base.maj_message(message_id, statut="valide")
    base.maj_destinataire(destinataire.id, prochaine_action_le="2099-01-01T00:00:00+00:00")
    assert base.a_envoyer(campagne.id, horodat) == []


def test_arret_de_sequence_annule_les_brouillons(base, destinataire):
    message_id = base.creer_message(Message(destinataire_id=destinataire.id,
                                            etape=1, objet="Objet", corps="Corps"))
    base.arreter_sequence(destinataire.id, "desinscrit", "test")
    assert base.message(message_id)["statut"] == "rejete"
    assert base.destinataire(destinataire.id).statut == "desinscrit"


def test_quota_du_jour_compte_les_envois(base, destinataire):
    message_id = base.creer_message(Message(destinataire_id=destinataire.id,
                                            etape=1, objet="Objet", corps="Corps"))
    base.marquer_envoye(message_id, "<abc@exemple.fr>", "2026-08-04T10:00:00+00:00")
    assert base.envois_du_jour("2026-08-04") == 1
    assert base.envois_du_jour("2026-08-05") == 0
    assert base.envois_du_jour_campagne("2026-08-04", destinataire.campagne_id) == 1


def test_stats_variantes_ignorent_les_reponses_automatiques(base, campagne,
                                                            destinataire):
    variante = Variante(campagne_id=campagne.id, etape=1, objet="Une question")
    variante.id = base.ajouter_variante(variante)
    message_id = base.creer_message(Message(destinataire_id=destinataire.id, etape=1,
                                            variante_id=variante.id,
                                            objet=variante.objet, corps="Corps"))
    base.marquer_envoye(message_id, "<abc@exemple.fr>", "2026-08-04T10:00:00+00:00")
    base.enregistrer_reponse(Reponse(destinataire_id=destinataire.id,
                                     message_id=message_id, recu_le="2026-08-05",
                                     expediteur="x@y.fr", objet="Absent",
                                     extrait="absent du bureau", categorie="auto"),
                             imap_uid="1")
    stats = base.stats_variantes(campagne.id)[0]
    assert stats["envois"] == 1 and stats["reponses"] == 0
    base.enregistrer_reponse(Reponse(destinataire_id=destinataire.id,
                                     message_id=message_id, recu_le="2026-08-06",
                                     expediteur="x@y.fr", objet="Re",
                                     extrait="ok", categorie="interesse"),
                             imap_uid="2")
    stats = base.stats_variantes(campagne.id)[0]
    assert stats["reponses"] == 1 and stats["interesses"] == 1


def test_reponse_deja_relevee_n_est_pas_dupliquee(base, destinataire):
    reponse = Reponse(destinataire_id=destinataire.id, recu_le="2026-08-05",
                      expediteur="x@y.fr", objet="Re", extrait="ok")
    assert base.enregistrer_reponse(reponse, imap_uid="42") is not None
    assert base.enregistrer_reponse(reponse, imap_uid="42") is None
