"""Orchestration : rediger, envoyer, relever. Utilise par l'interface web.

Toutes les fonctions prennent l'heure en parametre : c'est ce qui rend les
tests deterministes et les fenetres d'envoi verifiables.
"""

from __future__ import annotations

import random
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import envoi as transport
from . import variantes as ab
from .conformite import ListeOpposition, fenetre_ouverte, verifier_message
from .models import Campagne, Message, Variante
from .redaction import rediger
from .sequence import (apres_envoi, fermeture_en_cours, horodat, maintenant_utc,
                       reouverture)
from .storage import Base

# Un seul envoi a la fois : deux lots simultanes doubleraient le quota du jour
# sans que rien ne le rattrape.
VERROU_ENVOI = threading.Lock()


def preparer_variantes(base: Base, campagne: Campagne) -> int:
    """Cree les objets par defaut pour les etapes qui n'en ont aucun."""
    crees = 0
    for etape in range(1, campagne.nb_etapes + 1):
        if base.variantes(campagne.id, etape, actives_seulement=False):
            continue
        for objet in ab.objets_par_defaut(campagne.nom, campagne.proposition, etape):
            base.ajouter_variante(Variante(campagne_id=campagne.id,
                                           etape=etape, objet=objet))
            crees += 1
    return crees


def rediger_lot(base: Base, reglages, campagne: Campagne, opposition: ListeOpposition,
                limite: int = 20, client=None, alea: Optional[random.Random] = None,
                quand: Optional[datetime] = None) -> dict:
    """Ecrit les brouillons dus. Ne touche a rien d'autre."""
    quand = quand or maintenant_utc()
    alea = alea or random.Random()

    # Rien a ecrire pendant une fermeture : un brouillon redige maintenant
    # passerait la relecture humaine, puis serait retenu des semaines par la
    # garde d'envoi. Autant ne pas produire du travail qui dort.
    fermeture = fermeture_en_cours(campagne, quand)
    if fermeture is not None:
        bilan = {"rediges": 0, "ia": 0, "gabarit": 0, "ecartes": 0,
                 "fermeture": True,
                 "reprise_le": horodat(reouverture(quand, *fermeture))[:10]}
        base.journaliser("redaction_lot", f"campagne {campagne.id}", bilan)
        return bilan

    preparer_variantes(base, campagne)
    assignations = base.assignations_variantes(campagne.id)
    stats = {}
    for ligne in base.stats_variantes(campagne.id):
        stats[ligne["id"]] = dict(ligne,
                                  assignes=assignations.get(ligne["id"], 0))
    bilan = {"rediges": 0, "ia": 0, "gabarit": 0, "ecartes": 0,
             "fermeture": False}

    for dest in base.a_rediger(campagne.id, campagne.nb_etapes,
                               horodat(quand), limite):
        # L'opposition peut avoir bouge depuis l'import : on reverifie ici,
        # c'est le dernier moment avant qu'un texte soit ecrit pour cette
        # personne.
        if opposition.contient(dest.email):
            base.arreter_sequence(dest.id, "desinscrit", "liste d'opposition")
            bilan["ecartes"] += 1
            continue
        etape = dest.etape + 1
        variante = ab.choisir(base.variantes(campagne.id, etape), stats, alea)
        if variante is not None and variante.id is not None:
            # Compte tenu tout de suite : les brouillons suivants du meme lot
            # doivent voir cette attribution, sinon ils recoivent tous le
            # meme objet.
            courant = stats.setdefault(variante.id, {"envois": 0, "reponses": 0})
            courant["assignes"] = int(courant.get("assignes", 0)) + 1
        corps, origine = rediger(dest, campagne, etape, reglages, client)
        base.creer_message(Message(
            destinataire_id=dest.id,
            etape=etape,
            variante_id=variante.id if variante else None,
            objet=variante.objet if variante else campagne.nom,
            corps=corps,
            statut="valide" if reglages.validation_auto else "brouillon",
            origine=origine,
        ))
        bilan["rediges"] += 1
        bilan[origine] = bilan.get(origine, 0) + 1
    base.journaliser("redaction_lot", f"campagne {campagne.id}", bilan)
    return bilan


def _identifiant_precedent(base: Base, destinataire_id: int) -> str:
    """Message-ID du dernier envoi, pour rattacher la relance a la conversation."""
    envoyes = [m for m in base.messages(destinataire_id)
               if m["statut"] == "envoye" and m["message_id"]]
    return envoyes[-1]["message_id"] if envoyes else ""


def quota_restant(base: Base, reglages, campagne: Optional[Campagne],
                  quand: datetime) -> int:
    jour = horodat(quand)[:10]
    restant = max(0, int(reglages.quota_jour) - base.envois_du_jour(jour))
    if campagne is not None and campagne.quota_jour:
        restant = min(restant, max(
            0, int(campagne.quota_jour) - base.envois_du_jour_campagne(jour, campagne.id)))
    return restant


