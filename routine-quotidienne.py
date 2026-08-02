"""Routine quotidienne : preparer les relances dues, relever les reponses.

Volontairement, elle **n'envoie rien** : l'envoi reste un geste humain, apres
relecture. Elle ecrit les brouillons des etapes arrivees a echeance et classe
ce qui est arrive dans la boite.

Declenchee par la tache planifiee « Mailing - routine ».
Journal : data/routine.log
"""

from __future__ import annotations

import random
import sys
import traceback
from datetime import datetime
from pathlib import Path

RACINE = Path(__file__).resolve().parent
sys.path.insert(0, str(RACINE))

from mailing import boucle                                    # noqa: E402
from mailing import reponses as mod_reponses                  # noqa: E402
from mailing.config import (CHEMIN_BASE, CHEMIN_OPPOSITION,   # noqa: E402
                            CHEMIN_REGLAGES, Reglages,
                            charger_tous_les_secrets)
from mailing.conformite import ListeOpposition                # noqa: E402
from mailing.redaction import client_par_defaut               # noqa: E402
from mailing.storage import Base                              # noqa: E402

JOURNAL = RACINE / "data" / "routine.log"


def noter(message: str) -> None:
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    horodat = datetime.now().isoformat(timespec="seconds")
    ligne = f"{horodat}  {message}"
    print(ligne)
    with JOURNAL.open("a", encoding="utf-8") as f:
        f.write(ligne + "\n")


def principal() -> int:
    charger_tous_les_secrets()
    reglages = Reglages.charger(CHEMIN_REGLAGES)
    base = Base(CHEMIN_BASE)
    opposition = ListeOpposition(CHEMIN_OPPOSITION)
    client = client_par_defaut(reglages)

    try:
        for campagne in base.campagnes():
            if campagne.statut != "active":
                continue
            bilan = boucle.rediger_lot(base, reglages, campagne, opposition,
                                       limite=50, client=client,
                                       alea=random.Random())
            if bilan["rediges"] or bilan["ecartes"]:
                noter(f"campagne {campagne.id} ({campagne.nom}) : {bilan}")

        source = mod_reponses.source_par_defaut(reglages)
        if source is None:
            noter("releve impossible : boite IMAP non configuree")
        else:
            bilan = mod_reponses.relever(base, reglages, opposition, source,
                                         client=client, depuis_jours=14)
            if bilan["nouveaux"] or bilan["lus"]:
                noter(f"releve : {bilan}")
    except Exception:
        noter("ECHEC :\n" + traceback.format_exc())
        return 1
    finally:
        base.fermer()
    return 0


if __name__ == "__main__":
    raise SystemExit(principal())
