"""Garde-fous juridiques et techniques de l'envoi.

Regles appliquees (prospection B2B francaise, doctrine CNIL) :
  - chaque message porte l'identite de l'expediteur et un moyen simple de
    s'opposer, sans quoi il ne part pas ;
  - la liste d'opposition est definitive et partagee avec leadgen ;
  - une adresse technique (postmaster, abuse, noreply) n'est jamais contactee ;
  - les envois restent dans une fenetre horaire ouvree.

Le bloc legal est ajoute par le code, jamais par le modele : ainsi il est la
meme quoi qu'ait redige l'IA.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Iterable

EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+\b"
)

# Jamais de prospection dessus : ce sont des boites de service, et certaines
# sont des pieges a spam qui detruisent une reputation d'envoi.
LOCALPARTS_TECHNIQUES = {
    "noreply", "no-reply", "nepasrepondre", "ne-pas-repondre", "donotreply",
    "postmaster", "webmaster", "hostmaster", "abuse", "mailer-daemon",
    "bounce", "bounces", "root", "spam", "phishing", "security",
}

# Phrase pivot du bloc de desinscription : sa presence est verifiee avant
# chaque envoi, y compris apres une modification a la main dans l'interface.
MARQUEUR_DESINSCRIPTION = "Pour ne plus recevoir de message de ma part"

SEPARATEUR = "\n\n-- \n"

# Mots qui font basculer un mail en promotions ou en spam. Non bloquants :
# on les signale, l'humain tranche.
MOTS_RISQUES = (
    "gratuit", "offre exceptionnelle", "urgent", "garanti", "100%",
    "cliquez ici", "promotion", "sans engagement", "meilleur prix",
    "revolutionnaire", "opportunite unique",
)


def _sans_accents(texte: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texte)
        if unicodedata.category(c) != "Mn"
    )


def normaliser_email(email: str) -> str:
    return email.strip().strip(".,;:<>()[]\"'").lower()


def est_technique(email: str) -> bool:
    email = normaliser_email(email)
    local = _sans_accents(email.partition("@")[0])
    racine = re.split(r"[.\-_+]", local)[0]
    return local in LOCALPARTS_TECHNIQUES or racine in LOCALPARTS_TECHNIQUES


def adresse_valable(email: str) -> bool:
    email = normaliser_email(email)
    return bool(EMAIL_RE.fullmatch(email)) and not est_technique(email)


# Domaines qu'on ne doit JAMAIS bannir en entier : ils sont partages par des
# milliers de structures sans lien entre elles. Bannir @notaires.fr parce qu'une
# etude a dit stop reviendrait a rayer toute la profession, et @gmail.com a
# rayer la moitie des artisans de France.
DOMAINES_PARTAGES = {
    # messageries grand public
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.fr", "outlook.com",
    "outlook.fr", "live.fr", "live.com", "yahoo.fr", "yahoo.com", "orange.fr",
    "wanadoo.fr", "free.fr", "sfr.fr", "laposte.net", "bbox.fr", "icloud.com",
    "me.com", "proton.me", "protonmail.com", "numericable.fr", "neuf.fr",
    "aliceadsl.fr", "club-internet.fr",
    # messageries de branche : une adresse par structure, un domaine pour tous
    "notaires.fr", "avocat.fr", "avocats.fr", "avocat-conseil.fr",
    "experts-comptables.fr", "huissier-justice.fr", "commissaires-justice.fr",
    "chirurgiens-dentistes.fr", "medecin.fr", "adnov.fr",
}


def domaine_bannissable(email: str) -> bool:
    """Peut-on exclure tout le domaine, ou seulement cette adresse ?"""
    domaine = normaliser_email(email).partition("@")[2]
    if not domaine:
        return False
    return not any(domaine == d or domaine.endswith("." + d)
                   for d in DOMAINES_PARTAGES)


class ListeOpposition:
    """Liste d'opposition, au meme format que celle de leadgen.

    Une adresse ou un domaine (@exemple.fr) par ligne, `#` en commentaire.
    Rien n'en est jamais retire : c'est le principe meme d'une opposition.
    """

    def __init__(self, chemin: Path | str):
        self.chemin = Path(chemin)
        self.emails: set[str] = set()
        self.domaines: set[str] = set()
        self.recharger()

    def recharger(self) -> None:
        self.emails.clear()
        self.domaines.clear()
        if not self.chemin.exists():
            return
        for ligne in self.chemin.read_text(encoding="utf-8").splitlines():
            ligne = ligne.split("#", 1)[0].strip().lower()
            if not ligne:
                continue
            if ligne.startswith("@"):
                self.domaines.add(ligne[1:])
            else:
                self.emails.add(normaliser_email(ligne))

    def contient(self, email: str) -> bool:
        email = normaliser_email(email)
        if email in self.emails:
            return True
        return email.partition("@")[2] in self.domaines

    def ajouter(self, email: str, motif: str = "desinscription") -> None:
        email = normaliser_email(email)
        if self.contient(email):
            return
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        with self.chemin.open("a", encoding="utf-8") as f:
            f.write(f"{email}  # {motif}\n")
        self.emails.add(email)

    def ajouter_structure(self, email: str, motif: str = "desinscription") -> list[str]:
        """Exclut l'adresse ET, quand c'est possible, tout son domaine.

        Quand un cabinet demande a ne plus etre contacte, c'est la STRUCTURE qui
        se retire, pas une boite aux lettres. Sans ca, la prochaine collecte
        remonte `accueil@` la ou `contact@` avait dit stop, et le cabinet est
        recontacte apres avoir refuse.

        Le domaine n'est exclu que s'il appartient a la structure : on ne banni
        jamais un domaine partage (voir DOMAINES_PARTAGES).
        """
        ajoutes = []
        email = normaliser_email(email)
        if not self.contient(email):
            self.ajouter(email, motif)
            ajoutes.append(email)
        domaine = email.partition("@")[2]
        if domaine and domaine_bannissable(email) and domaine not in self.domaines:
            self.chemin.parent.mkdir(parents=True, exist_ok=True)
            with self.chemin.open("a", encoding="utf-8") as f:
                f.write(f"@{domaine}  # {motif} (toute la structure)\n")
            self.domaines.add(domaine)
            ajoutes.append(f"@{domaine}")
        return ajoutes

    def filtrer(self, emails: Iterable[str]) -> list[str]:
        return [e for e in emails if not self.contient(e)]


def bloc_legal(reglages) -> str:
    """Signature + identite + moyen d'opposition. Ajoute a chaque message."""
    if reglages.url_desinscription:
        opposition = (f"{MARQUEUR_DESINSCRIPTION}, un clic suffit : "
                      f"{reglages.url_desinscription}")
    else:
        # Sans page publique, la reponse « STOP » fait office d'opposition :
        # le releve IMAP la detecte et inscrit l'adresse en liste d'opposition.
        opposition = (f"{MARQUEUR_DESINSCRIPTION}, répondez simplement STOP à "
                      "ce message, je ne vous recontacterai plus.")
    morceaux = [reglages.signature.strip(), opposition.strip(),
                reglages.identite.strip()]
    return SEPARATEUR + "\n\n".join(m for m in morceaux if m)


