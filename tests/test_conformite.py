from datetime import datetime

from mailing.conformite import (MARQUEUR_DESINSCRIPTION, ListeOpposition,
                                adresse_valable, affirmations_non_fondees,
                                assembler, bloc_legal, entete_desinscription,
                                est_desinscription, est_technique,
                                fenetre_ouverte, verifier_message)


def test_domaine_dactivite_invente_est_signale():
    """Cas reel : le modele attribuait « droit immobilier » a une etude dont la
    fiche ne disait rien de tel."""
    fiche = "1270 Notaires Lamballe-Armor notaires rgpd, confidentialite"
    corps = "votre activite en droit immobilier et familial implique..."
    # les deux domaines sont inventes, les deux sont signales ; « immobilier »
    # n'apparait pas en double derriere « droit immobilier »
    assert affirmations_non_fondees(corps, fiche) == ["droit immobilier", "familial"]


def test_domaine_present_dans_la_fiche_nest_pas_signale():
    # l'etiquette technique de leadgen et la formulation en clair doivent se
    # reconnaitre l'une l'autre
    assert affirmations_non_fondees("vos dossiers de succession",
                                    "notaires famille-succession") == []
    assert affirmations_non_fondees("en droit des affaires",
                                    "avocats droit-affaires") == []


def test_message_sans_affirmation_metier_ne_declenche_rien():
    assert affirmations_non_fondees("Bonjour, une question rapide.", "") == []


def test_un_terme_metier_cache_dans_un_autre_mot_ne_declenche_rien():
    """Cas reel du 11/08/2026 : « la diffusion de donnees protegees » alertait
    sur « fusion », parce que la comparaison se faisait par sous-chaine nue.

    Aucun de ces mots ne parle du metier du destinataire. La fiche est vide
    pour qu'un declenchement ne puisse venir que du corps.
    """
    for phrase in ["Cela limite le risque lie a la diffusion de vos donnees.",
                   "Une profusion de details inutiles.",
                   "La confusion est possible.",
                   "Je reste a votre disposition pour les modalites de paiement."]:
        assert affirmations_non_fondees(phrase, "") == [], phrase


def test_le_radical_reconnait_toujours_ses_flexions():
    """Le correctif ci-dessus ne doit pas rendre le detecteur sourd : les
    termes du vocabulaire sont des radicaux, pas des mots finis."""
    attendus = {
        "vos dossiers penales": "penal",
        "votre expertise fiscale": "fiscal",
        "les questions fiscales": "fiscal",
        "votre activite immobiliere": "immobilier",
        "les affaires familiales": "familial",
        "un conseil prud'homal": "prud'hom",
        "les prud'hommes de Nantes": "prud'hom",
        "vos audits annuels": "audit",
        "les paies mensuelles": "paie",
        "l'immobilier ancien": "immobilier",      # radical colle a une elision
    }
    for phrase, terme in attendus.items():
        assert affirmations_non_fondees(phrase, "") == [terme], phrase


def test_le_terme_reste_couvert_par_la_fiche_malgre_le_resserrage():
    """Le resserrage s'applique des deux cotes : une fiche qui porte la flexion
    couvre toujours le radical, sinon on aurait echange un faux positif contre
    un autre."""
    assert affirmations_non_fondees("votre pratique fiscale",
                                    "cabinet fiscalite Nantes") == []
    assert affirmations_non_fondees("vos dossiers penales",
                                    "avocats droit penal") == []


def test_affirmation_douteuse_avertit_sans_bloquer(reglages):
    corps = assembler("Bonjour,\n\nVotre pratique du droit penal m'interesse.",
                      reglages)
    bloquants, avertissements = verifier_message(
        "Une question", corps, "contact@exemple.fr", reglages,
        fiche="Etude Dupont notaires rgpd")
    assert bloquants == []
    assert any("absente de la fiche" in a for a in avertissements)


def test_adresses_techniques_jamais_prospectees():
    assert est_technique("postmaster@exemple.fr")
    assert est_technique("no-reply@exemple.fr")
    assert est_technique("abuse.paris@exemple.fr")
    assert not est_technique("contact@exemple.fr")
    assert adresse_valable("contact@exemple.fr")
    assert not adresse_valable("pas une adresse")
    assert not adresse_valable("noreply@exemple.fr")


def test_liste_opposition_est_definitive(tmp_path):
    chemin = tmp_path / "opposition.txt"
    liste = ListeOpposition(chemin)
    liste.ajouter("Contact@Exemple.FR", "test")
    assert liste.contient("contact@exemple.fr")
    # rechargee depuis le disque : la donnee a bien ete ecrite
    assert ListeOpposition(chemin).contient("contact@exemple.fr")
    # un domaine entier peut etre exclu
    chemin.write_text("@interdit.fr\n", encoding="utf-8")
    liste.recharger()
    assert liste.contient("qui-que-ce-soit@interdit.fr")


