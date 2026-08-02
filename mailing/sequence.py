"""Moteur de sequence : quand relancer, et quand s'arreter.

Principe : une reponse arrete tout. C'est la regle la plus importante du
fichier, parce que relancer quelqu'un qui a deja repondu est la faute qui
coute une reputation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from .conformite import ListeOpposition
from .models import Campagne, Destinataire
from .storage import Base

# Attente avant de reproposer quelque chose a quelqu'un qui est absent.
JOURS_APRES_ABSENCE = 7


def maintenant_utc() -> datetime:
    return datetime.now(timezone.utc)


def horodat(quand: datetime) -> str:
    return quand.astimezone(timezone.utc).isoformat(timespec="seconds")


def echeance(depuis: datetime, jours: int) -> str:
    return horodat(depuis + timedelta(days=jours))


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
    base.maj_destinataire(dest.id, etape=etape,
                          prochaine_action_le=echeance(quand, jours[etape - 1]))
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
        # decale simplement la suite.
        if dest.statut == "actif":
            base.maj_destinataire(
                dest.id, prochaine_action_le=echeance(quand, JOURS_APRES_ABSENCE))
        return "reporte"
    # 'inconnu' : on met la sequence en pause plutot que de relancer a
    # l'aveugle quelqu'un qui vient d'ecrire.
    if dest.statut == "actif":
        base.maj_destinataire(dest.id, statut="repondu", prochaine_action_le="")
    return "a_relire"
