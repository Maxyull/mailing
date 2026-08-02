"""Choix du moteur de redaction et client Mistral, sans aucun appel reseau."""

import pytest

from mailing.config import Reglages, charger_secrets, charger_tous_les_secrets
from mailing.redaction import ClientMistral, client_par_defaut


@pytest.fixture(autouse=True)
def sans_cles(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)


def test_aucune_cle_aucun_moteur():
    reglages = Reglages()
    assert reglages.fournisseur_ia_actif() == ""
    assert client_par_defaut(reglages) is None


def test_auto_prend_anthropic_en_premier(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("MISTRAL_API_KEY", "m")
    reglages = Reglages()
    assert reglages.fournisseur_ia_actif() == "anthropic"
    assert reglages.modele_redaction_actif == reglages.modele_redaction


def test_auto_bascule_sur_mistral_si_seule_cle_disponible(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "m")
    reglages = Reglages()
    assert reglages.fournisseur_ia_actif() == "mistral"
    assert reglages.modele_redaction_actif == reglages.modele_redaction_mistral
    assert reglages.modele_classement_actif == reglages.modele_classement_mistral
    assert isinstance(client_par_defaut(reglages), ClientMistral)


def test_moteur_impose_sans_sa_cle_ne_bascule_pas(monkeypatch):
    """Choisir mistral explicitement sans sa cle ne doit pas partir chez l'autre."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    reglages = Reglages(fournisseur_ia="mistral")
    assert reglages.fournisseur_ia_actif() == ""
    assert client_par_defaut(reglages) is None


def test_ia_desactivee_ou_moteur_aucun(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "m")
    assert Reglages(ia_active=False).fournisseur_ia_actif() == ""
    assert Reglages(fournisseur_ia="aucun").fournisseur_ia_actif() == ""


class ReponseFactice:
    def __init__(self, code=200, contenu="Bonjour, un message."):
        self.status_code = code
        self.text = "erreur"
        self._contenu = contenu

    def json(self):
        return {"choices": [{"message": {"content": self._contenu}}]}


class ClientHTTPFactice:
    def __init__(self, reponse=None):
        self.reponse = reponse or ReponseFactice()
        self.appels = []

    def post(self, url, json=None, headers=None):
        self.appels.append({"url": url, "json": json, "headers": headers})
        return self.reponse


def test_appel_mistral_bien_forme():
    http = ClientHTTPFactice()
    client = ClientMistral("cle-de-test", client=http)
    sortie = client.texte(modele="mistral-small-2603", systeme="consigne",
                          message="fiche", max_tokens=500)
    assert sortie == "Bonjour, un message."
    envoye = http.appels[0]
    assert envoye["url"].startswith("https://api.mistral.ai/")
    assert envoye["headers"]["Authorization"] == "Bearer cle-de-test"
    assert envoye["json"]["model"] == "mistral-small-2603"
    assert envoye["json"]["max_tokens"] == 500
    assert [m["role"] for m in envoye["json"]["messages"]] == ["system", "user"]


def test_erreur_mistral_levee_donc_repli_gabarit(destinataire, campagne, reglages):
    """Une panne du fournisseur ne doit jamais interrompre une campagne."""
    from mailing.redaction import rediger
    client = ClientMistral("cle", client=ClientHTTPFactice(ReponseFactice(code=429)))
    _, origine = rediger(destinataire, campagne, 1, reglages, client=client)
    assert origine == "gabarit"


def test_un_fichier_de_secrets_peut_en_designer_un_autre(tmp_path, monkeypatch):
    """Le fichier local est prioritaire, celui qu'il designe complete le reste.

    Ca evite de recopier une cle deja posee ailleurs sur le poste : un secret
    duplique est un secret qu'on oublie de revoquer au bon endroit.
    """
    import os

    ailleurs = tmp_path / "ailleurs.env"
    ailleurs.write_text("CLE_A=depuis-ailleurs\nCLE_B=depuis-ailleurs\n",
                        encoding="utf-8")
    local = tmp_path / "mailing.env"
    local.write_text(f"CLE_A=depuis-local\nSECRETS_SUPPLEMENTAIRES={ailleurs}\n",
                     encoding="utf-8")

    for nom in ("CLE_A", "CLE_B", "SECRETS_SUPPLEMENTAIRES"):
        monkeypatch.delenv(nom, raising=False)
    monkeypatch.setattr("mailing.config.CHEMIN_SECRETS", local)
    charger_tous_les_secrets()
    assert os.environ["CLE_A"] == "depuis-local"
    assert os.environ["CLE_B"] == "depuis-ailleurs"


def test_fichier_de_secrets_absent_ne_leve_pas(tmp_path):
    assert charger_secrets(tmp_path / "nexiste-pas.env") == []
