from mailing.models import Message
from mailing.reponses import (classer, classer_regles, nettoyer_citation,
                              relever)


def test_regles_sures_sans_ia():
    assert classer_regles("mailer-daemon@fai.fr", "Undelivered Mail",
                          "")[0] == "rebond"
    assert classer_regles("x@y.fr", "Re: question", "STOP")[0] == "desinscription"
    assert classer_regles("x@y.fr", "Absent du bureau",
                          "Je suis absent jusqu'au 20.")[0] == "auto"
    assert classer_regles("x@y.fr", "Re", "Non merci, sans suite.")[0] == "pas_interesse"
    assert classer_regles("x@y.fr", "Re", "Ca m'interesse, appelez-moi.")[0] == "interesse"
    assert classer_regles("x@y.fr", "Re", "Bonjour, bien recu.")[0] == "inconnu"


def test_desinscription_prioritaire_sur_l_ia(client_factice):
    client = client_factice(sortie='{"categorie": "interesse", "confiance": 1}')
    categorie, _ = classer("x@y.fr", "Re", "Merci de ne plus me contacter",
                           client=client, modele="modele")
    assert categorie == "desinscription"
    assert client.appels == []          # le modele n'a meme pas ete appele


def test_ia_appelee_seulement_sur_les_cas_ambigus(client_factice):
    client = client_factice(sortie='{"categorie": "interesse", "confiance": 0.8}')
    categorie, confiance = classer("x@y.fr", "Re", "Bonjour, bien recu.",
                                   client=client, modele="modele")
    assert (categorie, confiance) == ("interesse", 0.8)
    assert len(client.appels) == 1


def test_reponse_illisible_du_modele_reste_inconnue(client_factice):
    categorie, _ = classer("x@y.fr", "Re", "Bonjour, bien recu.",
                           client=client_factice(sortie="je ne sais pas"),
                           modele="modele")
    assert categorie == "inconnu"


def test_citation_retiree():
    corps = ("Bonjour, oui je suis interesse.\n\n"
             "Le 4 aout 2026 a 10:00, Prenom Nom a ecrit :\n"
             "> Bonjour,\n> L'outil retire les donnees personnelles...")
    propre = nettoyer_citation(corps)
    assert propre == "Bonjour, oui je suis interesse."


def _preparer_envoi(base, destinataire, smtp_id="<a1@exemple.fr>"):
    message_id = base.creer_message(Message(destinataire_id=destinataire.id,
                                            etape=1, objet="Une question",
                                            corps="Corps"))
    base.marquer_envoye(message_id, smtp_id, "2026-08-04T10:00:00+00:00")
    return message_id


def test_rattachement_par_entete_et_effet_sur_la_sequence(base, reglages,
                                                          destinataire, opposition,
                                                          source_factice):
    message_id = _preparer_envoi(base, destinataire)
    source = source_factice([{
        "uid": "1", "expediteur": destinataire.email, "objet": "Re: Une question",
        "corps": "Oui, ca m'interesse.", "recu_le": "2026-08-05T09:00:00+00:00",
        "in_reply_to": "<a1@exemple.fr>", "references": "",
    }])
    bilan = relever(base, reglages, opposition, source)
    assert bilan["nouveaux"] == 1
    assert bilan["par_categorie"]["interesse"] == 1
    assert base.destinataire(destinataire.id).statut == "repondu"
    assert base.reponses()[0]["message_id"] == message_id


def test_rattachement_par_adresse_quand_l_entete_manque(base, reglages,
                                                        destinataire, opposition,
                                                        source_factice):
    _preparer_envoi(base, destinataire)
    source = source_factice([{
        "uid": "2", "expediteur": destinataire.email, "objet": "Re",
        "corps": "Merci de ne plus me contacter", "recu_le": "2026-08-05T09:00:00+00:00",
        "in_reply_to": "", "references": "",
    }])
    relever(base, reglages, opposition, source)
    assert base.destinataire(destinataire.id).statut == "desinscrit"
    assert opposition.contient(destinataire.email)


def test_releve_idempotent(base, reglages, destinataire, opposition,
                           source_factice):
    _preparer_envoi(base, destinataire)
    source = source_factice([{
        "uid": "3", "expediteur": destinataire.email, "objet": "Re",
        "corps": "Oui, ca m'interesse.", "recu_le": "2026-08-05T09:00:00+00:00",
        "in_reply_to": "<a1@exemple.fr>", "references": "",
    }])
    relever(base, reglages, opposition, source)
    bilan = relever(base, reglages, opposition, source)
    assert bilan["nouveaux"] == 0
    assert len(base.reponses()) == 1


def test_message_d_un_inconnu_ignore(base, reglages, opposition, source_factice):
    source = source_factice([{
        "uid": "4", "expediteur": "quelqun@ailleurs.fr", "objet": "Bonjour",
        "corps": "Message sans rapport", "recu_le": "2026-08-05T09:00:00+00:00",
        "in_reply_to": "", "references": "",
    }])
    bilan = relever(base, reglages, opposition, source)
    assert bilan["ignores"] == 1 and bilan["nouveaux"] == 0
