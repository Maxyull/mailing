"""Un echec d'envoi ne doit jamais faire disparaitre un destinataire.

Incident du 03/08/2026, en reel : le serveur d'envoi a ferme la session au bout
de trois messages. Les quatre suivants sont passes en statut `erreur`, et le
lot du lendemain ne les a pas repris, parce qu'il ne regarde que les `valide`.
Quatre destinataires valides a la main etaient sortis de la campagne sans que
rien ne le signale.

Deux garde-fous, testes ici de bout en bout : l'expediteur ouvre une connexion
par message (cause), et `reprendre_messages_en_erreur` remet en file ce qui a
echoue malgre tout (consequence).
"""

from __future__ import annotations

import random

from mailing import boucle
from mailing.envoi import Expediteur, ExpediteurConsole, ResultatEnvoi
from mailing.models import Destinataire

from conftest import MAINTENANT


class ExpediteurCapricieux(Expediteur):
    """Accepte `avant_de_couper` messages, puis refuse tout le reste.

    C'est le comportement observe du serveur : il ne rebondit pas, il refuse
    l'expediteur au moment du `MAIL FROM`.
    """

    nom = "capricieux"

    def __init__(self, avant_de_couper: int):
        self.avant_de_couper = avant_de_couper
        self.envoyes: list = []

    def envoyer(self, msg) -> ResultatEnvoi:
        if len(self.envoyes) >= self.avant_de_couper:
            return ResultatEnvoi(
                ok=False,
                erreur="SMTPSenderRefused: (221, b'Service closing transmission "
                       "channel', 'contact@exemple.fr')")
        self.envoyes.append(msg)
        return ResultatEnvoi(ok=True, message_id=msg["Message-ID"] or "")


def _preparer(base, reglages, campagne, opposition, combien: int):
    for i in range(combien):
        base.ajouter_destinataire(Destinataire(
            campagne_id=campagne.id, email=f"contact{i}@exemple{i}.fr",
            nom=f"Structure {i}", ville="Nantes", segment="notaires",
            score=90 - i))
    boucle.rediger_lot(base, reglages, campagne, opposition, limite=combien,
                       alea=random.Random(0), quand=MAINTENANT)
    for d in base.destinataires(campagne.id):
        for m in base.messages(d.id):
            if m["statut"] == "brouillon":
                base.maj_message(m["id"], statut="valide")


def _envoyer(base, reglages, expediteur, opposition, campagne):
    return boucle.envoyer_lot(base, reglages, expediteur, opposition,
                              campagne.id, limite=10, quand=MAINTENANT,
                              ignorer_fenetre=True)


def test_les_echecs_sortent_de_la_file_puis_y_reviennent(base, reglages, campagne,
                                                         opposition, tmp_path):
    reglages.quota_jour = 10
    _preparer(base, reglages, campagne, opposition, 5)

    bilan = _envoyer(base, reglages, ExpediteurCapricieux(3), opposition, campagne)
    assert bilan["envoyes"] == 3 and bilan["erreurs"] == 2

    # le mal : les deux echecs ne sont plus dans la file, et le lot suivant
    # ne les verrait jamais
    horodat = MAINTENANT.isoformat(timespec="seconds")
    assert base.a_envoyer(campagne.id, horodat) == []

    assert base.reprendre_messages_en_erreur(campagne.id) == 2
    assert len(base.a_envoyer(campagne.id, horodat)) == 2

    # et ils partent vraiment, sur un expediteur qui fonctionne
    bilan = _envoyer(base, reglages, ExpediteurConsole(tmp_path / "boite"),
                     opposition, campagne)
    assert bilan["envoyes"] == 2 and bilan["erreurs"] == 0


def test_la_reprise_ne_reexpedie_pas_ce_qui_est_deja_parti(base, reglages,
                                                           campagne, opposition,
                                                           tmp_path):
    """`a_envoyer` exige `m.etape = d.etape + 1` : c'est ce qui protege du
    double envoi si quelqu'un repasse un message parti en `valide`."""
    reglages.quota_jour = 10
    _preparer(base, reglages, campagne, opposition, 3)
    expediteur = ExpediteurConsole(tmp_path / "boite")
    assert _envoyer(base, reglages, expediteur, opposition, campagne)["envoyes"] == 3

    base.reprendre_messages_en_erreur(campagne.id)
    bilan = _envoyer(base, reglages, expediteur, opposition, campagne)
    assert bilan["envoyes"] == 0
    assert len(expediteur.envoyes) == 3


def test_un_echec_ne_consomme_pas_le_quota(base, reglages, campagne, opposition):
    """Sinon une panne du serveur d'envoi brulerait la journee sans qu'un seul
    message ne parte."""
    reglages.quota_jour = 10
    _preparer(base, reglages, campagne, opposition, 5)
    _envoyer(base, reglages, ExpediteurCapricieux(3), opposition, campagne)
    assert base.envois_du_jour(MAINTENANT.date().isoformat()) == 3
