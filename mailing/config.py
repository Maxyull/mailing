"""Chemins, secrets et reglages d'envoi.

Regle : aucun mot de passe dans `config/reglages.json`. Le fichier ne contient
que le NOM de la variable d'environnement qui porte le secret, la valeur reste
dans `../secrets/mailing.env`, hors du depot.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
CHEMIN_BASE = RACINE / "data" / "mailing.db"
CHEMIN_REGLAGES = RACINE / "config" / "reglages.json"
DOSSIER_BOITE_TEST = RACINE / "data" / "boite-test"

# Sources partagees avec leadgen. La liste d'opposition est UNE seule liste
# pour les deux outils : une desinscription obtenue ici doit aussi proteger la
# prochaine collecte, sinon la personne est recontactee au lot suivant.
RACINE_LEADGEN = RACINE.parent / "leadgen"
CHEMIN_LEADS = RACINE_LEADGEN / "data" / "leads.db"
CHEMIN_OPPOSITION = RACINE_LEADGEN / "data" / "liste-opposition.txt"


def trouver_coffre(racine: Path = RACINE) -> Path:
    """Le dossier `secrets/` le plus proche en remontant depuis le projet.

    On remonte au lieu de supposer `../secrets` : le projet peut etre range
    plus ou moins profond sur le poste sans que le chargement casse en silence.
    """
    for parent in racine.parents:
        if (parent / "secrets").is_dir():
            return parent / "secrets"
    return racine.parent / "secrets"


# Les secrets vivent hors du depot, dans le coffre commun du poste.
CHEMIN_SECRETS = trouver_coffre() / "mailing.env"

# Un fichier de secrets peut en designer d'autres, quand une cle est deja posee
# ailleurs sur le poste : recopier un secret dans deux fichiers, c'est en
# oublier un le jour ou on le revoque. Les chemins vivent dans le fichier local
# (variable `SECRETS_SUPPLEMENTAIRES`, separes par `;`), jamais dans le code.
VARIABLE_SECRETS_EN_PLUS = "SECRETS_SUPPLEMENTAIRES"


def charger_secrets(chemin: Path | str = CHEMIN_SECRETS) -> list[str]:
    """Injecte les CLE=valeur du fichier dans l'environnement du process.

    Une variable deja definie dans l'environnement n'est jamais ecrasee.
    Retourne les noms charges (jamais les valeurs : rien dans les logs).
    """
    chemin = Path(chemin)
    if not chemin.exists():
        return []
    charges = []
    for ligne in chemin.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, _, valeur = ligne.partition("=")
        cle, valeur = cle.strip(), valeur.strip().strip('"').strip("'")
        if cle and valeur and not os.environ.get(cle):
            os.environ[cle] = valeur
            charges.append(cle)
    return charges


def charger_tous_les_secrets() -> list[str]:
    """Le fichier local d'abord, puis ceux qu'il designe pour ce qui manque."""
    charges = charger_secrets(CHEMIN_SECRETS)
    en_plus = os.environ.get(VARIABLE_SECRETS_EN_PLUS, "")
    for chemin in (p.strip() for p in en_plus.split(";")):
        if chemin:
            charges += charger_secrets(chemin)
    return charges


@dataclass
class Reglages:
    """Tout ce qui change d'une installation a l'autre."""

    # --- identite de l'expediteur (obligatoire dans chaque mail) ---
    expediteur_nom: str = "Prenom Nom"
    expediteur_email: str = "contact@exemple.fr"
    repondre_a: str = ""              # vide = meme adresse que l'expediteur
    identite: str = ("Structure, Prenom Nom, 00000 Ville, France. "
                     "Vous recevez ce message à une adresse professionnelle "
                     "publiée sur le site de votre structure.")
    signature: str = "Prenom Nom\nStructure, https://votre-site.fr"

    # --- transport ---
    # console : rien ne part, les mails sont ecrits dans data/boite-test/
    fournisseur: str = "console"      # console | smtp | brevo
    smtp_hote: str = ""
    smtp_port: int = 587
    smtp_utilisateur: str = ""
    smtp_variable_mdp: str = "MAILING_SMTP_MDP"
    brevo_variable_cle: str = "BREVO_API_KEY"

    # --- releve des reponses ---
    imap_hote: str = ""
    imap_port: int = 993
    imap_utilisateur: str = ""
    imap_variable_mdp: str = "MAILING_IMAP_MDP"
    imap_dossier: str = "INBOX"

    # --- cadence ---
    # 40/jour : on reste sous le radar des filtres, et c'est deja beaucoup de
    # reponses a traiter a la main pour une personne seule.
    quota_jour: int = 40
    delai_min_s: int = 45             # entre deux envois
    delai_max_s: int = 240
    heure_debut: int = 9              # heure locale
    heure_fin: int = 18
    jours_ouvres: list = field(default_factory=lambda: [0, 1, 2, 3, 4])

    # --- desinscription ---
    # Si une URL publique est configuree, elle est utilisee. Sinon on retombe
    # sur la reponse « STOP », qui est un moyen d'opposition valable et que le
    # releve IMAP sait traiter tout seul.
    url_desinscription: str = ""

    # --- redaction ---
    ia_active: bool = True
    # auto : on prend ce qui est disponible, Anthropic d'abord.
    fournisseur_ia: str = "auto"      # auto | anthropic | mistral | aucun
    modele_redaction: str = "claude-sonnet-5"
    modele_classement: str = "claude-haiku-4-5-20251001"
    variable_cle_ia: str = "ANTHROPIC_API_KEY"
    # Version epinglee, pas un alias `-latest` : un alias qui bascule change le
    # style des messages sans prevenir.
    modele_redaction_mistral: str = "mistral-small-2603"
    modele_classement_mistral: str = "mistral-small-2603"
    variable_cle_mistral: str = "MISTRAL_API_KEY"
    max_mots: int = 130

    # --- garde-fous ---
    # Faux par defaut : aucun mail ne part sans un clic humain sur « valider ».
    validation_auto: bool = False

    @classmethod
    def charger(cls, chemin: Path | str = CHEMIN_REGLAGES) -> "Reglages":
        chemin = Path(chemin)
        if not chemin.exists():
            return cls()
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
        connus = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in donnees.items() if k in connus})

    def enregistrer(self, chemin: Path | str = CHEMIN_REGLAGES) -> None:
        chemin = Path(chemin)
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # --- derives -------------------------------------------------------
    @property
    def adresse_reponse(self) -> str:
        return self.repondre_a or self.expediteur_email

    def secret(self, nom_variable: str) -> str:
        return os.environ.get(nom_variable, "")

    def fournisseur_ia_actif(self) -> str:
        """Quel moteur de redaction est reellement utilisable maintenant.

        Chaine vide = aucun, on ecrira avec le gabarit. C'est un etat normal,
        pas une panne : l'interface l'affiche au lieu de le taire.
        """
        if not self.ia_active or self.fournisseur_ia == "aucun":
            return ""
        cles = {"anthropic": self.variable_cle_ia,
                "mistral": self.variable_cle_mistral}
        if self.fournisseur_ia in cles:
            return self.fournisseur_ia if self.secret(cles[self.fournisseur_ia]) else ""
        # auto : Anthropic d'abord, Mistral ensuite.
        for nom in ("anthropic", "mistral"):
            if self.secret(cles[nom]):
                return nom
        return ""

    @property
    def modele_redaction_actif(self) -> str:
        if self.fournisseur_ia_actif() == "mistral":
            return self.modele_redaction_mistral
        return self.modele_redaction

    @property
    def modele_classement_actif(self) -> str:
        if self.fournisseur_ia_actif() == "mistral":
            return self.modele_classement_mistral
        return self.modele_classement

    def manques(self) -> list[str]:
        """Ce qui empeche d'envoyer pour de vrai, en clair."""
        problemes = []
        if not self.expediteur_email or "@" not in self.expediteur_email:
            problemes.append("adresse d'expedition absente ou invalide")
        if self.fournisseur == "smtp":
            if not self.smtp_hote:
                problemes.append("hote SMTP absent")
            if not self.secret(self.smtp_variable_mdp):
                problemes.append(
                    f"mot de passe SMTP absent (variable {self.smtp_variable_mdp})")
        elif self.fournisseur == "brevo":
            if not self.secret(self.brevo_variable_cle):
                problemes.append(
                    f"cle Brevo absente (variable {self.brevo_variable_cle})")
        elif self.fournisseur != "console":
            problemes.append(f"fournisseur inconnu : {self.fournisseur}")
        return problemes
