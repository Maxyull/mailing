from mailing.conformite import MARQUEUR_DESINSCRIPTION, verifier_message
from mailing.models import Destinataire
from mailing.redaction import (OUVERTURES, contexte, elider, nettoyer,
                               ouverture_pour, presentable, rediger,
                               rediger_gabarit, sans_formule_intro,
                               signaux_lisibles)


def test_donnees_sirene_en_capitales_remises_en_forme():
    assert presentable("1270 NOTAIRES") == "1270 Notaires"
    assert presentable("CHATEAUNEUF-SUR-LOIRE") == "Chateauneuf-sur-Loire"
    assert presentable("SELARL ETUDE DUPONT") == "SELARL Etude Dupont"
    # acronyme entre parentheses, courant dans SIRENE
    assert presentable("19 TER ARQUEBUSE NOTAIRES (SCP)") == \
        "19 Ter Arquebuse Notaires (SCP)"
    # ce qui est deja correctement casse n'est pas touche
    assert presentable("Étude Dubois et Associés") == "Étude Dubois et Associés"


def test_elision_devant_une_voyelle():
    assert elider("de", "Etude Alpha") == "d'Etude Alpha"
    assert elider("de", "Cabinet Beta") == "de Cabinet Beta"
    assert elider("que", "Alpha protege") == "qu'Alpha protege"


def test_signaux_traduits_en_francais_lisible():
    assert signaux_lisibles("rgpd, ia, paie") == ["RGPD", "IA"]
    assert signaux_lisibles("famille-succession") == ["successions"]
    assert signaux_lisibles("inconnu-machin") == ["inconnu machin"]
    assert signaux_lisibles("") == []


def test_gabarit_ne_crie_pas_les_donnees_brutes():
    d = Destinataire(campagne_id=1, email="contact@x.fr", nom="1270 NOTAIRES",
                     ville="LAMBALLE-ARMOR", signaux="rgpd, confidentialite")
    from mailing.config import Reglages
    from mailing.models import Campagne
    corps = rediger_gabarit(d, Campagne(nom="c", proposition="Alpha anonymise"),
                            1, Reglages())
    assert "1270 NOTAIRES" not in corps
    assert "1270 Notaires à Lamballe-Armor" in corps
    assert "de RGPD et de secret professionnel" in corps


def test_gabarit_produit_un_message_conforme(destinataire, campagne, reglages):
    corps, origine = rediger(destinataire, campagne, 1, reglages, client=None)
    assert origine == "gabarit"
    assert destinataire.nom in corps
    bloquants, _ = verifier_message("Une question", corps,
                                    destinataire.email, reglages)
    assert bloquants == []


def test_relances_plus_courtes_que_le_premier_message(destinataire, campagne,
                                                      reglages):
    premier = rediger_gabarit(destinataire, campagne, 1, reglages)
    derniere = rediger_gabarit(destinataire, campagne, 3, reglages)
    assert len(derniere.split()) < len(premier.split())


def test_contexte_ne_contient_que_des_faits_connus(destinataire):
    fiche = contexte(destinataire)
    assert "Etude Dubois" in fiche
    assert "La Roche-sur-Yon" in fiche
    assert destinataire.email not in fiche     # l'adresse n'a rien a faire la


def test_redaction_ia_utilisee_quand_elle_repond(destinataire, campagne,
                                                 reglages, client_factice):
    sortie = ("Bonjour,\n\nJ'ai vu que votre etude travaille sur la "
              "dematerialisation des dossiers, et je me demandais comment vous "
              "gerez les donnees des clients quand un outil d'IA entre dans la "
              "boucle.\n\nEst-ce un sujet chez vous en ce moment ?")
    client = client_factice(sortie=sortie)
    corps, origine = rediger(destinataire, campagne, 1, reglages, client=client)
    assert origine == "ia"
    assert "dematerialisation" in corps
    assert MARQUEUR_DESINSCRIPTION in corps        # bloc legal ajoute par le code
    assert reglages.identite in corps


def test_panne_du_modele_ne_bloque_pas_la_campagne(destinataire, campagne,
                                                   reglages, client_factice):
    corps, origine = rediger(destinataire, campagne, 1, reglages,
                             client=client_factice(echoue=True))
    assert origine == "gabarit"
    assert MARQUEUR_DESINSCRIPTION in corps


