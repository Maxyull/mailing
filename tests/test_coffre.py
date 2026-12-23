"""Le coffre `secrets/` se trouve en remontant depuis le projet."""

from mailing import config


def test_coffre_trouve_quelle_que_soit_la_profondeur(tmp_path):
    """Regression : ranger le projet plus profond ne doit pas perdre les secrets."""
    projet = tmp_path / "web" / "outils" / "projet"
    projet.mkdir(parents=True)
    assert config.trouver_coffre(projet) == projet.parent / "secrets"
    (tmp_path / "secrets").mkdir()
    assert config.trouver_coffre(projet) == tmp_path / "secrets"
