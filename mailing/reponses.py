"""Releve des reponses et classement.

Le classement combine deux etages :
  1. des regles sures (rebond, absence du bureau, demande de desinscription) ;
  2. Claude, seulement pour ce que les regles n'ont pas tranche.

L'ordre compte : une demande de desinscription ne doit jamais dependre de la
disponibilite d'une API.
"""

from __future__ import annotations

import email
import imaplib
import json
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Iterable, Optional, Protocol

from .conformite import ListeOpposition, est_desinscription
from .models import Reponse
from .sequence import appliquer_reponse
from .storage import Base

MOTIFS_AUTO = (
    "absent du bureau", "absente du bureau", "out of office", "away from",
    "reponse automatique", "réponse automatique", "auto-reply", "autoreply",
    "message automatique", "en conge", "en congé", "de retour le",
    "accuse de reception", "accusé de réception", "je suis actuellement absent",
)
MOTIFS_REBOND = (
    "delivery status notification", "undelivered mail", "mail delivery failed",
    "adresse introuvable", "address not found", "user unknown",
    "recipient rejected", "mailbox unavailable", "550 5.1.1", "echec de remise",
    "échec de remise", "delivery has failed",
)
EXPEDITEURS_REBOND = ("mailer-daemon", "postmaster", "mail-daemon")

MOTIFS_REFUS = (
    "pas interesse", "pas intéressé", "pas interessee", "pas intéressée",
    "non merci", "ne sommes pas interesse", "ne suis pas interesse",
    "pas de besoin", "sans suite", "ne donnons pas suite", "nous declinons",
    "nous déclinons", "deja equipe", "déjà équipé", "pas notre priorite",
    "pas notre priorité", "ne nous interesse pas", "ne nous intéresse pas",
)
MOTIFS_INTERET = (
    "interesse", "intéressé", "volontiers", "avec plaisir", "d'accord",
    "en savoir plus", "plus d'informations", "plus d'infos", "une demo",
    "une démo", "un rendez-vous", "un rdv", "vous pouvez m'appeler",
    "appelez-moi", "quand etes-vous", "quand êtes-vous", "disponible pour",
    "envoyez-moi", "ca m'interesse", "ça m'intéresse",
)


def _texte(entete) -> str:
    if not entete:
        return ""
    try:
        return str(make_header(decode_header(str(entete))))
    except Exception:
        return str(entete)


def nettoyer_citation(corps: str) -> str:
    """Retire la partie citee : seul ce que la personne a ecrit nous interesse."""
    lignes = []
    for ligne in (corps or "").splitlines():
        nue = ligne.strip()
        if nue.startswith(">"):
            continue
        # « Le 12 mars 2026 a 09:12, l'utilisateur ... a ecrit : » (accent ou non)
        if re.match(r"^le .+ a [ée]crit\s*:?$", nue, flags=re.IGNORECASE):
            break
        if re.match(r"^on .+ wrote\s*:?$", nue, flags=re.IGNORECASE):
            break
        if nue.startswith("-----Message d'origine") or nue.startswith("________"):
            break
        lignes.append(ligne)
    return "\n".join(lignes).strip()


def classer_regles(expediteur: str, objet: str, corps: str) -> tuple[str, float]:
    """Categories certaines. Retourne ('inconnu', 0.0) si rien ne tranche."""
    exp = (expediteur or "").lower()
    texte = f"{objet}\n{corps}".lower()

    if any(m in exp for m in EXPEDITEURS_REBOND) or \
            any(m in texte for m in MOTIFS_REBOND):
        return "rebond", 1.0
    if est_desinscription(objet) or est_desinscription(corps.strip()[:200]):
        return "desinscription", 1.0
    if any(m in texte for m in MOTIFS_AUTO):
        return "auto", 0.9
    if any(m in texte for m in MOTIFS_REFUS):
        return "pas_interesse", 0.8
    if any(m in texte for m in MOTIFS_INTERET):
        return "interesse", 0.7
    return "inconnu", 0.0