def assembler(corps_utile: str, reglages) -> str:
    """Corps redige + bloc legal. Idempotent : n'ajoute pas deux fois le bloc."""
    corps_utile = corps_utile.strip()
    if MARQUEUR_DESINSCRIPTION in corps_utile:
        return corps_utile
    return corps_utile + bloc_legal(reglages)


def entete_desinscription(reglages) -> str:
    """Valeur de l'en-tete List-Unsubscribe (RFC 2369)."""
    if reglages.url_desinscription:
        return f"<{reglages.url_desinscription}>"
    return f"<mailto:{reglages.adresse_reponse}?subject=STOP>"


# Domaines d'activite qu'un modele attribue volontiers a un cabinet « parce que
# c'est plausible ». Constate en reel : un message affirmait « votre activite en
# droit immobilier et familial » a une etude dont la fiche ne disait rien de tel.
# Une affirmation fausse sur le metier du destinataire est la faute qui fait
# perdre le prospect a la premiere ligne.
VOCABULAIRE_METIER = (
    "droit immobilier", "immobilier", "urbanisme", "copropriete", "bail",
    "droit de la famille", "familial", "succession", "divorce", "donation",
    "droit du travail", "droit social", "prud'hom", "licenciement",
    "droit des affaires", "droit des societes", "fusion", "cession",
    "droit penal", "penal", "droit de la sante", "donnees de sante",
    "paie", "fiscalite", "fiscal", "audit", "commissariat aux comptes",
    "recouvrement", "contentieux", "baux commerciaux",
)

_MOTS_VIDES_METIER = {"de", "des", "du", "la", "le", "les", "d", "l", "aux", "au"}


def _normaliser_metier(texte: str) -> str:
    """« droit-affaires » et « droit des affaires » doivent se reconnaitre."""
    nu = re.sub(r"[^a-z0-9']+", " ", _sans_accents(texte or "").lower())
    mots = [m for m in nu.split() if m not in _MOTS_VIDES_METIER]
    return " ".join(mots)


