"""Doublures communes : aucun test ne touche au reseau ni a une vraie boite."""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mailing.config import Reglages          # noqa: E402
from mailing.conformite import ListeOpposition  # noqa: E402
from mailing.models import Campagne, Destinataire  # noqa: E402
from mailing.storage import Base             # noqa: E402

# Heure de reference : un mardi 10 h UTC, dans la fenetre d'envoi.
MAINTENANT = datetime(2026, 8, 4, 10, 0, 0, tzinfo=timezone.utc)


# Variables portant un secret reel sur le poste. `mailing.web.app` charge les
# fichiers de secrets a l'import, donc sans ce nettoyage un test passerait ou
# echouerait selon que la machine est configuree ou non.
VARIABLES_SECRETES = ("MAILING_SMTP_MDP", "MAILING_IMAP_MDP", "BREVO_API_KEY",
                      "ANTHROPIC_API_KEY", "MISTRAL_API_KEY")


@pytest.fixture(autouse=True)
def sans_secrets_du_poste(monkeypatch):
    """Aucun test ne depend de la configuration reelle de la machine."""
    for nom in VARIABLES_SECRETES:
        monkeypatch.delenv(nom, raising=False)


@pytest.fixture
def reglages(tmp_path) -> Reglages:
    return Reglages(
        expediteur_nom="Prenom Nom",
        expediteur_email="contact@exemple.fr",
        identite="Structure, Prenom Nom, 00000 Ville, France.",
        signature="Prenom Nom\nStructure, https://votre-site.fr",
        fournisseur="console",
        quota_jour=5,
        delai_min_s=0,
        delai_max_s=0,
        ia_active=False,
        validation_auto=False,
    )


@pytest.fixture
def base(tmp_path) -> Base:
    b = Base(tmp_path / "mailing.db")
    yield b
    b.fermer()


@pytest.fixture
def opposition(tmp_path) -> ListeOpposition:
    chemin = tmp_path / "liste-opposition.txt"
    chemin.write_text("# liste de test\n", encoding="utf-8")
    return ListeOpposition(chemin)


@pytest.fixture
def campagne(base) -> Campagne:
    c = Campagne(nom="Notaires Vendee", segment="notaires",
                 proposition="L'outil retire les donnees personnelles d'un dossier "
                             "avant de l'envoyer a une IA",
                 objectif="un appel de quinze minutes",
                 relances="3,7", statut="active")
    c.id = base.creer_campagne(c)
    return c


@pytest.fixture
def destinataire(base, campagne) -> Destinataire:
    d = Destinataire(campagne_id=campagne.id, email="contact@etude-dubois.fr",
                     nom="Etude Dubois", ville="La Roche-sur-Yon",
                     segment="notaires", site="https://etude-dubois.fr",
                     titre="Etude Dubois, notaires associes",
                     signaux="rgpd, dematerialisation", score=72)
    d.id = base.ajouter_destinataire(d)
    return d


class ClientFactice:
    """Faux client IA : renvoie un texte fixe, ou leve si on le lui demande."""

    def __init__(self, sortie: str = "", echoue: bool = False):
        self.sortie = sortie
        self.echoue = echoue
        self.appels: list[dict] = []

    def texte(self, modele: str, systeme: str, message: str,
              max_tokens: int = 700) -> str:
        self.appels.append({"modele": modele, "systeme": systeme,
                            "message": message})
        if self.echoue:
            raise RuntimeError("modele indisponible")
        return self.sortie


class SourceFactice:
    """Fausse boite de reception."""

    def __init__(self, messages: list[dict]):
        self._messages = messages

    def messages(self, depuis_jours: int = 14):
        return list(self._messages)


@pytest.fixture
def client_factice():
    return ClientFactice


@pytest.fixture
def source_factice():
    return SourceFactice


SCHEMA_LEADS = """
CREATE TABLE leads (
    email TEXT PRIMARY KEY, siren TEXT, nom TEXT, segment TEXT, type_email TEXT,
    site TEXT, source_url TEXT, ville TEXT, code_postal TEXT, departement TEXT,
    tranche_effectif TEXT, naf TEXT, source TEXT, titre TEXT, accroche TEXT,
    signaux TEXT, angle TEXT, score INTEGER, raisons TEXT, statut TEXT,
    collecte_le TEXT, exporte_le TEXT
);
"""


@pytest.fixture
def base_leads(tmp_path) -> Path:
    """Copie minimale du schema de leadgen, avec des cas pieges."""
    chemin = tmp_path / "leads.db"
    conn = sqlite3.connect(chemin)
    conn.executescript(SCHEMA_LEADS)
    lignes = [
        # deux adresses pour la meme structure : une seule doit passer
        ("contact@etude-alpha.fr", "111", "Etude Alpha", "notaires", "generique",
         "https://etude-alpha.fr", "Etude Alpha, notaires", "Nantes", 80, "rgpd, ia"),
        ("marie.durand@etude-alpha.fr", "111", "Etude Alpha", "notaires", "nominatif",
         "https://etude-alpha.fr", "Etude Alpha, notaires", "Nantes", 78, "rgpd, ia"),
        ("contact@cabinet-beta.fr", "222", "Cabinet Beta", "avocats", "generique",
         "https://cabinet-beta.fr", "Cabinet Beta", "Angers", 65, ""),
        # donnees SIRENE brutes : tout en capitales, comme dans la vraie base
        ("info@cabinet-gamma.fr", "333", "SELARL CABINET GAMMA", "notaires",
         "generique", "https://cabinet-gamma.fr", "Cabinet Gamma",
         "CHATEAUNEUF-SUR-LOIRE", 60, "famille-succession"),
        # score trop faible
        ("contact@petit-delta.fr", "444", "Delta", "notaires", "generique",
         "https://petit-delta.fr", "Delta", "Poitiers", 20, ""),
        # adresse technique : jamais prospectee
        ("postmaster@epsilon.fr", "555", "Epsilon", "notaires", "generique",
         "https://epsilon.fr", "Epsilon", "Nantes", 90, ""),
    ]
    conn.executemany(
        "INSERT INTO leads (email, siren, nom, segment, type_email, site, titre,"
        " ville, score, signaux, statut) VALUES (?,?,?,?,?,?,?,?,?,?, 'nouveau')",
        lignes)
    conn.commit()
    conn.close()
    return chemin
