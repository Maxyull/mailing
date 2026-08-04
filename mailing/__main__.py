"""Point d'entree : `python -m mailing` lance l'interface web locale.

Quelques commandes existent aussi en ligne de commande, utiles pour une tache
planifiee (relance quotidienne, releve des reponses).
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

from . import boucle
from . import import_leads
from . import reponses as mod_reponses
from .config import (CHEMIN_BASE, CHEMIN_LEADS, CHEMIN_OPPOSITION,
                     CHEMIN_REGLAGES, DOSSIER_BOITE_TEST, Reglages,
                     charger_tous_les_secrets)
from .conformite import ListeOpposition
from .envoi import fabriquer
from .models import Campagne, analyser_fermetures
from .redaction import client_par_defaut
from .sequence import fermeture_en_cours, maintenant_utc, reouverture
from .storage import Base


def _contexte():
    charger_tous_les_secrets()
    return Base(CHEMIN_BASE), Reglages.charger(CHEMIN_REGLAGES)


def cmd_web(args) -> int:
    import uvicorn
    print(f"Interface : http://{args.hote}:{args.port}")
    uvicorn.run("mailing.web.app:app", host=args.hote, port=args.port,
                reload=False, log_level="warning")
    return 0


def cmd_rediger(args) -> int:
    base, reglages = _contexte()
    campagne = base.campagne(args.campagne)
    if campagne is None:
        print("campagne introuvable", file=sys.stderr)
        return 1
    bilan = boucle.rediger_lot(base, reglages, campagne,
                               ListeOpposition(CHEMIN_OPPOSITION),
                               limite=args.limite,
                               client=client_par_defaut(reglages),
                               alea=random.Random())
    print(bilan)
    return 0


def cmd_envoyer(args) -> int:
    base, reglages = _contexte()
    expediteur = fabriquer(reglages, DOSSIER_BOITE_TEST)
    try:
        bilan = boucle.envoyer_lot(
            base, reglages, expediteur, ListeOpposition(CHEMIN_OPPOSITION),
            campagne_id=args.campagne, limite=args.limite,
            pause=None if args.sans_pause else time.sleep,
            ignorer_fenetre=args.ignorer_fenetre)
    finally:
        expediteur.fermer()
    print(bilan)
    return 0


def cmd_reponses(args) -> int:
    base, reglages = _contexte()
    source = mod_reponses.source_par_defaut(reglages)
    if source is None:
        print("boite IMAP non configuree", file=sys.stderr)
        return 1
    bilan = mod_reponses.relever(base, reglages, ListeOpposition(CHEMIN_OPPOSITION),
                                 source, client=client_par_defaut(reglages),
                                 depuis_jours=args.jours)
    print(bilan)
    return 0


def cmd_campagne(args) -> int:
    """Cree une campagne sans passer par l'interface (tache planifiee, script)."""
    base, _ = _contexte()
    fermetures = args.fermetures.strip()
    erreurs = analyser_fermetures(fermetures)[1]
    if erreurs:
        for erreur in erreurs:
            print(erreur, file=sys.stderr)
        return 1
    campagne = Campagne(nom=args.nom.strip(), segment=args.segment.strip(),
                        proposition=args.proposition.strip(),
                        objectif=args.objectif.strip(),
                        consignes=args.consignes.strip(),
                        relances=args.relances.strip() or "3,7",
                        quota_jour=args.quota_jour,
                        fermetures=fermetures)
    campagne.id = base.creer_campagne(campagne)
    boucle.preparer_variantes(base, campagne)
    print(f"campagne {campagne.id} creee : {campagne.nom}")
    return 0


def cmd_fermetures(args) -> int:
    """Lit ou change les periodes de fermeture d'une campagne.

    Sans `--valeur`, affiche l'etat courant. Ne touche jamais aux echeances deja
    programmees : elles ont ete calculees avec les fermetures du moment, et les
    recalculer en masse deplacerait des relances reglees a la main. La nouvelle
    valeur s'applique aux envois et aux echeances a venir.
    """
    base, _ = _contexte()
    campagne = base.campagne(args.campagne)
    if campagne is None:
        print("campagne introuvable", file=sys.stderr)
        return 1

    if args.valeur is not None:
        valeur = args.valeur.strip()
        erreurs = analyser_fermetures(valeur)[1]
        if erreurs:
            for erreur in erreurs:
                print(erreur, file=sys.stderr)
            return 1
        base.maj_campagne(campagne.id, fermetures=valeur)
        base.journaliser("campagne_fermetures", str(campagne.id),
                         {"avant": campagne.fermetures, "apres": valeur})
        campagne = base.campagne(args.campagne)

    maintenant = maintenant_utc()
    en_cours = fermeture_en_cours(campagne, maintenant)
    print(f"[{campagne.id}] {campagne.nom}")
    print(f"  fermetures : {campagne.fermetures or 'aucune'}")
    if en_cours is None:
        print("  etat       : ouverte, les envois passent")
    else:
        reprise = reouverture(maintenant, *en_cours)
        print(f"  etat       : FERMEE, aucun envoi ni brouillon "
              f"jusqu'au {reprise.date().isoformat()}")
    return 0


