"""Transport des messages : console (essai a blanc), SMTP, Brevo.

Le mail est envoye en texte brut, sans pixel de tracage et sans HTML : c'est
ce qui passe le mieux les filtres pour un message de personne a personne, et
c'est ce qui correspond a ce qu'on pretend etre.
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from pathlib import Path
from typing import Optional

from .conformite import entete_desinscription


@dataclass
class ResultatEnvoi:
    ok: bool
    message_id: str = ""
    erreur: str = ""


def nouvel_identifiant(adresse_expediteur: str) -> str:
    domaine = adresse_expediteur.partition("@")[2] or "localhost"
    return make_msgid(domain=domaine)


def construire(destinataire: str, objet: str, corps: str, reglages,
               message_id: str, repondre_a_id: str = "",
               quand: Optional[datetime] = None) -> EmailMessage:
    """Assemble le message SMTP complet, en-tetes de conformite comprises."""
    msg = EmailMessage()
    msg["From"] = formataddr((reglages.expediteur_nom, reglages.expediteur_email))
    msg["To"] = destinataire
    msg["Subject"] = objet
    msg["Message-ID"] = message_id
    msg["Date"] = format_datetime(quand or datetime.now(timezone.utc))
    if reglages.adresse_reponse != reglages.expediteur_email:
        msg["Reply-To"] = reglages.adresse_reponse
    # Obligatoire cote conformite, et attendu par les filtres anti-spam.
    msg["List-Unsubscribe"] = entete_desinscription(reglages)
    if repondre_a_id:
        # Rattache la relance au premier message : la conversation reste
        # groupee chez le destinataire, qui retrouve le contexte.
        msg["In-Reply-To"] = repondre_a_id
        msg["References"] = repondre_a_id
    msg.set_content(corps, subtype="plain", charset="utf-8")
    return msg


class Expediteur:
    nom = "abstrait"

    def envoyer(self, msg: EmailMessage) -> ResultatEnvoi:
        raise NotImplementedError

    def fermer(self) -> None:
        pass


class ExpediteurConsole(Expediteur):
    """Essai a blanc : rien ne part, chaque mail est ecrit dans un fichier .eml.

    C'est le mode par defaut, et c'est volontaire : tant que le transport n'est
    pas configure, une erreur de manipulation ne peut pas expedier 40 mails.
    """

    nom = "console"

    def __init__(self, dossier: Path | str):
        self.dossier = Path(dossier)
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.envoyes: list[EmailMessage] = []

    def envoyer(self, msg: EmailMessage) -> ResultatEnvoi:
        self.envoyes.append(msg)
        identifiant = msg["Message-ID"] or ""
        sur = "".join(c if c.isalnum() else "-" for c in identifiant)[:60]
        chemin = self.dossier / f"{len(self.envoyes):04d}-{sur or 'message'}.eml"
        chemin.write_text(msg.as_string(), encoding="utf-8")
        return ResultatEnvoi(ok=True, message_id=identifiant)


class ExpediteurSMTP(Expediteur):
    """Envoi par la boite du domaine. La connexion est gardee ouverte."""

    nom = "smtp"

    def __init__(self, hote: str, port: int, utilisateur: str, mot_de_passe: str):
        self.hote, self.port = hote, port
        self.utilisateur, self.mot_de_passe = utilisateur, mot_de_passe
        self._conn: Optional[smtplib.SMTP] = None

    def _connexion(self) -> smtplib.SMTP:
        if self._conn is not None:
            try:
                self._conn.noop()
                return self._conn
            except Exception:
                self._conn = None
        if self.port == 465:
            conn = smtplib.SMTP_SSL(self.hote, self.port, timeout=30,
                                    context=ssl.create_default_context())
        else:
            conn = smtplib.SMTP(self.hote, self.port, timeout=30)
            conn.starttls(context=ssl.create_default_context())
        if self.utilisateur:
            conn.login(self.utilisateur, self.mot_de_passe)
        self._conn = conn
        return conn

    def envoyer(self, msg: EmailMessage) -> ResultatEnvoi:
        try:
            self._connexion().send_message(msg)
        except Exception as exc:
            self._conn = None
            return ResultatEnvoi(ok=False, erreur=f"{type(exc).__name__}: {exc}")
        return ResultatEnvoi(ok=True, message_id=msg["Message-ID"] or "")

    def fermer(self) -> None:
        if self._conn is not None:
            try:
                self._conn.quit()
            except Exception:
                pass
            self._conn = None


class ExpediteurBrevo(Expediteur):
    """API transactionnelle Brevo (serveurs en France, offre gratuite 300/jour)."""

    nom = "brevo"
    URL = "https://api.brevo.com/v3/smtp/email"

    def __init__(self, cle: str, client=None):
        self.cle = cle
        if client is None:
            import httpx      # import tardif : dependance optionnelle
            client = httpx.Client(timeout=30)
        self.client = client

    def envoyer(self, msg: EmailMessage) -> ResultatEnvoi:
        corps = msg.get_content()
        entetes = {"Message-Id": msg["Message-ID"] or ""}
        for cle in ("List-Unsubscribe", "In-Reply-To", "References"):
            if msg[cle]:
                entetes[cle] = msg[cle]
        charge = {
            "sender": {"name": msg["From"].split("<")[0].strip().strip('"'),
                       "email": msg["From"].split("<")[-1].strip(" >")},
            "to": [{"email": msg["To"]}],
            "subject": msg["Subject"],
            "textContent": corps,
            "headers": entetes,
        }
        if msg["Reply-To"]:
            charge["replyTo"] = {"email": msg["Reply-To"]}
        try:
            reponse = self.client.post(
                self.URL, json=charge,
                headers={"api-key": self.cle, "accept": "application/json"})
            if reponse.status_code >= 300:
                return ResultatEnvoi(
                    ok=False, erreur=f"brevo {reponse.status_code}: {reponse.text[:200]}")
        except Exception as exc:
            return ResultatEnvoi(ok=False, erreur=f"{type(exc).__name__}: {exc}")
        return ResultatEnvoi(ok=True, message_id=msg["Message-ID"] or "")

    def fermer(self) -> None:
        fermer = getattr(self.client, "close", None)
        if callable(fermer):
            fermer()


def fabriquer(reglages, dossier_console: Path | str) -> Expediteur:
    """Construit l'expediteur decrit par les reglages.

    Toute configuration incomplete retombe sur la console : mieux vaut ne rien
    envoyer que d'envoyer avec des identifiants a moitie renseignes.
    """
    if reglages.fournisseur == "smtp" and not reglages.manques():
        return ExpediteurSMTP(
            reglages.smtp_hote, int(reglages.smtp_port),
            reglages.smtp_utilisateur or reglages.expediteur_email,
            reglages.secret(reglages.smtp_variable_mdp))
    if reglages.fournisseur == "brevo" and not reglages.manques():
        return ExpediteurBrevo(reglages.secret(reglages.brevo_variable_cle))
    return ExpediteurConsole(dossier_console)
