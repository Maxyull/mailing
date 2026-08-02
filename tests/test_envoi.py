from mailing.envoi import (ExpediteurBrevo, ExpediteurConsole, construire,
                          fabriquer, nouvel_identifiant)

from conftest import MAINTENANT


def test_entetes_de_conformite_presentes(reglages):
    identifiant = nouvel_identifiant(reglages.expediteur_email)
    msg = construire("contact@exemple.fr", "Une question", "Bonjour.",
                     reglages, identifiant, quand=MAINTENANT)
    assert msg["To"] == "contact@exemple.fr"
    assert msg["Message-ID"] == identifiant
    assert msg["List-Unsubscribe"].startswith("<mailto:")
    # l'identifiant porte le domaine de l'expediteur : c'est ce qui permet de
    # rattacher une reponse au bon message
    assert reglages.expediteur_email.partition("@")[2] in identifiant
    assert msg.get_content_type() == "text/plain"


def test_relance_rattachee_a_la_conversation(reglages):
    msg = construire("contact@exemple.fr", "Je remonte mon message", "Bonjour.",
                     reglages, "<b@exemple.fr>", repondre_a_id="<a@exemple.fr>",
                     quand=MAINTENANT)
    assert msg["In-Reply-To"] == "<a@exemple.fr>"
    assert msg["References"] == "<a@exemple.fr>"


def test_mode_console_ecrit_un_fichier_et_n_envoie_rien(reglages, tmp_path):
    expediteur = ExpediteurConsole(tmp_path / "boite")
    msg = construire("contact@exemple.fr", "Objet", "Corps", reglages,
                     "<a@exemple.fr>", quand=MAINTENANT)
    resultat = expediteur.envoyer(msg)
    assert resultat.ok
    fichiers = list((tmp_path / "boite").glob("*.eml"))
    assert len(fichiers) == 1
    assert "contact@exemple.fr" in fichiers[0].read_text(encoding="utf-8")


def test_configuration_incomplete_retombe_sur_la_console(reglages, tmp_path):
    reglages.fournisseur = "smtp"        # sans hote ni mot de passe
    expediteur = fabriquer(reglages, tmp_path / "boite")
    assert expediteur.nom == "console"


class ClientHTTPFactice:
    def __init__(self, code=201):
        self.code, self.appels = code, []

    def post(self, url, json=None, headers=None):
        self.appels.append({"url": url, "json": json, "headers": headers})
        return type("Reponse", (), {"status_code": self.code, "text": "{}"})()


def test_brevo_transmet_les_entetes(reglages):
    client = ClientHTTPFactice()
    expediteur = ExpediteurBrevo("cle-de-test", client=client)
    msg = construire("contact@exemple.fr", "Objet", "Corps", reglages,
                     "<a@exemple.fr>", quand=MAINTENANT)
    assert expediteur.envoyer(msg).ok
    charge = client.appels[0]["json"]
    assert charge["to"] == [{"email": "contact@exemple.fr"}]
    assert charge["sender"]["email"] == "contact@exemple.fr"
    assert charge["headers"]["List-Unsubscribe"].startswith("<mailto:")
    assert client.appels[0]["headers"]["api-key"] == "cle-de-test"


def test_brevo_signale_une_erreur_sans_lever(reglages):
    expediteur = ExpediteurBrevo("cle", client=ClientHTTPFactice(code=400))
    msg = construire("contact@exemple.fr", "Objet", "Corps", reglages,
                     "<a@exemple.fr>", quand=MAINTENANT)
    resultat = expediteur.envoyer(msg)
    assert not resultat.ok and "brevo 400" in resultat.erreur
