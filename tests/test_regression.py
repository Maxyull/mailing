"""Scenario complet, compare a une reference figee.

Toute modification du gabarit de redaction, du bloc legal, du choix des objets,
des filtres d'import ou du moteur de sequence doit faire echouer ce test. Si
l'echec est voulu, on regenere la reference en conscience :

    MAILING_MAJ_GOLDEN=1 python -m pytest tests/test_regression.py

et on relit la difference avant de la garder.
"""

from __future__ import annotations

import os
import random
from datetime import timedelta
from pathlib import Path

from mailing import boucle
from mailing.envoi import ExpediteurConsole
from mailing.import_leads import importer
from mailing.reponses import relever

from conftest import MAINTENANT

GOLDEN = Path(__file__).resolve().parent / "golden" / "scenario.txt"


def _reponses_factices(destinataires):
    """Une reponse positive, un STOP, une absence du bureau, un rebond."""
    modeles = [
        ("Oui, ca m'interesse, appelez-moi jeudi.", "Re: {objet}"),
        ("Merci de ne plus me contacter.", "Re: {objet}"),
        ("Je suis absent du bureau jusqu'au 20 aout.", "Absence"),
    ]
    messages = []
    for i, (corps, objet) in enumerate(modeles):
        if i >= len(destinataires):
            break
        dest, smtp_id = destinataires[i]
        messages.append({
            "uid": str(i + 1), "expediteur": dest.email,
            "objet": objet.format(objet="Une question"), "corps": corps,
            "recu_le": "2026-08-05T09:00:00+00:00",
            "in_reply_to": smtp_id, "references": "",
        })
    return messages


def _transcription(base, campagne, expediteur) -> str:
    lignes = ["# campagne", f"nom={campagne.nom} statut={campagne.statut} "
                            f"etapes={campagne.nb_etapes}"]

    stats = base.stats_campagne(campagne.id)
    lignes.append("# stats")
    for cle in sorted(stats):
        lignes.append(f"{cle}={stats[cle]}")

    lignes.append("# destinataires")
    for d in sorted(base.destinataires(campagne.id), key=lambda d: d.email):
        lignes.append(f"{d.email} score={d.score} statut={d.statut} "
                      f"etape={d.etape} prochaine={d.prochaine_action_le}")

    lignes.append("# messages")
    for d in sorted(base.destinataires(campagne.id), key=lambda d: d.email):
        for m in base.messages(d.id):
            lignes.append(f"{d.email} etape={m['etape']} statut={m['statut']} "
                          f"origine={m['origine']} objet={m['objet']}")

    lignes.append("# variantes")
    for v in base.stats_variantes(campagne.id):
        lignes.append(f"etape={v['etape']} objet={v['objet']} "
                      f"envois={v['envois']} reponses={v['reponses']}")

    lignes.append("# reponses")
    for r in sorted(base.reponses(campagne.id), key=lambda r: r["expediteur"]):
        lignes.append(f"{r['expediteur']} categorie={r['categorie']} "
                      f"objet={r['objet']}")

    # Le texte integral de ce qui part vraiment : c'est la partie du fichier
    # qu'il faut relire mot a mot avant d'accepter une regeneration.
    for msg in sorted(expediteur.envoyes, key=lambda m: m["To"]):
        lignes.append("# mail envoye")
        for entete in ("From", "To", "Subject", "List-Unsubscribe"):
            lignes.append(f"{entete}: {msg[entete]}")
        lignes.append("---")
        lignes.append(msg.get_content().strip())
    return "\n".join(lignes) + "\n"


def test_scenario_complet(base, reglages, campagne, opposition, base_leads,
                          tmp_path):
    alea = random.Random(20260801)
    expediteur = ExpediteurConsole(tmp_path / "boite")

    # 1. import depuis leadgen
    importer(base, campagne.id, base_leads, opposition.chemin,
             segments=(), score_min=55, limite=10)

    # 2. redaction (gabarit : aucune IA, donc deterministe)
    boucle.rediger_lot(base, reglages, campagne, opposition, limite=10,
                       alea=alea, quand=MAINTENANT)

    # 3. validation humaine, puis envoi
    for d in base.destinataires(campagne.id):
        for m in base.messages(d.id):
            if m["statut"] == "brouillon":
                base.maj_message(m["id"], statut="valide")
    boucle.envoyer_lot(base, reglages, expediteur, opposition, campagne.id,
                       limite=10, quand=MAINTENANT, ignorer_fenetre=True)

    envoyes = []
    for d in sorted(base.destinataires(campagne.id), key=lambda d: d.email):
        for m in base.messages(d.id):
            if m["statut"] == "envoye":
                envoyes.append((d, m["message_id"]))

    # 4. reponses relevees et triees
    relever(base, reglages, opposition, _FausseSource(_reponses_factices(envoyes)),
            quand=MAINTENANT + timedelta(days=1))

    # 5. relance des silencieux, trois jours plus tard
    plus_tard = MAINTENANT + timedelta(days=3, hours=1)
    boucle.rediger_lot(base, reglages, campagne, opposition, limite=10,
                       alea=alea, quand=plus_tard)

    obtenu = _transcription(base, campagne, expediteur)
    if os.environ.get("MAILING_MAJ_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(obtenu, encoding="utf-8")
    attendu = GOLDEN.read_text(encoding="utf-8")
    assert obtenu == attendu, (
        "le comportement a change. Si c'est voulu, relire la difference puis "
        "regenerer avec MAILING_MAJ_GOLDEN=1.")


class _FausseSource:
    def __init__(self, messages):
        self._messages = messages

    def messages(self, depuis_jours: int = 14):
        return list(self._messages)


def test_quota_du_jour_borne_le_scenario(base, reglages, campagne, opposition,
                                         base_leads, tmp_path):
    """Garde-fou separe : le quota prime sur la taille du lot demande."""
    reglages.quota_jour = 1
    importer(base, campagne.id, base_leads, opposition.chemin, score_min=55,
             limite=10)
    boucle.rediger_lot(base, reglages, campagne, opposition, limite=10,
                       alea=random.Random(0), quand=MAINTENANT)
    for d in base.destinataires(campagne.id):
        for m in base.messages(d.id):
            base.maj_message(m["id"], statut="valide")
    bilan = boucle.envoyer_lot(base, reglages, ExpediteurConsole(tmp_path / "b"),
                               opposition, campagne.id, limite=10,
                               quand=MAINTENANT, ignorer_fenetre=True)
    assert bilan["envoyes"] == 1