# Un terme du vocabulaire est un *radical*, pas un mot fini : « penal » doit
# reconnaitre « penales », « prud'hom » reconnaitre « prud'hommes ». Une
# comparaison par sous-chaine nue le faisait, mais elle voyait aussi « fusion »
# dans « diffusion » et « paie » dans « paiement » : le detecteur alertait sur
# des mots sans aucun rapport avec un domaine d'activite. Constate le
# 11/08/2026 sur un message reel (« la diffusion de donnees protegees »).
#
# On exige donc un debut de mot, et on ne tolere apres le radical qu'un suffixe
# court : un accord ou une flexion fait au plus trois lettres en francais
# (« penal » + « es », « prud'hom » + « mes »). « paiement », qui en ajoute
# quatre, est ecarte de ce fait.
#
# Le compromis est volontairement asymetrique : rater une flexion plus longue
# ne coute qu'un avertissement en moins, alors qu'une fausse alerte use la
# relecture humaine, qui est la seule garde qui bloque vraiment.
MAX_SUFFIXE_FLEXION = 3

_MOTIFS_METIER = {
    terme: re.compile(
        r"\b" + re.escape(_normaliser_metier(terme))
        + r"\w{0,%d}\b" % MAX_SUFFIXE_FLEXION)
    for terme in VOCABULAIRE_METIER
}


def affirmations_non_fondees(corps: str, fiche: str) -> list[str]:
    """Domaines d'activite affirmes dans le message mais absents de la fiche."""
    corps_n = _normaliser_metier(corps)
    fiche_n = _normaliser_metier(fiche)
    trouves: list[str] = []
    for terme in sorted(VOCABULAIRE_METIER, key=len, reverse=True):
        terme_n = _normaliser_metier(terme)
        motif = _MOTIFS_METIER[terme]
        if motif.search(corps_n) and not motif.search(fiche_n):
            # « immobilier » n'est pas signale en plus de « droit immobilier »
            if not any(terme_n in _normaliser_metier(d) for d in trouves):
                trouves.append(terme)
    return trouves


def verifier_message(objet: str, corps: str, email: str, reglages,
                     fiche: str = "") -> tuple[list[str], list[str]]:
    """Retourne (bloquants, avertissements).

    Un bloquant empeche l'envoi. Un avertissement s'affiche seulement : une
    affirmation douteuse peut etre vraie, c'est a l'humain de trancher.
    """
    bloquants: list[str] = []
    avertissements: list[str] = []

    if not objet.strip():
        bloquants.append("objet vide")
    if len(objet) > 90:
        avertissements.append("objet tres long, il sera tronque sur mobile")
    if not corps.strip():
        bloquants.append("corps vide")
    if MARQUEUR_DESINSCRIPTION not in corps:
        bloquants.append("moyen de desinscription absent du corps")
    if reglages.identite.strip() and reglages.identite.strip() not in corps:
        bloquants.append("identite de l'expediteur absente du corps")
    if not adresse_valable(email):
        bloquants.append(f"adresse non prospectable : {email}")

    # Un gabarit mal rempli laisse des marqueurs visibles : mieux vaut bloquer
    # que d'envoyer « Bonjour {nom} ».
    for marqueur in ("{{", "}}", "{nom}", "[nom]", "[Nom]", "XXX"):
        if marqueur in corps or marqueur in objet:
            bloquants.append(f"marqueur de gabarit non remplace : {marqueur}")

    for terme in affirmations_non_fondees(corps, fiche) if fiche else []:
        avertissements.append(
            f"affirmation sur l'activite absente de la fiche : « {terme} »")

    minuscule = corps.lower() + " " + objet.lower()
    for mot in MOTS_RISQUES:
        if mot in minuscule:
            avertissements.append(f"mot a risque pour les filtres : « {mot} »")
    if corps.count("http") > 2:
        avertissements.append("plus de deux liens, mauvais signal de delivrabilite")
    if len(corps.split()) > reglages.max_mots + 60:
        avertissements.append("message long, le taux de reponse chute")

    return bloquants, avertissements


def fenetre_ouverte(quand: datetime, reglages) -> bool:
    """Heure ouvree ? Un mail de prospection a 3 h du matin se remarque."""
    if quand.weekday() not in list(reglages.jours_ouvres):
        return False
    return reglages.heure_debut <= quand.hour < reglages.heure_fin


REPONSES_STOP = re.compile(
    r"\b(stop|desinscri\w*|desabonn\w*|unsubscribe|ne plus (me |m'|nous )?"
    r"(ecrire|contacter|envoyer|recevoir)|retirez[- ]moi|supprimez[- ]moi)\b"
)


def est_desinscription(texte: str) -> bool:
    """Detecte une demande d'opposition dans une reponse, accents compris."""
    return bool(REPONSES_STOP.search(_sans_accents(texte or "").lower()))
