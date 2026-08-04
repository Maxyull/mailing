"""Interface web locale (FastAPI + gabarits Jinja).

Elle tourne sur 127.0.0.1 : c'est un poste de pilotage personnel, pas un
service expose. Rien ne part sans un clic sur « valider » (sauf si la
validation automatique a ete activee explicitement dans les reglages).
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import boucle
from .. import import_leads
from .. import reponses as mod_reponses
from .. import variantes as ab
from ..config import (CHEMIN_BASE, CHEMIN_LEADS, CHEMIN_OPPOSITION,
                      CHEMIN_REGLAGES, DOSSIER_BOITE_TEST, Reglages,
                      charger_tous_les_secrets)
from ..conformite import ListeOpposition, fenetre_ouverte, verifier_message
from ..models import Campagne, Variante, analyser_fermetures
from ..redaction import client_par_defaut
from ..sequence import fermeture_en_cours, horodat, maintenant_utc, reouverture
from ..storage import Base

DOSSIER = Path(__file__).resolve().parent
gabarits = Jinja2Templates(directory=str(DOSSIER / "templates"))

app = FastAPI(title="Mailing", docs_url=None, redoc_url=None)
charger_tous_les_secrets()


def _base() -> Base:
    """Une connexion par requete : SQLite n'aime pas le partage entre fils."""
    return Base(CHEMIN_BASE)


def _reglages() -> Reglages:
    return Reglages.charger(CHEMIN_REGLAGES)


def _opposition() -> ListeOpposition:
    return ListeOpposition(CHEMIN_OPPOSITION)


def _etat(base: Base, reglages: Reglages) -> dict:
    """Ce qui doit rester visible en permanence : ou on en est, ce qui manque."""
    quand = maintenant_utc()
    return {
        "fournisseur": reglages.fournisseur,
        "manques": reglages.manques(),
        "essai_a_blanc": reglages.fournisseur == "console" or bool(reglages.manques()),
        "quota_restant": boucle.quota_restant(base, reglages, None, quand),
        "quota_jour": reglages.quota_jour,
        "fenetre_ouverte": fenetre_ouverte(datetime.now(), reglages),
        "moteur_ia": reglages.fournisseur_ia_actif(),
        "ia_disponible": bool(reglages.fournisseur_ia_actif()),
        "imap_configure": mod_reponses.source_par_defaut(reglages) is not None,
        "validation_auto": reglages.validation_auto,
    }


def _rendre(nom: str, requete: Request, contexte: dict) -> HTMLResponse:
    return gabarits.TemplateResponse(requete, nom, contexte)


def _retour(url: str, message: str = "") -> RedirectResponse:
    if message:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}info={message}"
    return RedirectResponse(url, status_code=303)


# --- tableau de bord ----------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def accueil(requete: Request, info: str = ""):
    base, reglages = _base(), _reglages()
    try:
        campagnes = []
        for c in base.campagnes():
            stats = base.stats_campagne(c.id)
            total = stats["destinataires"] or 1
            campagnes.append({
                "c": c, "stats": stats,
                "avancement": round(100 * stats["envoyes"] / total),
            })

        quand = maintenant_utc()
        bord = base.tableau_de_bord(
            horodat(quand)[:10], horodat(quand - timedelta(days=13))[:10])

        # Les 14 jours sont tous representes, y compris ceux a zero : un
        # histogramme qui saute les jours vides cache exactement ce qu'on veut
        # voir, les trous de cadence.
        comptes = {j["jour"]: j["envoyes"] for j in bord["activite"]}
        sommet = max(comptes.values(), default=0)
        bord["activite"] = []
        for recul in range(13, -1, -1):
            jour = horodat(quand - timedelta(days=recul))[:10]
            envoyes = comptes.get(jour, 0)
            bord["activite"].append({
                "jour": jour,
                "envoyes": envoyes,
                "hauteur": round(100 * envoyes / sommet) if sommet else 0,
            })

        dus = base.a_envoyer(None, horodat(quand), limite=200)
        return _rendre("index.html", requete, {
            "campagnes": campagnes,
            "bord": bord,
            "dus": len(dus),
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "info": info,
        })
    finally:
        base.fermer()