def envoyer_lot(base: Base, reglages, expediteur: transport.Expediteur,
                opposition: ListeOpposition, campagne_id: Optional[int] = None,
                limite: int = 10, quand: Optional[datetime] = None,
                pause: Optional[Callable[[float], None]] = None,
                alea: Optional[random.Random] = None,
                ignorer_fenetre: bool = False) -> dict:
    """Envoie les messages valides dus, dans la limite du quota du jour."""
    quand = quand or maintenant_utc()
    alea = alea or random.Random()
    bilan = {"envoyes": 0, "bloques": 0, "erreurs": 0, "ecartes": 0,
             "quota_atteint": False, "hors_fenetre": False, "fermeture": False,
             "ignores_fermeture": 0, "details": []}

    if not ignorer_fenetre and not fenetre_ouverte(quand.astimezone(), reglages):
        bilan["hors_fenetre"] = True
        return bilan

    if not VERROU_ENVOI.acquire(blocking=False):
        bilan["details"].append("un envoi est deja en cours")
        return bilan
    try:
        campagne = base.campagne(campagne_id) if campagne_id else None

        # Campagne visee nommement et fermee : on le dit clairement plutot que
        # de consommer un lot pour rien.
        if campagne is not None:
            fermeture = fermeture_en_cours(campagne, quand)
            if fermeture is not None:
                reprise = horodat(reouverture(quand, *fermeture))[:10]
                bilan["fermeture"] = True
                bilan["details"].append(
                    f"campagne fermee, reprise le {reprise}")
                return bilan

        restant = quota_restant(base, reglages, campagne, quand)
        if restant <= 0:
            bilan["quota_atteint"] = True
            return bilan

        lignes = base.a_envoyer(campagne_id, horodat(quand),
                                min(limite, restant))
        for i, ligne in enumerate(lignes):
            dest = base.destinataire(ligne["destinataire_id"])
            campagne_ligne = campagne or base.campagne(dest.campagne_id)

            # Sans campagne visee, le lot melange les campagnes : la fermeture
            # se verifie alors message par message. Sans ca, un envoi global
            # traverserait la fermeture que l'envoi cible respecte.
            if (campagne_ligne is not None
                    and fermeture_en_cours(campagne_ligne, quand) is not None):
                bilan["fermeture"] = True
                bilan["ignores_fermeture"] += 1
                continue

            if opposition.contient(dest.email):
                base.arreter_sequence(dest.id, "desinscrit", "liste d'opposition")
                bilan["ecartes"] += 1
                continue

            bloquants, _ = verifier_message(ligne["objet"], ligne["corps"],
                                            dest.email, reglages,
                                            dest.texte_fiche())
            if bloquants:
                base.maj_message(ligne["id"], statut="erreur",
                                 erreur=" ; ".join(bloquants))
                bilan["bloques"] += 1
                bilan["details"].append(f"{dest.email} : {bloquants[0]}")
                continue

            smtp_id = transport.nouvel_identifiant(reglages.expediteur_email)
            msg = transport.construire(
                dest.email, ligne["objet"], ligne["corps"], reglages, smtp_id,
                repondre_a_id=_identifiant_precedent(base, dest.id), quand=quand)
            resultat = expediteur.envoyer(msg)

            if not resultat.ok:
                base.maj_message(ligne["id"], statut="erreur",
                                 erreur=resultat.erreur[:300])
                bilan["erreurs"] += 1
                bilan["details"].append(f"{dest.email} : {resultat.erreur[:120]}")
                continue

            base.marquer_envoye(ligne["id"], resultat.message_id or smtp_id,
                                horodat(quand))
            suite = apres_envoi(base, campagne_ligne, dest, quand)
            base.journaliser("envoi", dest.email,
                             {"etape": ligne["etape"], "objet": ligne["objet"],
                              "suite": suite, "transport": expediteur.nom})
            bilan["envoyes"] += 1

            # Cadence : deux mails a la seconde depuis la meme boite, c'est le
            # signal le plus simple a reperer pour un filtre.
            if pause is not None and i < len(lignes) - 1:
                pause(alea.uniform(reglages.delai_min_s, reglages.delai_max_s))

        if bilan["envoyes"] >= restant:
            bilan["quota_atteint"] = True
    finally:
        VERROU_ENVOI.release()
    return bilan


def envoyer_en_fond(chemin_base: Path | str, reglages, chemin_opposition: Path,
                    campagne_id: Optional[int], limite: int,
                    ignorer_fenetre: bool = False) -> None:
    """Lance un lot dans un fil separe, avec les pauses reelles entre envois.

    Une connexion SQLite n'est pas partageable entre fils : on en ouvre une
    ici, qui vit le temps du lot.
    """
    import time

    def travail() -> None:
        base = Base(chemin_base)
        opposition = ListeOpposition(chemin_opposition)
        expediteur = transport.fabriquer(reglages, Path(chemin_base).parent / "boite-test")
        try:
            bilan = envoyer_lot(base, reglages, expediteur, opposition,
                                campagne_id, limite, pause=time.sleep,
                                ignorer_fenetre=ignorer_fenetre)
            base.journaliser("envoi_lot", f"campagne {campagne_id}", bilan)
        finally:
            expediteur.fermer()
            base.fermer()

    threading.Thread(target=travail, daemon=True, name="envoi-lot").start()