def test_sortie_trop_courte_retombe_sur_le_gabarit(destinataire, campagne,
                                                   reglages, client_factice):
    _, origine = rediger(destinataire, campagne, 1, reglages,
                         client=client_factice(sortie="Bonjour."))
    assert origine == "gabarit"


def test_salutation_remise_si_le_modele_l_oublie():
    """Constate en reel : Mistral commencait par « Je me permets de... »."""
    propre = nettoyer("Je me permets de vous contacter au sujet de vos dossiers.",
                      130)
    assert propre.startswith("Bonjour,\n\n")
    # une salutation deja presente n'est pas doublee
    assert nettoyer("Bonjour,\n\nUn message.", 130).count("Bonjour") == 1
    assert nettoyer("Madame, Monsieur,\n\nUn message.", 130).startswith("Madame")


def test_nettoyage_de_ce_que_le_modele_ajoute_parfois():
    brut = ("Objet : Une question sur vos dossiers\n\n"
            "**Bonjour**,\n\n## Titre\nUn texte avec {{marqueur}} dedans.")
    propre = nettoyer(brut, 130)
    assert not propre.lower().startswith("objet")
    assert "**" not in propre
    assert "{{" not in propre
    assert "Titre" in propre


def test_formule_d_introduction_retiree_quand_la_phrase_survit():
    """Constate sur 55 messages sur 55 : le modele ouvre par « Je me permets ».

    La formule ne s'enleve que suivie de « car » / « parce que », la ou la
    suite est une proposition complete.
    """
    propre = nettoyer("Bonjour,\n\nJe me permets de vous contacter car votre "
                      "cabinet met en avant la confidentialité.", 130)
    assert "Je me permets" not in propre
    assert "Votre cabinet met en avant la confidentialité." in propre
    # variante « écrire », majuscule remise sur un mot accentué
    assert sans_formule_intro("Je me permets de vous écrire parce que "
                              "évoquer ce sujet est utile.") == \
        "Évoquer ce sujet est utile."


def test_formule_d_introduction_gardee_quand_la_couper_amputerait_la_phrase():
    intact = "Je me permets de vous contacter au sujet de vos dossiers."
    assert sans_formule_intro(intact) == intact
    # la salutation n'est jamais prise pour l'ouverture
    propre = nettoyer("Bonjour,\n\nJe me permets de vous contacter car j'ai vu "
                      "votre site.", 130)
    assert propre.startswith("Bonjour,\n\nJ'ai vu votre site.")


def test_ouverture_tourne_entre_les_destinataires():
    lot = []
    for i in range(len(OUVERTURES) * 2):
        d = Destinataire(campagne_id=1, email=f"c{i}@x.fr")
        d.id = i + 1
        lot.append(ouverture_pour(d))
    assert set(lot) == set(OUVERTURES)          # toutes servies
    assert lot[0] != lot[1]                      # deux voisins different


def test_ouverture_reproductible_sans_identifiant():
    """Jamais `hash` : il varie d'un processus a l'autre."""
    d = Destinataire(campagne_id=1, email="contact@x.fr")
    assert ouverture_pour(d) == ouverture_pour(d)
    autre = Destinataire(campagne_id=1, email="contact@y.fr")
    assert ouverture_pour(autre) in OUVERTURES


def test_consigne_d_ouverture_transmise_au_premier_contact_seulement(
        destinataire, campagne, reglages, client_factice):
    client = client_factice(sortie="Bonjour,\n\n" + "mot " * 30)
    rediger(destinataire, campagne, 1, reglages, client=client)
    assert ouverture_pour(destinataire) in client.appels[-1]["message"]
    rediger(destinataire, campagne, 2, reglages, client=client)
    assert ouverture_pour(destinataire) not in client.appels[-1]["message"]


def test_le_modele_ne_peut_pas_reecrire_le_bloc_legal(destinataire, campagne,
                                                      reglages, client_factice):
    sortie = ("Bonjour, voici un long message qui contient assez de mots pour "
              "etre considere comme utilisable par la fonction de redaction, "
              "vraiment.\n\n" + MARQUEUR_DESINSCRIPTION + " : ecrivez a une "
              "autre adresse.")
    corps, _ = rediger(destinataire, campagne, 1, reglages,
                       client=client_factice(sortie=sortie))
    assert corps.count(MARQUEUR_DESINSCRIPTION) == 1
    assert "ecrivez a une autre adresse" not in corps