def cmd_importer(args) -> int:
    """Tire des destinataires depuis la base de leadgen (lecture seule)."""
    base, _ = _contexte()
    if base.campagne(args.campagne) is None:
        print("campagne introuvable", file=sys.stderr)
        return 1
    segments = tuple(s.strip() for s in (args.segments or "").split(",") if s.strip())
    try:
        motifs = import_leads.importer(
            base, args.campagne, CHEMIN_LEADS, CHEMIN_OPPOSITION,
            segments, args.score_min, args.limite)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{motifs['ajoutes']} ajoutes sur {motifs['lus']} lus "
          f"({motifs['doublon_structure']} doublons de structure, "
          f"{motifs['deja_contacte']} deja contactes, "
          f"{motifs['opposition']} en opposition, "
          f"{motifs['adresse_ecartee']} adresses ecartees)")
    return 0


def cmd_reprendre(args) -> int:
    """Remet en file les messages tombes sur une erreur d'envoi.

    Ne redige rien et n'envoie rien : ces messages ont deja ete valides par une
    relecture humaine, c'est l'expedition qui a echoue. Ils repartiront au
    prochain lot, quota et fenetre d'envoi compris.
    """
    base, _ = _contexte()
    repris = base.reprendre_messages_en_erreur(args.campagne)
    print({"repris": repris})
    return 0


def cmd_etat(args) -> int:
    base, reglages = _contexte()
    print(f"base            : {CHEMIN_BASE}")
    print(f"leads           : {CHEMIN_LEADS} "
          f"({'presente' if Path(CHEMIN_LEADS).exists() else 'absente'})")
    print(f"opposition      : {CHEMIN_OPPOSITION}")
    print(f"fournisseur     : {reglages.fournisseur}")
    manques = reglages.manques()
    print(f"manques         : {', '.join(manques) if manques else 'aucun'}")
    maintenant = maintenant_utc()
    for c in base.campagnes():
        etat = c.statut
        # La fermeture s'affiche a cote du statut : c'est la premiere chose que
        # la routine du matin doit voir, sinon elle conclut a tort que le lot
        # n'est pas parti a cause d'un incident.
        en_cours = fermeture_en_cours(c, maintenant)
        if en_cours is not None:
            etat += (", FERMEE jusqu'au "
                     f"{reouverture(maintenant, *en_cours).date().isoformat()}")
        print(f"  [{c.id}] {c.nom} ({etat}) : {base.stats_campagne(c.id)}")
    return 0


def principal(argv=None) -> int:
    parseur = argparse.ArgumentParser(prog="mailing",
                                      description="Prospection par courriel B2B")
    sous = parseur.add_subparsers(dest="commande")

    p = sous.add_parser("web", help="lance l'interface web locale")
    p.add_argument("--hote", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8770)
    p.set_defaults(fonction=cmd_web)

    p = sous.add_parser("campagne", help="cree une campagne")
    p.add_argument("nom")
    p.add_argument("--segment", default="", help="segment leadgen vise")
    p.add_argument("--proposition", default="")
    p.add_argument("--objectif", default="")
    p.add_argument("--consignes", default="")
    p.add_argument("--relances", default="3,7", help="jours entre relances")
    p.add_argument("--quota-jour", type=int, default=0, help="0 = quota global")
    p.add_argument("--fermetures", default="",
                   help="periodes ou le segment ne lit pas, ex: 08-01:08-24")
    p.set_defaults(fonction=cmd_campagne)

    p = sous.add_parser("fermetures",
                        help="lit ou change les fermetures d'une campagne")
    p.add_argument("campagne", type=int)
    p.add_argument("--valeur", default=None,
                   help="MM-JJ:MM-JJ separes par des virgules, "
                        "\"\" pour retirer toute fermeture")
    p.set_defaults(fonction=cmd_fermetures)

    p = sous.add_parser("importer", help="tire des destinataires depuis leadgen")
    p.add_argument("campagne", type=int)
    p.add_argument("--segments", default="", help="ex: avocats,notaires")
    p.add_argument("--score-min", type=int, default=55)
    p.add_argument("--limite", type=int, default=50)
    p.set_defaults(fonction=cmd_importer)

    p = sous.add_parser("rediger", help="ecrit les brouillons dus")
    p.add_argument("campagne", type=int)
    p.add_argument("--limite", type=int, default=20)
    p.set_defaults(fonction=cmd_rediger)

    p = sous.add_parser("envoyer", help="envoie les messages valides dus")
    p.add_argument("campagne", type=int, nargs="?", default=None)
    p.add_argument("--limite", type=int, default=10)
    p.add_argument("--sans-pause", action="store_true")
    p.add_argument("--ignorer-fenetre", action="store_true")
    p.set_defaults(fonction=cmd_envoyer)

    p = sous.add_parser("reponses", help="releve la boite et classe les reponses")
    p.add_argument("--jours", type=int, default=14)
    p.set_defaults(fonction=cmd_reponses)

    p = sous.add_parser("reprendre",
                        help="remet en file les messages en erreur d'envoi")
    p.add_argument("campagne", type=int, nargs="?", default=None)
    p.set_defaults(fonction=cmd_reprendre)

    p = sous.add_parser("etat", help="ou en est chaque campagne")
    p.set_defaults(fonction=cmd_etat)

    args = parseur.parse_args(argv)
    if not getattr(args, "fonction", None):
        args = parseur.parse_args(["web"])
    return args.fonction(args)


if __name__ == "__main__":
    raise SystemExit(principal())
