import smtplib

import pytest

from mailing.envoi import (ExpediteurBrevo, ExpediteurConsole, ExpediteurSMTP,
                          construire, fabriquer, nouvel_identifiant)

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


# --- SMTP -----------------------------------------------------------------
#
# Regression du 03/08/2026 : la connexion etait gardee ouverte d'un message a
# l'autre, le serveur la fermait apres quelques messages, et 4 envois sur 10
# etaient perdus sur un « 221 Service closing transmission channel ».

class ConnexionFactice:
    """Session SMTP jetable. Aucun reseau."""

    def __init__(self, serveur):
        self.serveur = serveur
        self.recus: list = []
        self.fermee = False

    def send_message(self, msg):
        if (self.serveur.refuse_tout
                or (self.serveur.messages_par_session
                    and len(self.recus) >= self.serveur.messages_par_session)):
            raise smtplib.SMTPSenderRefused(
                221, b"exemple.fr Service closing transmission channel",
                "contact@exemple.fr")
        self.recus.append(msg)
        self.serveur.recus.append(msg)

    def quit(self):
        if self.serveur.quit_leve:
            raise smtplib.SMTPServerDisconnected("session deja fermee")
        self.fermee = True

    def close(self):
        self.fermee = True


class ServeurSMTPFactice:
    """Ferme la session au bout de `messages_par_session` messages, comme le
    fait le serveur d'envoi reel.

    `messages_par_session=0` veut dire illimite.
    """

    def __init__(self, messages_par_session: int = 0, quit_leve: bool = False,
                 connexion_leve: bool = False, refuse_tout: bool = False):
        self.messages_par_session = messages_par_session
        self.quit_leve = quit_leve
        self.connexion_leve = connexion_leve
        self.refuse_tout = refuse_tout
        self.connexions: list[ConnexionFactice] = []
        self.recus: list = []

    def connecter(self):
        if self.connexion_leve:
            raise smtplib.SMTPAuthenticationError(535, b"mot de passe refuse")
        conn = ConnexionFactice(self)
        self.connexions.append(conn)
        return conn


@pytest.fixture
def smtp_factice(monkeypatch):
    def brancher(**kw):
        serveur = ServeurSMTPFactice(**kw)
        expediteur = ExpediteurSMTP("hote", 587, "utilisateur", "mdp")
        monkeypatch.setattr(expediteur, "_connexion", serveur.connecter)
        return expediteur, serveur
    return brancher


def _message(reglages, n: int = 0):
    return construire(f"contact{n}@exemple.fr", "Objet", "Corps", reglages,
                      f"<{n}@exemple.fr>", quand=MAINTENANT)


def test_smtp_ouvre_une_connexion_par_message(smtp_factice, reglages):
    expediteur, serveur = smtp_factice()
    for n in range(3):
        assert expediteur.envoyer(_message(reglages, n)).ok
    assert len(serveur.connexions) == 3
    assert all(c.fermee for c in serveur.connexions)   # rien ne reste ouvert


def test_smtp_survit_a_une_session_fermee_par_le_serveur(smtp_factice, reglages):
    """Le cas reel : le serveur coupe au bout de 3 messages par session.

    Avec la connexion gardee ouverte, les envois 4 a 10 echouaient tous. Une
    connexion par message les fait tous passer.
    """
    expediteur, serveur = smtp_factice(messages_par_session=3)
    resultats = [expediteur.envoyer(_message(reglages, n)) for n in range(10)]
    assert all(r.ok for r in resultats)
    assert len(serveur.recus) == 10


def test_smtp_signale_une_erreur_sans_lever_et_raccroche(smtp_factice, reglages):
    expediteur, serveur = smtp_factice(refuse_tout=True)
    resultat = expediteur.envoyer(_message(reglages))
    assert not resultat.ok
    assert "SMTPSenderRefused" in resultat.erreur
    assert serveur.connexions[-1].fermee      # pas de session laissee ouverte


def test_smtp_n_envoie_jamais_deux_fois_le_meme_message(smtp_factice, reglages):
    """Pas de reessai automatique : un prospect ne recoit pas deux fois le
    meme courriel parce que le serveur a bronche."""
    expediteur, serveur = smtp_factice(messages_par_session=3)
    for n in range(6):
        expediteur.envoyer(_message(reglages, n))
    identifiants = [m["Message-ID"] for m in serveur.recus]
    assert len(identifiants) == len(set(identifiants))


def test_smtp_echec_de_connexion_ne_leve_pas(smtp_factice, reglages):
    expediteur, _ = smtp_factice(connexion_leve=True)
    resultat = expediteur.envoyer(_message(reglages))
    assert not resultat.ok and "SMTPAuthenticationError" in resultat.erreur


def test_smtp_un_quit_qui_echoue_ne_masque_pas_un_envoi_reussi(smtp_factice,
                                                               reglages):
    """Le serveur a deja raccroche : `quit` leve, mais le message est parti."""
    expediteur, serveur = smtp_factice(quit_leve=True)
    assert expediteur.envoyer(_message(reglages)).ok
    assert len(serveur.recus) == 1
    assert serveur.connexions[0].fermee       # rabattu sur `close`


def test_smtp_fermer_est_sans_effet_et_ne_leve_pas(smtp_factice, reglages):
    expediteur, _ = smtp_factice()
    expediteur.envoyer(_message(reglages))
    expediteur.fermer()
    expediteur.fermer()