@app.get("/campagnes/nouvelle", response_class=HTMLResponse)
def formulaire_campagne(requete: Request, info: str = ""):
    """Le formulaire vit sur sa propre page : le tableau de bord reste des chiffres."""
    base, reglages = _base(), _reglages()
    try:
        # Les consignes de la derniere campagne servent de point de depart : elles
        # portent des arbitrages qu'on ne veut pas retrancher a chaque creation.
        precedentes = [c for c in base.campagnes() if c.consignes]
        return _rendre("nouvelle.html", requete, {
            "consignes_type": precedentes[0].consignes if precedentes else "",
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "info": info,
        })
    finally:
        base.fermer()


@app.post("/campagnes")
def creer_campagne(nom: str = Form(...), segment: str = Form(""),
                   proposition: str = Form(""), objectif: str = Form(""),
                   consignes: str = Form(""), relances: str = Form("3,7"),
                   quota_jour: int = Form(0), fermetures: str = Form("")):
    base = _base()
    try:
        erreurs = analyser_fermetures(fermetures)[1]
        if erreurs:
            return _retour("/campagnes/nouvelle", erreurs[0])
        campagne = Campagne(nom=nom.strip(), segment=segment.strip(),
                            proposition=proposition.strip(),
                            objectif=objectif.strip(), consignes=consignes.strip(),
                            relances=relances.strip(),   # vide = aucune relance
                            quota_jour=int(quota_jour or 0),
                            fermetures=fermetures.strip())
        identifiant = base.creer_campagne(campagne)
        campagne.id = identifiant
        boucle.preparer_variantes(base, campagne)
        return _retour(f"/campagnes/{identifiant}", "campagne creee")
    finally:
        base.fermer()


# --- une campagne -------------------------------------------------------
@app.get("/campagnes/{campagne_id}", response_class=HTMLResponse)
def voir_campagne(requete: Request, campagne_id: int, info: str = "",
                  filtre: str = ""):
    base, reglages = _base(), _reglages()
    try:
        campagne = base.campagne(campagne_id)
        if campagne is None:
            return _retour("/", "campagne introuvable")
        destinataires = base.destinataires(campagne_id,
                                           statut=filtre or None, limite=300)
        messages = {}
        for d in destinataires:
            lignes = base.messages(d.id)
            messages[d.id] = lignes[-1] if lignes else None
        return _rendre("campagne.html", requete, {
            "campagne": campagne,
            "stats": base.stats_campagne(campagne_id),
            "destinataires": destinataires,
            "dernier_message": messages,
            "variantes": ab.resume(base.stats_variantes(campagne_id)),
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "info": info,
            "filtre": filtre,
            "chemin_leads": str(CHEMIN_LEADS),
            "leads_presents": CHEMIN_LEADS.exists(),
            "reprise_fermeture": _reprise_fermeture(campagne),
        })
    finally:
        base.fermer()


def _reprise_fermeture(campagne: Campagne) -> str:
    """Date de reouverture si la campagne est fermee maintenant, sinon ''."""
    quand = maintenant_utc()
    en_cours = fermeture_en_cours(campagne, quand)
    if en_cours is None:
        return ""
    return reouverture(quand, *en_cours).date().isoformat()


@app.post("/campagnes/{campagne_id}/fermetures")
def changer_fermetures(campagne_id: int, fermetures: str = Form("")):
    base = _base()
    try:
        erreurs = analyser_fermetures(fermetures)[1]
        if erreurs:
            return _retour(f"/campagnes/{campagne_id}", erreurs[0])
        ancienne = base.campagne(campagne_id)
        base.maj_campagne(campagne_id, fermetures=fermetures.strip())
        base.journaliser("campagne_fermetures", str(campagne_id),
                         {"avant": ancienne.fermetures if ancienne else "",
                          "apres": fermetures.strip()})
        return _retour(f"/campagnes/{campagne_id}", "fermetures enregistrees")
    finally:
        base.fermer()


@app.post("/campagnes/{campagne_id}/statut")
def changer_statut(campagne_id: int, statut: str = Form(...)):
    base = _base()
    try:
        if statut in ("brouillon", "active", "pausee", "terminee"):
            base.maj_campagne(campagne_id, statut=statut)
            base.journaliser("campagne_statut", str(campagne_id), {"statut": statut})
        return _retour(f"/campagnes/{campagne_id}", f"campagne {statut}")
    finally:
        base.fermer()


