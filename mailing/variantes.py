"""Test A/B des objets, arbitre par le taux de reponse.

Pourquoi le taux de REPONSE et pas le taux d'ouverture : suivre les ouvertures
demande un pixel de tracage, qui degrade la delivrabilite et n'a aucune valeur
juridique en prospection froide. Une reponse, elle, est un signal net.

Strategie : chaque objet recoit d'abord un nombre minimum d'essais, ensuite on
exploite le meilleur en gardant une part d'exploration. Sans le palier
d'essais, un objet qui recolte une reponse sur ses deux premiers envois ecrase
definitivement les autres.
"""

from __future__ import annotations

import random
from typing import Iterable, Optional

from .models import Variante

MIN_ESSAIS = 10        # avant de comparer quoi que ce soit
PART_EXPLORATION = 0.15


def taux_lisse(envois: int, reponses: int) -> float:
    """Regle de succession de Laplace : evite le 100 % sur un seul envoi."""
    return (reponses + 1) / (envois + 2)


def choisir(variantes: list[Variante], stats: dict[int, dict],
            alea: Optional[random.Random] = None,
            min_essais: int = MIN_ESSAIS) -> Optional[Variante]:
    """Retourne la variante a utiliser pour le prochain envoi."""
    actives = [v for v in variantes if v.actif]
    if not actives:
        return None
    if len(actives) == 1:
        return actives[0]

    alea = alea or random.Random()

    def stat(v: Variante) -> dict:
        return stats.get(v.id, {}) if v.id is not None else {}

    def assignes(v: Variante) -> int:
        """Messages deja attribues a cette variante, brouillons compris.

        C'est ce compteur qui repartit, pas celui des envois : un lot de
        brouillons ecrits d'un coup n'a encore rien envoye.
        """
        s = stat(v)
        return int(s.get("assignes", s.get("envois", 0)))

    # 1. Palier d'essais : on remplit d'abord la variante la moins servie.
    sous_essayees = [v for v in actives if assignes(v) < min_essais]
    if sous_essayees:
        return min(sous_essayees, key=lambda v: (assignes(v), v.id or 0))

    # 2. Exploration : sans elle, une variante malchanceuse au depart ne
    #    remonte jamais.
    if alea.random() < PART_EXPLORATION:
        return alea.choice(actives)

    # 3. Exploitation.
    return max(actives, key=lambda v: (
        taux_lisse(int(stat(v).get("envois", 0)),
                   int(stat(v).get("reponses", 0))),
        -(v.id or 0),
    ))


def resume(lignes_stats: Iterable[dict]) -> list[dict]:
    """Prepare l'affichage : taux observe, taux lisse, meneur par etape."""
    lignes = [dict(l) for l in lignes_stats]
    for l in lignes:
        envois = int(l.get("envois") or 0)
        reponses = int(l.get("reponses") or 0)
        l["taux"] = round(100 * reponses / envois, 1) if envois else 0.0
        l["taux_lisse"] = round(100 * taux_lisse(envois, reponses), 1)
        l["fiable"] = envois >= MIN_ESSAIS
        l["meneur"] = False
    for etape in {l.get("etape") for l in lignes}:
        du_lot = [l for l in lignes if l.get("etape") == etape
                  and int(l.get("envois") or 0) >= MIN_ESSAIS]
        if len(du_lot) > 1:
            max(du_lot, key=lambda l: l["taux_lisse"])["meneur"] = True
    return lignes


def objets_par_defaut(nom_campagne: str, proposition: str, etape: int) -> list[str]:
    """Objets de depart quand la campagne n'en definit aucun.

    Volontairement plats et courts : en prospection froide, un objet qui
    ressemble a une campagne marketing est filtre avant d'etre lu. Ce ne sont
    que des amorces, l'interface invite a en ajouter des vrais, ecrits pour le
    segment vise. On ne fabrique jamais un objet en tronquant la proposition :
    ca produit des phrases coupees au milieu.

    Pourquoi huit et pas trois : les filtres anti-pourriel regardent l'objet
    avant le corps. Avec trois amorces, un lot de 55 messages partait avec 31
    fois « Une question » depuis une boite neuve, ce qui est le motif le plus
    reperable du lot alors meme que les 55 corps etaient tous differents.
    `choisir` remplit d'abord chaque variante jusqu'a MIN_ESSAIS, donc allonger
    la liste repartit le lot au lieu de le concentrer.
    """
    if etape <= 1:
        return [
            "Une question",
            "Question rapide",
            "Un mot au sujet de vos dossiers",
            "Une question sur vos documents",
            "Un point à vous soumettre",
            "À propos de vos dossiers",
            "Une question de méthode",
            "Un mot, sans urgence",
        ]
    if etape == 2:
        return [
            "Je remonte mon message",
            "Une relance rapide",
            "Suite à mon message",
            "Un mot de rappel",
        ]
    return ["Dernier message", "Je clos de mon côté"]
