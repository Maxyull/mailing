"""La chaine complete doit etre pilotable sans interface web.

Sans ces commandes, brancher leadgen sur le mailing depuis une tache planifiee
oblige a simuler des formulaires HTTP.
"""

from __future__ import annotations

import pytest

from mailing import __main__ as cli
from mailing.storage import Base


@pytest.fixture
def cli_isole(tmp_path, base_leads, monkeypatch):
    """Redirige toutes les sources vers des fichiers de test."""
    chemin_base = tmp_path / "mailing.db"
    opposition = tmp_path / "liste-opposition.txt"
    opposition.write_text("contact@cabinet-beta.fr  # a exclure\n", encoding="utf-8")

    monkeypatch.setattr(cli, "CHEMIN_BASE", chemin_base)
    monkeypatch.setattr(cli, "CHEMIN_LEADS", base_leads)
    monkeypatch.setattr(cli, "CHEMIN_OPPOSITION", opposition)
    monkeypatch.setattr(cli, "CHEMIN_REGLAGES", tmp_path / "reglages.json")
    monkeypatch.setattr(cli, "charger_tous_les_secrets", lambda *a, **k: [])
    return chemin_base


def test_creation_de_campagne(cli_isole, capsys):
    assert cli.principal(["campagne", "Notaires Ouest", "--segment", "notaires",
                          "--proposition", "Alpha anonymise avant l'IA"]) == 0
    assert "campagne 1 creee" in capsys.readouterr().out

    base = Base(cli_isole)
    campagnes = base.campagnes()
    assert [c.nom for c in campagnes] == ["Notaires Ouest"]
    assert campagnes[0].segment == "notaires"
    assert campagnes[0].statut == "brouillon"     # rien ne part sans decision
    base.fermer()


def test_import_depuis_leadgen(cli_isole, capsys):
    cli.principal(["campagne", "Test"])
    capsys.readouterr()

    assert cli.principal(["importer", "1", "--score-min", "55",
                          "--limite", "10"]) == 0
    sortie = capsys.readouterr().out
    assert "ajoutes" in sortie

    base = Base(cli_isole)
    emails = {d.email for d in base.destinataires(1)}
    # une seule adresse par structure : la generique, pas la nominative
    assert "contact@etude-alpha.fr" in emails
    assert "marie.durand@etude-alpha.fr" not in emails
    # liste d'opposition respectee
    assert "contact@cabinet-beta.fr" not in emails
    base.fermer()


def test_import_filtre_par_segment(cli_isole, capsys):
    cli.principal(["campagne", "Notaires"])
    cli.principal(["importer", "1", "--segments", "notaires"])
    capsys.readouterr()

    base = Base(cli_isole)
    assert {d.segment for d in base.destinataires(1)} == {"notaires"}
    base.fermer()


def test_import_sur_campagne_inconnue(cli_isole, capsys):
    assert cli.principal(["importer", "42"]) == 1
    assert "introuvable" in capsys.readouterr().err


def test_second_import_ne_duplique_pas(cli_isole, capsys):
    cli.principal(["campagne", "Test"])
    cli.principal(["importer", "1"])
    capsys.readouterr()

    base = Base(cli_isole)
    avant = len(base.destinataires(1))
    base.fermer()

    cli.principal(["importer", "1"])
    sortie = capsys.readouterr().out
    assert "deja contactes" in sortie

    base = Base(cli_isole)
    assert len(base.destinataires(1)) == avant
    base.fermer()


def test_reprendre_remet_en_file_les_messages_en_erreur(cli_isole, capsys):
    from mailing.models import Message

    cli.principal(["campagne", "Test"])
    cli.principal(["importer", "1"])
    capsys.readouterr()

    base = Base(cli_isole)
    destinataire = base.destinataires(1)[0]
    message_id = base.creer_message(Message(destinataire_id=destinataire.id,
                                            etape=1, objet="Objet", corps="Corps"))
    base.maj_message(message_id, statut="erreur", erreur="SMTPSenderRefused: (221")
    base.fermer()

    assert cli.principal(["reprendre", "1"]) == 0
    assert "'repris': 1" in capsys.readouterr().out

    base = Base(cli_isole)
    assert base.message(message_id)["statut"] == "valide"
    base.fermer()


def test_reprendre_sans_rien_a_reprendre(cli_isole, capsys):
    cli.principal(["campagne", "Test"])
    capsys.readouterr()
    assert cli.principal(["reprendre"]) == 0
    assert "'repris': 0" in capsys.readouterr().out


def test_base_de_leads_absente(cli_isole, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "CHEMIN_LEADS", tmp_path / "nulle-part.db")
    cli.principal(["campagne", "Test"])
    capsys.readouterr()
    assert cli.principal(["importer", "1"]) == 1
    assert "introuvable" in capsys.readouterr().err