@app.post("/campagnes/{campagne_id}/importer")
def importer(campagne_id: int, segments: str = Form(""),
             score_min: int = Form(55), limite: int = Form(50)):
    base = _base()
    try:
        listes = tuple(s.strip() for s in segments.split(",") if s.strip())
        try:
            motifs = import_leads.importer(
                base, campagne_id, CHEMIN_LEADS, CHEMIN_OPPOSITION,
                listes, int(score_min), int(limite))
        except FileNotFoundError as exc:
            return _retour(f"/campagnes/{campagne_id}", str(exc))
        resume = (f"{motifs['ajoutes']} ajoutes sur {motifs['lus']} lus "
                  f"({motifs['doublon_structure']} doublons de structure, "
                  f"{motifs['deja_contacte']} deja contactes, "
                  f"{motifs['opposition']} en opposition)")
        return _retour(f"/campagnes/{campagne_id}", resume)
    finally:
        base.fermer()


@app.post("/campagnes/{campagne_id}/rediger")
def rediger(campagne_id: int, limite: int = Form(20)):
    base, reglages = _base(), _reglages()
    try:
        campagne = base.campagne(campagne_id)
        if campagne is None:
            return _retour("/", "campagne introuvable")
        bilan = boucle.rediger_lot(
            base, reglages, campagne, _opposition(), limite=int(limite),
            client=client_par_defaut(reglages), alea=random.Random())
        resume = (f"{bilan['rediges']} brouillons ecrits "
                  f"({bilan.get('ia', 0)} par l'IA, {bilan.get('gabarit', 0)} par gabarit)")
        return _retour(f"/campagnes/{campagne_id}", resume)
    finally:
        base.fermer()


@app.post("/campagnes/{campagne_id}/valider-tout")
def valider_tout(campagne_id: int):
    base, reglages = _base(), _reglages()
    try:
        valides = 0
        for dest in base.destinataires(campagne_id, statut="actif"):
            for ligne in base.messages(dest.id):
                if ligne["statut"] != "brouillon":
                    continue
                bloquants, _ = verifier_message(ligne["objet"], ligne["corps"],
                                                dest.email, reglages,
                                                dest.texte_fiche())
                if bloquants:
                    base.maj_message(ligne["id"], statut="erreur",
                                     erreur=" ; ".join(bloquants))
                    continue
                base.maj_message(ligne["id"], statut="valide")
                valides += 1
        base.journaliser("validation_en_masse", str(campagne_id), {"valides": valides})
        return _retour(f"/campagnes/{campagne_id}", f"{valides} messages valides")
    finally:
        base.fermer()


@app.post("/campagnes/{campagne_id}/envoyer")
def envoyer(campagne_id: int, limite: int = Form(10),
            ignorer_fenetre: str = Form("")):
    base, reglages = _base(), _reglages()
    try:
        campagne = base.campagne(campagne_id)
        if campagne is None:
            return _retour("/", "campagne introuvable")
        if campagne.statut != "active":
            return _retour(f"/campagnes/{campagne_id}",
                           "campagne non active : passez-la en active d'abord")
        restant = boucle.quota_restant(base, reglages, campagne, maintenant_utc())
        if restant <= 0:
            return _retour(f"/campagnes/{campagne_id}", "quota du jour atteint")
        boucle.envoyer_en_fond(CHEMIN_BASE, reglages, CHEMIN_OPPOSITION,
                               campagne_id, min(int(limite), restant),
                               ignorer_fenetre=bool(ignorer_fenetre))
        mode = "essai a blanc" if _etat(base, reglages)["essai_a_blanc"] else "envoi reel"
        return _retour(f"/campagnes/{campagne_id}",
                       f"lot lance en fond ({mode}), les envois s'espacent "
                       f"de {reglages.delai_min_s} a {reglages.delai_max_s} s")
    finally:
        base.fermer()