def test_une_desinscription_exclut_toute_la_structure(tmp_path):
    """Sans ca, la prochaine collecte remonte accueil@ la ou contact@ a dit stop."""
    liste = ListeOpposition(tmp_path / "opposition.txt")
    exclus = liste.ajouter_structure("contact@etude-dupont.fr", "stop")
    assert exclus == ["contact@etude-dupont.fr", "@etude-dupont.fr"]
    assert liste.contient("contact@etude-dupont.fr")
    assert liste.contient("accueil@etude-dupont.fr")     # jamais collectee non plus
    assert liste.contient("secretariat@etude-dupont.fr")
    # et ca survit au rechargement, c'est leadgen qui relira le fichier
    assert ListeOpposition(tmp_path / "opposition.txt").contient("rh@etude-dupont.fr")


def test_un_domaine_partage_n_est_jamais_banni_en_entier(tmp_path):
    """Bannir @notaires.fr rayerait toute la profession, @gmail.com la moitie
    des artisans de France."""
    liste = ListeOpposition(tmp_path / "opposition.txt")
    for adresse, voisin in (
        ("etude.durand.45021@notaires.fr", "etude.martin.75001@notaires.fr"),
        ("cabinet.leroy@gmail.com", "quelquun.dautre@gmail.com"),
        ("contact@experts-comptables.fr", "autre@experts-comptables.fr"),
    ):
        exclus = liste.ajouter_structure(adresse, "stop")
        assert exclus == [adresse], exclus
        assert liste.contient(adresse)
        assert not liste.contient(voisin)


def test_un_rebond_n_exclut_que_l_adresse(base, destinataire, opposition):
    """Une boite qui rebondit ne dit rien des autres adresses de la structure."""
    from mailing.sequence import appliquer_reponse
    appliquer_reponse(base, opposition, destinataire, "rebond")
    assert opposition.contient(destinataire.email)
    autre = "accueil@" + destinataire.email.partition("@")[2]
    assert not opposition.contient(autre)


def test_ajout_de_structure_idempotent(tmp_path):
    liste = ListeOpposition(tmp_path / "opposition.txt")
    liste.ajouter_structure("contact@cabinet-x.fr", "stop")
    assert liste.ajouter_structure("contact@cabinet-x.fr", "stop") == []
    lignes = (tmp_path / "opposition.txt").read_text(encoding="utf-8").splitlines()
    assert len([l for l in lignes if l.strip()]) == 2


def test_bloc_legal_present_et_ajoute_une_seule_fois(reglages):
    corps = assembler("Bonjour,\n\nUn message.", reglages)
    assert MARQUEUR_DESINSCRIPTION in corps
    assert reglages.identite in corps
    assert assembler(corps, reglages) == corps


def test_desinscription_par_url_si_configuree(reglages):
    reglages.url_desinscription = "https://votre-site.fr/stop"
    assert "https://votre-site.fr/stop" in bloc_legal(reglages)
    assert entete_desinscription(reglages) == "<https://votre-site.fr/stop>"
    reglages.url_desinscription = ""
    assert entete_desinscription(reglages).startswith("<mailto:")


def test_message_sans_desinscription_est_bloque(reglages):
    bloquants, _ = verifier_message("Objet", "Bonjour, un message.",
                                    "contact@exemple.fr", reglages)
    assert any("desinscription" in b for b in bloquants)


def test_message_complet_passe(reglages):
    corps = assembler("Bonjour,\n\nUn message court et factuel.", reglages)
    bloquants, _ = verifier_message("Une question", corps,
                                    "contact@exemple.fr", reglages)
    assert bloquants == []


def test_marqueur_de_gabarit_non_remplace_bloque(reglages):
    corps = assembler("Bonjour {nom},\n\nUn message.", reglages)
    bloquants, _ = verifier_message("Objet", corps, "contact@exemple.fr", reglages)
    assert any("marqueur" in b for b in bloquants)


def test_adresse_technique_bloque_l_envoi(reglages):
    corps = assembler("Bonjour,\n\nUn message.", reglages)
    bloquants, _ = verifier_message("Objet", corps, "postmaster@exemple.fr", reglages)
    assert any("non prospectable" in b for b in bloquants)


def test_avertissements_non_bloquants(reglages):
    corps = assembler("Bonjour,\n\nOffre exceptionnelle, cliquez ici.", reglages)
    bloquants, avertissements = verifier_message("Gratuit", corps,
                                                 "contact@exemple.fr", reglages)
    assert bloquants == []
    assert len(avertissements) >= 2


def test_fenetre_horaire(reglages):
    mardi_10h = datetime(2026, 8, 4, 10, 0)
    mardi_22h = datetime(2026, 8, 4, 22, 0)
    dimanche = datetime(2026, 8, 2, 10, 0)
    assert fenetre_ouverte(mardi_10h, reglages)
    assert not fenetre_ouverte(mardi_22h, reglages)
    assert not fenetre_ouverte(dimanche, reglages)


def test_detection_des_demandes_de_desinscription():
    assert est_desinscription("STOP")
    assert est_desinscription("Merci de ne plus me contacter")
    assert est_desinscription("Désinscrivez-moi de votre liste")
    assert est_desinscription("unsubscribe please")
    assert not est_desinscription("Bonjour, pouvez-vous m'en dire plus ?")