PROMPT_CLASSEMENT = """Tu classes la reponse d'un prospect a un courriel de \
prospection B2B. Reponds uniquement par un objet JSON, sans texte autour :
{"categorie": "...", "confiance": 0.0}

Categories possibles :
- "interesse" : la personne veut la suite (question, demande d'info, rendez-vous)
- "pas_interesse" : refus clair ou poli
- "desinscription" : demande de ne plus etre contactee
- "auto" : absence du bureau, accuse de reception, message automatique
- "rebond" : erreur technique de remise
- "inconnu" : impossible de trancher

En cas de doute entre "interesse" et "inconnu", choisis "inconnu"."""


def classer_ia(client, modele: str, expediteur: str, objet: str,
               corps: str) -> Optional[tuple[str, float]]:
    """None si le modele est indisponible ou repond n'importe quoi."""
    try:
        brut = client.texte(
            modele=modele,
            systeme=PROMPT_CLASSEMENT,
            message=f"De : {expediteur}\nObjet : {objet}\n\n{corps[:2000]}",
            max_tokens=200,
        )
        trouve = re.search(r"\{.*\}", brut, flags=re.DOTALL)
        donnees = json.loads(trouve.group(0) if trouve else brut)
        categorie = str(donnees.get("categorie", "")).strip()
        confiance = float(donnees.get("confiance", 0.0))
    except Exception:
        return None
    if categorie not in ("interesse", "pas_interesse", "desinscription",
                         "auto", "rebond", "inconnu"):
        return None
    return categorie, max(0.0, min(1.0, confiance))


def classer(expediteur: str, objet: str, corps: str, client=None,
            modele: str = "") -> tuple[str, float]:
    categorie, confiance = classer_regles(expediteur, objet, corps)
    if categorie != "inconnu":
        return categorie, confiance
    if client is not None and modele:
        resultat = classer_ia(client, modele, expediteur, objet, corps)
        if resultat is not None:
            return resultat
    return "inconnu", 0.0


class SourceMessages(Protocol):
    """De quoi lire une boite. Remplace par une doublure dans les tests."""

    def messages(self, depuis_jours: int) -> Iterable[dict]: ...


class BoiteIMAP:
    """Lecture seule d'une boite IMAP. Aucun message n'est supprime ni deplace."""

    def __init__(self, hote: str, port: int, utilisateur: str,
                 mot_de_passe: str, dossier: str = "INBOX"):
        self.hote, self.port = hote, port
        self.utilisateur, self.mot_de_passe = utilisateur, mot_de_passe
        self.dossier = dossier

    def messages(self, depuis_jours: int = 14) -> list[dict]:
        depuis = (datetime.now(timezone.utc) - timedelta(days=depuis_jours))
        conn = imaplib.IMAP4_SSL(self.hote, self.port)
        try:
            conn.login(self.utilisateur, self.mot_de_passe)
            conn.select(self.dossier, readonly=True)
            critere = depuis.strftime("%d-%b-%Y")
            statut, donnees = conn.search(None, "SINCE", critere)
            if statut != "OK":
                return []
            resultats = []
            for uid in donnees[0].split():
                statut, brut = conn.fetch(uid, "(RFC822)")
                if statut != "OK" or not brut or not isinstance(brut[0], tuple):
                    continue
                resultats.append(self._decoder(uid.decode(), brut[0][1]))
            return resultats
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    @staticmethod
    def _decoder(uid: str, brut: bytes) -> dict:
        msg = email.message_from_bytes(brut)
        corps = ""
        if msg.is_multipart():
            for partie in msg.walk():
                if partie.get_content_type() == "text/plain":
                    charge = partie.get_payload(decode=True) or b""
                    corps = charge.decode(partie.get_content_charset() or "utf-8",
                                          errors="replace")
                    break
        else:
            charge = msg.get_payload(decode=True) or b""
            corps = charge.decode(msg.get_content_charset() or "utf-8",
                                  errors="replace")
        try:
            recu = parsedate_to_datetime(msg["Date"]).astimezone(timezone.utc)
            recu_iso = recu.isoformat(timespec="seconds")
        except Exception:
            recu_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return {
            "uid": uid,
            "expediteur": parseaddr(_texte(msg["From"]))[1].lower(),
            "objet": _texte(msg["Subject"]),
            "corps": corps,
            "recu_le": recu_iso,
            "in_reply_to": (msg["In-Reply-To"] or "").strip(),
            "references": (msg["References"] or "").strip(),
        }