# --- variantes d'objet --------------------------------------------------
@app.post("/campagnes/{campagne_id}/variantes")
def ajouter_variante(campagne_id: int, etape: int = Form(1), objet: str = Form(...)):
    base = _base()
    try:
        if objet.strip():
            base.ajouter_variante(Variante(campagne_id=campagne_id,
                                           etape=int(etape), objet=objet.strip()))
        return _retour(f"/campagnes/{campagne_id}", "variante ajoutee")
    finally:
        base.fermer()


@app.post("/variantes/{variante_id}/basculer")
def basculer_variante(variante_id: int, campagne_id: int = Form(...),
                      actif: str = Form("")):
    base = _base()
    try:
        base.basculer_variante(variante_id, bool(actif))
        return _retour(f"/campagnes/{campagne_id}", "variante mise a jour")
    finally:
        base.fermer()


# --- un message ---------------------------------------------------------
@app.get("/messages/{message_id}", response_class=HTMLResponse)
def voir_message(requete: Request, message_id: int, info: str = ""):
    base, reglages = _base(), _reglages()
    try:
        ligne = base.message(message_id)
        if ligne is None:
            return _retour("/", "message introuvable")
        dest = base.destinataire(ligne["destinataire_id"])
        bloquants, avertissements = verifier_message(
            ligne["objet"], ligne["corps"], dest.email, reglages,
            dest.texte_fiche())
        return _rendre("message.html", requete, {
            "message": ligne,
            "destinataire": dest,
            "campagne": base.campagne(dest.campagne_id),
            "bloquants": bloquants,
            "avertissements": avertissements,
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "info": info,
        })
    finally:
        base.fermer()


@app.post("/messages/{message_id}")
def agir_message(message_id: int, action: str = Form(...),
                 objet: str = Form(""), corps: str = Form("")):
    base, reglages = _base(), _reglages()
    try:
        ligne = base.message(message_id)
        if ligne is None:
            return _retour("/", "message introuvable")
        dest = base.destinataire(ligne["destinataire_id"])
        retour = f"/campagnes/{dest.campagne_id}"

        if action in ("enregistrer", "valider") and (objet or corps):
            base.maj_message(message_id, objet=objet.strip(), corps=corps.strip(),
                             origine="humain" if corps.strip() != ligne["corps"]
                             else ligne["origine"])
            ligne = base.message(message_id)

        if action == "valider":
            bloquants, _ = verifier_message(ligne["objet"], ligne["corps"],
                                            dest.email, reglages,
                                            dest.texte_fiche())
            if bloquants:
                return _retour(f"/messages/{message_id}",
                               "envoi impossible : " + " ; ".join(bloquants))
            base.maj_message(message_id, statut="valide", erreur="")
            return _retour(retour, f"message valide pour {dest.email}")
        if action == "rejeter":
            base.maj_message(message_id, statut="rejete")
            return _retour(retour, "message rejete")
        if action == "desinscrire":
            exclus = _opposition().ajouter_structure(dest.email, "retrait manuel")
            base.arreter_sequence(dest.id, "desinscrit", "retrait manuel")
            base.journaliser("opposition", dest.email, {"exclus": exclus})
            return _retour(retour, "place en liste d'opposition : " + ", ".join(exclus))
        return _retour(f"/messages/{message_id}", "brouillon enregistre")
    finally:
        base.fermer()


# --- reponses -----------------------------------------------------------
@app.get("/reponses", response_class=HTMLResponse)
def voir_reponses(requete: Request, info: str = "", campagne_id: Optional[int] = None):
    base, reglages = _base(), _reglages()
    try:
        return _rendre("reponses.html", requete, {
            "reponses": base.reponses(campagne_id),
            "campagnes": base.campagnes(),
            "campagne_id": campagne_id,
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "info": info,
        })
    finally:
        base.fermer()


@app.post("/reponses/relever")
def relever(depuis_jours: int = Form(14)):
    base, reglages = _base(), _reglages()
    try:
        source = mod_reponses.source_par_defaut(reglages)
        if source is None:
            return _retour("/reponses",
                           "boite IMAP non configuree (voir les reglages)")
        try:
            bilan = mod_reponses.relever(
                base, reglages, _opposition(), source,
                client=client_par_defaut(reglages), depuis_jours=int(depuis_jours))
        except Exception as exc:
            return _retour("/reponses", f"releve impossible : {type(exc).__name__}")
        return _retour("/reponses",
                       f"{bilan['nouveaux']} nouvelles reponses sur {bilan['lus']} messages lus")
    finally:
        base.fermer()


