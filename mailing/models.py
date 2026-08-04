"""Modeles de donnees partages par tout l'outil."""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import asdict, dataclass
from typing import Optional

# Statuts d'un destinataire dans sa campagne.
#   actif       : encore dans la sequence (une etape est due ou a venir)
#   repondu     : a repondu, la sequence est arretee (c'est le but)
#   termine     : toutes les etapes envoyees sans reponse
#   desinscrit  : opposition, plus jamais recontacte
#   injoignable : rebond definitif ou adresse refusee par le serveur
STATUTS_DESTINATAIRE = ("actif", "repondu", "termine", "desinscrit", "injoignable")

# Statuts d'un message.
STATUTS_MESSAGE = ("brouillon", "valide", "envoye", "rejete", "erreur")

# Categories de reponse. `auto` = absence/accuse de reception : ce n'est pas un
# signal commercial, il ne doit pas compter dans le score d'une variante.
CATEGORIES_REPONSE = ("interesse", "pas_interesse", "auto", "desinscription",
                      "rebond", "inconnu")

# Periodes de fermeture d'une campagne : "MM-JJ:MM-JJ", bornes incluses.
MOTIF_FERMETURE = re.compile(r"^(\d{2})-(\d{2}):(\d{2})-(\d{2})$")

Periode = tuple[tuple[int, int], tuple[int, int]]


def _jour_existe(mois: int, jour: int) -> bool:
    if not 1 <= mois <= 12:
        return False
    # 2024 est bissextile : le 29 fevrier doit rester acceptable dans un champ
    # qui se repete chaque annee.
    return 1 <= jour <= monthrange(2024, mois)[1]


def analyser_fermetures(texte: str) -> tuple[list[Periode], list[str]]:
    """Lit un champ `fermetures` et rend (periodes, erreurs).

    Les periodes sont annuelles : elles se reappliquent chaque annee sans qu'on
    ait a reediter la campagne. C'est voulu, parce que le phenomene l'est aussi
    (un cabinet francais ferme en aout tous les ans), et parce qu'une date
    absolue devient un reglage mort qui cesse silencieusement de s'appliquer.

    Les erreurs sont rendues a part : l'interface et la ligne de commande
    refusent une valeur illisible a la saisie, tandis que le moteur ignore les
    morceaux invalides plutot que d'interrompre un envoi en cours.
    """
    periodes: list[Periode] = []
    erreurs: list[str] = []
    for morceau in str(texte or "").split(","):
        morceau = morceau.strip()
        if not morceau:
            continue
        trouve = MOTIF_FERMETURE.match(morceau)
        if trouve is None:
            erreurs.append(f"« {morceau} » : format attendu MM-JJ:MM-JJ, "
                           "par exemple 08-01:08-24")
            continue
        m1, j1, m2, j2 = (int(x) for x in trouve.groups())
        if not _jour_existe(m1, j1) or not _jour_existe(m2, j2):
            erreurs.append(f"« {morceau} » : date inexistante")
            continue
        periodes.append(((m1, j1), (m2, j2)))
    return periodes, erreurs


@dataclass
class Campagne:
    nom: str
    segment: str = ""
    proposition: str = ""    # ce qu'on propose, en une phrase
    objectif: str = ""       # ce qu'on veut obtenir (un appel, un essai...)
    consignes: str = ""      # consignes libres transmises a la redaction
    relances: str = "3,7"    # jours d'attente avant l'etape 2, puis l'etape 3
    quota_jour: int = 0      # 0 = quota global des reglages
    statut: str = "brouillon"  # brouillon | active | pausee | terminee
    # Periodes ou le segment ne lit pas ses courriels, "MM-JJ:MM-JJ" separees
    # par des virgules. Vide = on envoie toute l'annee.
    fermetures: str = ""
    id: Optional[int] = None

    def jours_relance(self) -> list[int]:
        jours = []
        for morceau in str(self.relances).split(","):
            morceau = morceau.strip()
            if morceau.isdigit():
                jours.append(int(morceau))
        return jours

    def periodes_fermeture(self) -> list[Periode]:
        return analyser_fermetures(self.fermetures)[0]

    @property
    def nb_etapes(self) -> int:
        return 1 + len(self.jours_relance())

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Destinataire:
    campagne_id: int
    email: str
    nom: str = ""
    segment: str = ""
    ville: str = ""
    site: str = ""
    titre: str = ""      # titre du site, repris de leadgen
    accroche: str = ""   # ce que la structure dit d'elle-meme
    signaux: str = ""    # mots-cles releves (ia, rgpd, paie...)
    angle: str = ""      # angle d'accroche suggere par leadgen
    score: int = 0
    statut: str = "actif"
    etape: int = 0                 # nombre d'etapes deja envoyees
    prochaine_action_le: str = ""  # ISO UTC : quand l'etape suivante est due
    id: Optional[int] = None

    def texte_fiche(self) -> str:
        """Tout ce qu'on sait vraiment de cette structure, en un seul texte.

        Sert de reference pour reperer ce qu'un modele aurait invente.
        """
        return " ".join([self.nom, self.ville, self.segment, self.titre,
                         self.accroche, self.signaux, self.angle])

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Message:
    destinataire_id: int
    etape: int
    objet: str
    corps: str
    variante_id: Optional[int] = None
    statut: str = "brouillon"
    origine: str = "gabarit"   # gabarit | ia | humain
    message_id: str = ""       # identifiant SMTP, sert a rattacher les reponses
    erreur: str = ""
    id: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Variante:
    campagne_id: int
    etape: int
    objet: str
    actif: int = 1
    id: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Reponse:
    destinataire_id: int
    recu_le: str
    expediteur: str
    objet: str
    extrait: str
    categorie: str = "inconnu"
    message_id: Optional[int] = None  # le message auquel elle repond
    traitee: int = 0
    id: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)
