import random

from mailing.models import Variante
from mailing.variantes import MIN_ESSAIS, choisir, objets_par_defaut, resume


def _variantes(n=3):
    lot = []
    for i in range(n):
        v = Variante(campagne_id=1, etape=1, objet=f"Objet {i}")
        v.id = i + 1
        lot.append(v)
    return lot


def test_palier_d_essais_avant_toute_comparaison():
    lot = _variantes()
    stats = {1: {"envois": 30, "reponses": 15}, 2: {"envois": 2, "reponses": 0},
             3: {"envois": 0, "reponses": 0}}
    # la moins servie passe devant, meme face a une variante tres performante
    assert choisir(lot, stats, random.Random(0)).id == 3


def test_exploitation_apres_le_palier():
    lot = _variantes()
    stats = {1: {"envois": 50, "reponses": 1}, 2: {"envois": 50, "reponses": 12},
             3: {"envois": 50, "reponses": 3}}
    tirages = [choisir(lot, stats, random.Random(graine)).id for graine in range(40)]
    assert tirages.count(2) > 25          # la meilleure domine
    assert len(set(tirages)) > 1          # sans jamais fermer la porte aux autres


def test_variante_desactivee_jamais_choisie():
    lot = _variantes()
    lot[0].actif = 0
    lot[1].actif = 0
    stats = {}
    assert choisir(lot, stats, random.Random(1)).id == 3


def test_aucune_variante():
    assert choisir([], {}, random.Random(1)) is None


def test_taux_lisse_evite_le_cent_pour_cent_sur_un_envoi():
    lignes = resume([{"id": 1, "etape": 1, "objet": "A", "envois": 1,
                      "reponses": 1, "interesses": 1, "actif": 1}])
    assert lignes[0]["taux"] == 100.0
    assert lignes[0]["taux_lisse"] < 100.0
    assert lignes[0]["fiable"] is False


def test_meneur_designe_seulement_sur_des_donnees_suffisantes():
    lignes = resume([
        {"id": 1, "etape": 1, "objet": "A", "envois": MIN_ESSAIS, "reponses": 5,
         "interesses": 5, "actif": 1},
        {"id": 2, "etape": 1, "objet": "B", "envois": MIN_ESSAIS, "reponses": 1,
         "interesses": 1, "actif": 1},
        {"id": 3, "etape": 1, "objet": "C", "envois": 1, "reponses": 1,
         "interesses": 1, "actif": 1},
    ])
    meneurs = [l["id"] for l in lignes if l["meneur"]]
    assert meneurs == [1]


def test_objets_par_defaut_par_etape():
    assert len(objets_par_defaut("Notaires", "un outil", 1)) == 3
    assert len(objets_par_defaut("Notaires", "un outil", 3)) == 1