@app.post("/reponses/{reponse_id}/categorie")
def corriger_categorie(reponse_id: int, categorie: str = Form(...)):
    """Correction manuelle : l'humain a toujours le dernier mot sur le tri."""
    base = _base()
    try:
        ligne = base.conn.execute("SELECT * FROM reponses WHERE id = ?",
                                  (reponse_id,)).fetchone()
        if ligne is None:
            return _retour("/reponses", "reponse introuvable")
        base.conn.execute("UPDATE reponses SET categorie = ?, traitee = 1 WHERE id = ?",
                          (categorie, reponse_id))
        base.conn.commit()
        dest = base.destinataire(ligne["destinataire_id"])
        if dest is not None:
            from ..sequence import appliquer_reponse
            effet = appliquer_reponse(base, _opposition(), dest, categorie)
            base.journaliser("reponse_corrigee", dest.email,
                             {"categorie": categorie, "effet": effet})
        return _retour("/reponses", "categorie corrigee")
    finally:
        base.fermer()


# --- journal et reglages ------------------------------------------------
@app.get("/journal", response_class=HTMLResponse)
def voir_journal(requete: Request, info: str = ""):
    base, reglages = _base(), _reglages()
    try:
        return _rendre("journal.html", requete, {
            "lignes": base.journal(300),
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "info": info,
        })
    finally:
        base.fermer()


@app.get("/reglages", response_class=HTMLResponse)
def voir_reglages(requete: Request, info: str = ""):
    base, reglages = _base(), _reglages()
    try:
        return _rendre("reglages.html", requete, {
            "etat": _etat(base, reglages),
            "reglages": reglages,
            "chemin_reglages": str(CHEMIN_REGLAGES),
            "chemin_opposition": str(CHEMIN_OPPOSITION),
            "chemin_boite_test": str(DOSSIER_BOITE_TEST),
            "info": info,
        })
    finally:
        base.fermer()


@app.post("/reglages")
async def enregistrer_reglages(requete: Request):
    """Enregistre les champs simples. Les secrets ne passent jamais par ici."""
    formulaire = await requete.form()
    reglages = _reglages()
    entiers = {"smtp_port", "imap_port", "quota_jour", "delai_min_s",
               "delai_max_s", "heure_debut", "heure_fin", "max_mots"}
    booleens = {"ia_active", "validation_auto"}
    for cle, valeur in formulaire.items():
        if not hasattr(reglages, cle) or cle in ("jours_ouvres",):
            continue
        if cle in entiers:
            try:
                setattr(reglages, cle, int(valeur))
            except (TypeError, ValueError):
                continue
        elif cle in booleens:
            setattr(reglages, cle, valeur in ("1", "on", "true", "oui"))
        else:
            setattr(reglages, cle, str(valeur))
    for cle in booleens:                 # une case decochee n'est pas postee
        if cle not in formulaire:
            setattr(reglages, cle, False)
    reglages.enregistrer(CHEMIN_REGLAGES)
    return _retour("/reglages", "reglages enregistres")


# --- desinscription (page publique si un jour l'outil est expose) -------
@app.get("/desinscription", response_class=HTMLResponse)
def page_desinscription(requete: Request, email: str = "", info: str = ""):
    base, reglages = _base(), _reglages()
    try:
        return _rendre("desinscription.html", requete, {
            "email": email, "info": info, "reglages": reglages,
            "etat": _etat(base, reglages),
        })
    finally:
        base.fermer()


@app.post("/desinscription")
def desinscrire(email: str = Form(...)):
    base = _base()
    try:
        adresse = email.strip().lower()
        exclus = _opposition().ajouter_structure(adresse, "desinscription web")
        dest = base.destinataire_par_email(adresse)
        if dest is not None:
            base.arreter_sequence(dest.id, "desinscrit", "desinscription web")
        base.journaliser("desinscription", adresse,
                         {"source": "web", "exclus": exclus})
        return _retour("/desinscription",
                       "c'est fait, vous ne recevrez plus rien de ma part")
    finally:
        base.fermer()
