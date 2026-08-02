"""Import des destinataires depuis la base de leadgen (ou un CSV).

La base de leadgen est ouverte en lecture seule : cet outil ne modifie jamais
les donnees de collecte.

Deux filtres qui comptent plus que les autres :
  - une seule adresse par structure (SIREN), sinon trois personnes du meme
    cabinet recoivent le meme mail le meme jour ;
  - la liste d'opposition et les adresses deja presentes dans une campagne
    sont ecartees avant meme d'etre proposees.
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path
from typing import Optional

from .conformite import ListeOpposition, adresse_valable, normaliser_email
from .models import Destinataire
from .storage import Base, emails_connus

# Ordre de preference quand une structure a plusieurs adresses.
PRIORITE_TYPE = {"generique": 0, "fonction": 1, "nominatif": 2, "technique": 9}


def _lire_leads(chemin_leads: Path, segments: tuple[str, ...],
                score_min: int, limite: int) -> list[dict]:
    if not Path(chemin_leads).exists():
        raise FileNotFoundError(f"base de leads introuvable : {chemin_leads}")
    # mode=ro : impossible d'ecrire dans la base de leadgen par accident.
    conn = sqlite3.connect(f"file:{Path(chemin_leads).as_posix()}?mode=ro",
                           uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        sql = ("SELECT * FROM leads WHERE score >= ? "
               "AND statut NOT IN ('desinscrit', 'rejete')")
        params: list = [score_min]
        if segments:
            sql += f" AND segment IN ({','.join('?' * len(segments))})"
            params.extend(segments)
        sql += " ORDER BY score DESC, nom"
        if limite:
            # On lit large : le dedoublonnage par structure reduit ensuite.
            sql += " LIMIT ?"
            params.append(limite * 4)
        return [dict(l) for l in conn.execute(sql, params)]
    finally:
        conn.close()


def _meilleure_par_structure(lignes: list[dict]) -> list[dict]:
    """Une seule adresse par SIREN : la plus generique, puis la mieux scoree."""
    par_siren: dict[str, dict] = {}
    for l in lignes:
        cle = l.get("siren") or l.get("email", "")
        candidat = par_siren.get(cle)
        if candidat is None:
            par_siren[cle] = l
            continue
        rang_nouveau = (PRIORITE_TYPE.get(l.get("type_email", ""), 5),
                        -int(l.get("score") or 0))
        rang_actuel = (PRIORITE_TYPE.get(candidat.get("type_email", ""), 5),
                       -int(candidat.get("score") or 0))
        if rang_nouveau < rang_actuel:
            par_siren[cle] = l
    return sorted(par_siren.values(),
                  key=lambda l: (-int(l.get("score") or 0), l.get("nom") or ""))


def preparer(base: Base, campagne_id: int, chemin_leads: Path,
             chemin_opposition: Path, segments: tuple[str, ...] = (),
             score_min: int = 55, limite: int = 50) -> tuple[list[Destinataire], dict]:
    """Selectionne les destinataires sans rien ecrire. Retourne (liste, motifs)."""
    lignes = _lire_leads(Path(chemin_leads), segments, score_min, limite)
    motifs = {"lus": len(lignes), "doublon_structure": 0, "opposition": 0,
              "deja_contacte": 0, "adresse_ecartee": 0, "retenus": 0}

    uniques = _meilleure_par_structure(lignes)
    motifs["doublon_structure"] = len(lignes) - len(uniques)

    opposition = ListeOpposition(chemin_opposition)
    connus = emails_connus(base, [l.get("email", "") for l in uniques])

    retenus: list[Destinataire] = []
    for l in uniques:
        email = normaliser_email(l.get("email", ""))
        if not adresse_valable(email):
            motifs["adresse_ecartee"] += 1
            continue
        if opposition.contient(email):
            motifs["opposition"] += 1
            continue
        if email in connus:
            motifs["deja_contacte"] += 1
            continue
        retenus.append(Destinataire(
            campagne_id=campagne_id,
            email=email,
            nom=l.get("nom") or "",
            segment=l.get("segment") or "",
            ville=l.get("ville") or "",
            site=l.get("site") or "",
            titre=l.get("titre") or "",
            accroche=l.get("accroche") or "",
            signaux=l.get("signaux") or "",
            angle=l.get("angle") or "",
            score=int(l.get("score") or 0),
        ))
        if len(retenus) >= limite:
            break
    motifs["retenus"] = len(retenus)
    return retenus, motifs


def importer(base: Base, campagne_id: int, chemin_leads: Path,
             chemin_opposition: Path, segments: tuple[str, ...] = (),
             score_min: int = 55, limite: int = 50) -> dict:
    """Selectionne puis enregistre. Les doublons en base sont ignores."""
    retenus, motifs = preparer(base, campagne_id, chemin_leads,
                               chemin_opposition, segments, score_min, limite)
    ajoutes = 0
    for d in retenus:
        if base.ajouter_destinataire(d) is not None:
            ajoutes += 1
    motifs["ajoutes"] = ajoutes
    base.journaliser("import_leads", f"campagne {campagne_id}", motifs)
    return motifs


COLONNES_CSV = {"email", "nom", "segment", "ville", "site", "titre",
                "accroche", "signaux", "angle", "score"}


def importer_csv(base: Base, campagne_id: int, chemin_csv: Path,
                 chemin_opposition: Path, limite: Optional[int] = None) -> dict:
    """Import de secours : un CSV avec au minimum une colonne `email`."""
    opposition = ListeOpposition(chemin_opposition)
    motifs = {"lus": 0, "opposition": 0, "adresse_ecartee": 0, "ajoutes": 0}
    with Path(chemin_csv).open(encoding="utf-8-sig", newline="") as f:
        for ligne in csv.DictReader(f):
            motifs["lus"] += 1
            donnees = {k: (v or "") for k, v in ligne.items()
                       if k in COLONNES_CSV}
            email = normaliser_email(donnees.get("email", ""))
            if not adresse_valable(email):
                motifs["adresse_ecartee"] += 1
                continue
            if opposition.contient(email):
                motifs["opposition"] += 1
                continue
            donnees["email"] = email
            donnees["score"] = int(donnees.get("score") or 0)
            if base.ajouter_destinataire(
                    Destinataire(campagne_id=campagne_id, **donnees)) is not None:
                motifs["ajoutes"] += 1
            if limite and motifs["ajoutes"] >= limite:
                break
    base.journaliser("import_csv", f"campagne {campagne_id}", motifs)
    return motifs
