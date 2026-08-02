from mailing.import_leads import importer, preparer


def test_une_seule_adresse_par_structure(base, campagne, base_leads, opposition):
    retenus, motifs = preparer(base, campagne.id, base_leads, opposition.chemin,
                               segments=(), score_min=55, limite=50)
    emails = [d.email for d in retenus]
    assert "contact@etude-alpha.fr" in emails
    assert "marie.durand@etude-alpha.fr" not in emails   # meme SIREN
    assert motifs["doublon_structure"] == 1


def test_score_minimum_et_adresses_techniques(base, campagne, base_leads, opposition):
    retenus, _ = preparer(base, campagne.id, base_leads, opposition.chemin,
                          score_min=55, limite=50)
    emails = [d.email for d in retenus]
    assert "contact@petit-delta.fr" not in emails        # score 20
    assert "postmaster@epsilon.fr" not in emails         # boite technique


def test_filtre_par_segment(base, campagne, base_leads, opposition):
    retenus, _ = preparer(base, campagne.id, base_leads, opposition.chemin,
                          segments=("notaires",), score_min=55, limite=50)
    assert all(d.segment == "notaires" for d in retenus)
    assert "contact@cabinet-beta.fr" not in [d.email for d in retenus]


def test_liste_opposition_respectee(base, campagne, base_leads, opposition):
    opposition.ajouter("contact@etude-alpha.fr", "test")
    retenus, motifs = preparer(base, campagne.id, base_leads, opposition.chemin,
                               score_min=55, limite=50)
    assert "contact@etude-alpha.fr" not in [d.email for d in retenus]
    assert motifs["opposition"] == 1


def test_import_ne_recontacte_pas_une_adresse_deja_prise(base, campagne,
                                                         base_leads, opposition):
    premier = importer(base, campagne.id, base_leads, opposition.chemin,
                       score_min=55, limite=50)
    assert premier["ajoutes"] >= 2
    second = importer(base, campagne.id, base_leads, opposition.chemin,
                      score_min=55, limite=50)
    assert second["ajoutes"] == 0
    assert second["deja_contacte"] >= 2


def test_limite_respectee(base, campagne, base_leads, opposition):
    retenus, _ = preparer(base, campagne.id, base_leads, opposition.chemin,
                          score_min=55, limite=1)
    assert len(retenus) == 1
    # le mieux score passe en premier
    assert retenus[0].email == "contact@etude-alpha.fr"