def _rattacher(base: Base, brut: dict):
    """Retrouve (message envoye, destinataire) a partir des en-tetes."""
    identifiants = []
    if brut.get("in_reply_to"):
        identifiants.append(brut["in_reply_to"])
    identifiants.extend(re.findall(r"<[^>]+>", brut.get("references", "")))
    for identifiant in identifiants:
        ligne = base.message_par_smtp_id(identifiant.strip())
        if ligne is not None:
            return ligne, base.destinataire(ligne["destinataire_id"])
    # Sans en-tete de rattachement (certains clients les perdent), on retombe
    # sur l'adresse : suffisant, une adresse n'est dans qu'une campagne active.
    dest = base.destinataire_par_email(brut.get("expediteur", ""))
    if dest is None:
        return None, None
    envoyes = [m for m in base.messages(dest.id) if m["statut"] == "envoye"]
    return (envoyes[-1] if envoyes else None), dest


def relever(base: Base, reglages, opposition: ListeOpposition,
            source: SourceMessages, client=None, depuis_jours: int = 14,
            quand=None) -> dict:
    """Lit la boite, classe, applique les effets. Idempotent (uid unique).

    `quand` sert de reference pour les reports (absence du bureau) : passe
    explicitement, le releve devient reproductible.
    """
    bilan = {"lus": 0, "rattaches": 0, "nouveaux": 0, "ignores": 0,
             "par_categorie": {}}
    for brut in source.messages(depuis_jours):
        bilan["lus"] += 1
        ligne_message, dest = _rattacher(base, brut)
        if dest is None:
            bilan["ignores"] += 1
            continue
        bilan["rattaches"] += 1
        corps = nettoyer_citation(brut.get("corps", ""))
        categorie, _confiance = classer(
            brut.get("expediteur", ""), brut.get("objet", ""), corps,
            client=client, modele=reglages.modele_classement_actif)
        reponse = Reponse(
            destinataire_id=dest.id,
            message_id=ligne_message["id"] if ligne_message is not None else None,
            recu_le=brut.get("recu_le", ""),
            expediteur=brut.get("expediteur", ""),
            objet=brut.get("objet", ""),
            extrait=corps[:1500],
            categorie=categorie,
        )
        if base.enregistrer_reponse(reponse, imap_uid=str(brut.get("uid", ""))) is None:
            continue                      # deja relevee lors d'un passage precedent
        bilan["nouveaux"] += 1
        bilan["par_categorie"][categorie] = \
            bilan["par_categorie"].get(categorie, 0) + 1
        effet = appliquer_reponse(base, opposition, dest, categorie, quand)
        base.journaliser("reponse_traitee", dest.email,
                         {"categorie": categorie, "effet": effet})
    return bilan


def source_par_defaut(reglages) -> Optional[BoiteIMAP]:
    """None si la boite n'est pas configuree : le releve est alors indisponible."""
    mot_de_passe = reglages.secret(reglages.imap_variable_mdp)
    if not (reglages.imap_hote and reglages.imap_utilisateur and mot_de_passe):
        return None
    return BoiteIMAP(reglages.imap_hote, int(reglages.imap_port),
                     reglages.imap_utilisateur, mot_de_passe,
                     reglages.imap_dossier)
