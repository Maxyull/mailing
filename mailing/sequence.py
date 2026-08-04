"""Moteur de sequence : quand relancer, et quand s'arreter.

Principe : une reponse arrete tout. C'est la regle la plus importante du
fichier, parce que relancer quelqu'un qui a deja repondu est la faute qui
coute une reputation.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import datetime, timedelta, timezone
from typing import Optional

from .conformite import ListeOpposition
from .models import Campagne, Destinataire, Periode
from .storage import Base

# Attente avant de reproposer quelque chose a quelqu'un qui est absent.
JOURS_APRES_ABSENCE = 7


def maintenant_utc() -> datetime:
    return datetime.now(timezone.utc)


def horodat(quand: datetime) -> str:
    return quand.astimezone(timezone.utc).isoformat(timespec="seconds")


def echeance(depuis: datetime, jours: int) -> str:
    return horodat(depuis + timedelta(days=jours))


# --- fermetures annuelles du segment ------------------------------------
# Un cabinet ferme trois semaines en aout. Lui ecrire pendant ce temps ne coute
# pas une reputation, mais le message arrive sous la pile du retour de conges et
# ne sera jamais lu : c'est un envoi perdu, et il consomme le quota d'une boite
# neuve qu'on monte en charge lentement.


def _dans_periode(jour: tuple[int, int], debut: tuple[int, int],
                  fin: tuple[int, int]) -> bool:
    if debut <= fin:
        return debut <= jour <= fin
    # La periode passe le 1er janvier (fermeture de fin d'annee).
    return jour >= debut or jour <= fin


def _date_dans_annee(gabarit: datetime, annee: int,
                     jour: tuple[int, int]) -> datetime:
    mois, numero = jour
    # Un 29 fevrier configure se replie sur le 28 les annees non bissextiles.
    numero = min(numero, monthrange(annee, mois)[1])
    return gabarit.replace(year=annee, month=mois, day=numero)


def fermeture_en_cours(campagne: Campagne,
                       quand: datetime) -> Optional[Periode]:
    """Periode de fermeture qui contient `quand`, ou None."""
    jour = (quand.month, quand.day)
    for debut, fin in campagne.periodes_fermeture():
        if _dans_periode(jour, debut, fin):
            return (debut, fin)
    return None


def reouverture(quand: datetime, debut: tuple[int, int],
                fin: tuple[int, int]) -> datetime:
    """Premier instant apres la periode, en gardant l'heure de `quand`.

    La borne de fin est incluse dans la fermeture : `08-01:08-24` rouvre le 25.
    C'est ce qui permet d'exprimer « evite aussi le lundi de retour de conges »
    en decalant simplement la fin, sans regle cachee dans le moteur.
    """
    annee = quand.year
    if debut > fin and (quand.month, quand.day) >= debut:
        annee += 1            # la fin de la periode tombe l'annee suivante
    return _date_dans_annee(quand, annee, fin) + timedelta(days=1)


def reporter_hors_fermeture(campagne: Campagne, quand: datetime) -> datetime:
    """Repousse `quand` juste apres la fermeture qui le contient, s'il y en a une."""
    periodes = campagne.periodes_fermeture()
    # Deux periodes collees peuvent s'enchainer : on repasse autant de fois
    # qu'il y a de periodes, pas davantage. Si elles couvrent toute l'annee, on
    # rend la date telle quelle plutot que de tourner sans fin : la garde a
    # l'envoi bloquera de toute facon, et une campagne fermee toute l'annee est
    # une erreur de saisie, pas un cas a rattraper ici.
    for _ in range(len(periodes) + 1):
        trouve = fermeture_en_cours(campagne, quand)
        if trouve is None:
            break
        quand = reouverture(quand, *trouve)
    return quand


def echeance_campagne(campagne: Campagne, depuis: datetime, jours: int) -> str:
    """Echeance a J+`jours`, repoussee hors des fermetures de la campagne."""
    return horodat(reporter_hors_fermeture(campagne, depuis + timedelta(days=jours)))


def apres_envoi(base: Base, campagne: Campagne, dest: Destinataire,
                quand: Optional[datetime] = None) -> str:
    """Avance le destinataire d'une etape et programme la suivante.

    Retourne 'relance_programmee' ou 'termine'.
    """
    quand = quand or maintenant_utc()
    etape = dest.etape + 1
    jours = campagne.jours_relance()
    if etape > len(jours):        # plus rien apres cette etape
        base.maj_destinataire(dest.id, etape=etape, statut="termine",
                              prochaine_action_le="")
        return "termine"
    base.maj_destinataire(
        dest.id, etape=etape,
        prochaine_action_le=echeance_campagne(campagne, quand, jours[etape - 1]))
    return "relance_programmee"


def appliquer_reponse(base: Base, opposition: ListeOpposition,
                      dest: Destinataire, categorie: str,
                      quand: Optional[datetime] = None) -> str:
    """Traduit une categorie de reponse en effet sur la sequence."""
    quand = quand or maintenant_utc()
    if categorie == "desinscription":
        # C'est la structure qui se retire, pas une boite : le domaine part
        # aussi quand il lui appartient.
        exclus = opposition.ajouter_structure(dest.email, "desinscription par reponse")
        base.journaliser("opposition", dest.email, {"exclus": exclus})
        base.arreter_sequence(dest.id, "desinscrit", "demande de la personne")
        return "desinscrit"
    if categorie == "rebond":
        # Adresse seulement : une boite qui rebondit ne dit rien des autres
        # adresses de la meme structure, qui peuvent etre valides.
        opposition.ajouter(dest.email, "rebond definitif")
        base.arreter_sequence(dest.id, "injoignable", "rebond")
        return "injoignable"
    if categorie == "interesse":
        base.arreter_sequence(dest.id, "repondu", "reponse positive")
        return "repondu"
    if categorie == "pas_interesse":
        base.arreter_sequence(dest.id, "termine", "refus")
        return "termine"
    if categorie == "auto":
        # Absence du bureau : on ne compte pas ca comme une reponse, on
        # decale simplement la suite. Le report forfaitaire de sept jours ne lit
        # pas les dates annoncees dans le message : si la campagne declare une
        # fermeture, elle a le dernier mot, sinon la relance retombe en plein
        # dedans (constate le 04/08/2026, report au 11/08 sur un cabinet ferme
        # du 10 au 21).
        if dest.statut == "actif":
            campagne = base.campagne(dest.campagne_id)
            report = quand + timedelta(days=JOURS_APRES_ABSENCE)
            if campagne is not None:
                report = reporter_hors_fermeture(campagne, report)
            base.maj_destinataire(dest.id, prochaine_action_le=horodat(report))
        return "reporte"
    # 'inconnu' : on met la sequence en pause plutot que de relancer a
    # l'aveugle quelqu'un qui vient d'ecrire.
    if dest.statut == "actif":
        base.maj_destinataire(dest.id, statut="repondu", prochaine_action_le="")
    return "a_relire"
