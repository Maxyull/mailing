"""Redaction du corps utile d'un message, personnalisee par destinataire.

Deux moteurs :
  - `ia` : Claude ecrit a partir des seules donnees reellement collectees ;
  - `gabarit` : repli deterministe, utilise sans cle API et dans les tests.

Le modele n'ecrit QUE le corps utile. La signature, l'identite et le moyen de
desinscription sont ajoutes par `conformite.assembler`, donc un mail reste
conforme quoi qu'il arrive en sortie du modele.
"""

from __future__ import annotations

import os
import re
from typing import Optional, Protocol

from .conformite import MARQUEUR_DESINSCRIPTION, assembler
from .models import Campagne, Destinataire

PROMPT_SYSTEME = """Tu rédiges un courriel de prospection B2B en français, de \
personne à personne, pour une entreprise française.

Règles absolues :
- N'invente aucun fait. Tu n'utilises que les informations de la fiche fournie.
  Si une information manque, tu n'en parles pas.
- INTERDIT en particulier : nommer un domaine d'activité (droit immobilier, \
droit de la famille, successions, paie, fiscalité...) qui ne figure pas \
explicitement dans la fiche. Tu ne le devines ni du métier ni de la ville.
- Tu écris à la première personne du SINGULIER (je), jamais « nous » : le \
message est signé par une seule personne.
- Le message commence par « Bonjour, » seul sur sa première ligne. Tu ne connais \
pas le nom de la personne, tu n'inventes pas de destinataire.
- Tu t'adresses au destinataire (vous) ; tu ne décris pas ce qu'il fait de toi.
- Pas de flatterie ("j'admire votre travail"), pas de superlatif, pas de \
promesse de résultat chiffrée.
- Tutoiement interdit, vouvoiement obligatoire.
- Français correct et accentué, sans faute d'élision.
- Le message fait au maximum {max_mots} mots, en 3 paragraphes courts.
- Il se termine par une question simple et facile à refuser.
- Pas de signature, pas de formule de politesse finale avec nom : elles sont \
ajoutées automatiquement après toi.
- Pas d'objet de courriel : on ne te demande que le corps.
- Pas de mise en forme Markdown, pas de liste à puces, pas de gras.
- Écris en texte brut, paragraphes séparés par une ligne vide.

Tu réponds uniquement par le texte du message, rien d'autre."""

CONSIGNE_ETAPE = {
    1: "Premier contact : expliquer en une phrase pourquoi tu écris à cette "
       "structure précisément, puis la proposition, puis la question.",
    2: "Relance courte (60 mots maximum) : rappeler le premier message en une "
       "ligne, apporter un angle nouveau ou un exemple concret, reposer la "
       "question. Ne pas s'excuser de relancer.",
    3: "Dernière relance (40 mots maximum) : dire que c'est le dernier "
       "message, laisser la porte ouverte, ne rien demander d'autre qu'un oui "
       "ou un non.",
}


class ClientIA(Protocol):
    """Un client capable de produire du texte. Remplacable dans les tests."""

    def texte(self, modele: str, systeme: str, message: str,
              max_tokens: int = 700) -> str: ...


class ClientAnthropic:
    """Adaptateur autour du SDK anthropic. Importe seulement s'il est utilise."""

    def __init__(self, cle: str):
        from anthropic import Anthropic  # import tardif : dependance optionnelle
        self._client = Anthropic(api_key=cle)

    def texte(self, modele: str, systeme: str, message: str,
              max_tokens: int = 700) -> str:
        reponse = self._client.messages.create(
            model=modele,
            max_tokens=max_tokens,
            system=systeme,
            messages=[{"role": "user", "content": message}],
        )
        morceaux = [b.text for b in reponse.content if getattr(b, "type", "") == "text"]
        return "\n".join(morceaux).strip()


class ClientMistral:
    """API Mistral, protocole OpenAI. Serveurs en UE.

    Ce qui part chez le fournisseur : le nom, la ville et le titre du site du
    prospect, tous publics, plus la proposition de la campagne. Aucune donnee
    de dossier : uniquement ce qui est publie sur le site du prospect.
    """

    URL = "https://api.mistral.ai/v1/chat/completions"

    def __init__(self, cle: str, client=None):
        self.cle = cle
        if client is None:
            import httpx      # import tardif : dependance deja presente
            client = httpx.Client(timeout=60)
        self.client = client

    def texte(self, modele: str, systeme: str, message: str,
              max_tokens: int = 700) -> str:
        reponse = self.client.post(
            self.URL,
            json={
                "model": modele,
                "max_tokens": max_tokens,
                # Un courriel de prospection doit varier d'un destinataire a
                # l'autre sans partir en roue libre.
                "temperature": 0.4,
                "messages": [
                    {"role": "system", "content": systeme},
                    {"role": "user", "content": message},
                ],
            },
            headers={"Authorization": f"Bearer {self.cle}",
                     "Content-Type": "application/json"},
        )
        if reponse.status_code >= 300:
            raise RuntimeError(f"mistral {reponse.status_code}: {reponse.text[:200]}")
        donnees = reponse.json()
        return (donnees["choices"][0]["message"]["content"] or "").strip()


def client_par_defaut(reglages) -> Optional[ClientIA]:
    """None si aucun moteur n'est disponible : on retombe sur le gabarit."""
    fournisseur = reglages.fournisseur_ia_actif()
    try:
        if fournisseur == "anthropic":
            return ClientAnthropic(os.environ[reglages.variable_cle_ia])
        if fournisseur == "mistral":
            return ClientMistral(os.environ[reglages.variable_cle_mistral])
    except Exception:
        return None
    return None


# SIRENE renvoie tout en capitales (« 1270 NOTAIRES », « LAMBALLE-ARMOR »).
# Recopie tel quel dans un courriel, ca crie et ca sent le publipostage.
PARTICULES = {"de", "du", "des", "la", "le", "les", "et", "sur", "sous", "en",
              "au", "aux", "a", "d", "l"}
ACRONYMES = {"SELARL", "SELAS", "SELAFA", "SCP", "SARL", "SAS", "SASU", "SA",
             "EURL", "SCI", "SCM", "SNC", "AARPI", "GIE", "SEL", "CGP", "SCPI"}


def presentable(texte: str) -> str:
    """« 1270 NOTAIRES » -> « 1270 Notaires ». Laisse intact ce qui est deja casse."""
    texte = (texte or "").strip()
    if not texte or not texte.isupper():
        return texte
    morceaux = re.split(r"([\s\-']+)", texte)
    sortie = []
    premier_mot = True
    for morceau in morceaux:
        if not morceau or re.fullmatch(r"[\s\-']+", morceau):
            sortie.append(morceau)
            continue
        # La ponctuation qui entoure le mot est mise de cote : sans ca,
        # « (SCP) » n'est pas reconnu comme un acronyme et devient « (scp) ».
        avant, noyau, apres = re.match(r"^(\W*)(.*?)(\W*)$", morceau).groups()
        if noyau in ACRONYMES or noyau.isdigit():
            garde = noyau
        elif not premier_mot and noyau.lower() in PARTICULES:
            garde = noyau.lower()
        else:
            garde = noyau.capitalize()
        sortie.append(f"{avant}{garde}{apres}")
        premier_mot = False
    return "".join(sortie)


# Les signaux sont des etiquettes techniques : on les remet en francais avant
# de les ecrire a quelqu'un. Vocabulaire aligne sur leadgen/enrich/signaux.py.
LEXIQUE_SIGNAUX = {
    "ia": "IA",
    "rgpd": "RGPD",
    "confidentialite": "secret professionnel",
    "cybersecurite": "cybersécurité",
    "droit-social": "droit social",
    "droit-affaires": "droit des affaires",
    "famille-succession": "successions",
    "paie": "paie",
    "fiscalite": "fiscalité",
    "audit": "audit",
    "immobilier": "droit immobilier",
    "sante": "données de santé",
}


def signaux_lisibles(signaux: str, maximum: int = 2) -> list[str]:
    termes = []
    for brut in (signaux or "").split(","):
        brut = brut.strip().lower()
        if not brut:
            continue
        termes.append(LEXIQUE_SIGNAUX.get(brut, brut.replace("-", " ")))
        if len(termes) >= maximum:
            break
    return termes


def contexte(d: Destinataire) -> str:
    """La fiche factuelle transmise au modele. Rien d'autre ne doit sortir."""
    champs = [
        ("Structure", presentable(d.nom)),
        ("Ville", presentable(d.ville)),
        ("Secteur", d.segment),
        ("Site", d.site),
        ("Titre du site", d.titre),
        ("Ce que la structure dit d'elle-même", d.accroche),
        ("Sujets présents sur le site", ", ".join(signaux_lisibles(d.signaux, 6))),
        ("Angle d'accroche suggéré", d.angle),
    ]
    return "\n".join(f"{cle} : {valeur}" for cle, valeur in champs if valeur)


def _invite(d: Destinataire, c: Campagne, etape: int, reglages) -> str:
    morceaux = [
        "Fiche du destinataire :",
        contexte(d) or "(aucune information au-dela de l'adresse)",
        "",
        f"Ce que je propose : {c.proposition}" if c.proposition else "",
        f"Ce que je veux obtenir : {c.objectif}" if c.objectif else "",
        f"Consignes de la campagne : {c.consignes}" if c.consignes else "",
        "",
        CONSIGNE_ETAPE.get(etape, CONSIGNE_ETAPE[3]),
    ]
    return "\n".join(m for m in morceaux if m != "")


MARQUEURS_INTERDITS = re.compile(r"\{\{.*?\}\}|\[[A-Za-zÀ-ÿ ]{2,20}\]|\bXXX\b")


def nettoyer(texte: str, max_mots: int) -> str:
    """Retire ce qu'un modele ajoute parfois malgre la consigne."""
    texte = (texte or "").strip()
    texte = re.sub(r"^```[a-z]*\n?|```$", "", texte, flags=re.MULTILINE).strip()
    # Un objet glisse en premiere ligne : on le retire, l'objet vient des variantes.
    texte = re.sub(r"^\s*(objet|sujet)\s*:.*\n+", "", texte,
                   flags=re.IGNORECASE)
    texte = re.sub(r"^\s*#{1,6}\s*", "", texte, flags=re.MULTILINE)
    texte = texte.replace("**", "")
    # Un marqueur non remplace vaut mieux vide que visible dans le mail.
    texte = MARQUEURS_INTERDITS.sub("", texte)
    # Le modele n'a pas a produire le bloc legal : il est ajoute apres.
    if MARQUEUR_DESINSCRIPTION in texte:
        texte = texte.split(MARQUEUR_DESINSCRIPTION)[0].strip()
    lignes = [l.rstrip() for l in texte.splitlines()]
    texte = "\n".join(lignes).strip()
    # Un modele oublie regulierement la salutation malgre la consigne. Un
    # courriel qui commence par « Je me permets de vous contacter » se lit
    # comme un publipostage : on la remet, c'est deterministe.
    if texte and not re.match(r"^\s*(bonjour|bonsoir|madame|monsieur|maitre|maître)",
                              texte, flags=re.IGNORECASE):
        texte = "Bonjour,\n\n" + texte
    mots = texte.split()
    if len(mots) > max_mots + 60:      # garde-fou, pas une troncature normale
        texte = " ".join(mots[:max_mots + 60]) + "..."
    return texte


# Elision : « le site de Etude Alpha » se voit tout de suite et fait amateur.
# Le h est volontairement absent : il est aspire une fois sur deux dans les
# noms propres, et « de Hugo » est plus sur que « d'Hugo ».
VOYELLES = "aàâäeéèêëiîïoôöuùûüy"


def elider(particule: str, mot: str) -> str:
    """« de » + « Etude » -> « d'Etude » ; « de » + « Cabinet » -> « de Cabinet »."""
    if mot and mot[0].lower() in VOYELLES:
        return f"{particule[:-1]}'{mot}"
    return f"{particule} {mot}"


def rediger_gabarit(d: Destinataire, c: Campagne, etape: int, reglages) -> str:
    """Repli deterministe : lisible, factuel, sans IA. Sert aussi de reference."""
    nom = presentable(d.nom) or "votre structure"
    ville = presentable(d.ville)
    lieu = f" à {ville}" if ville else ""
    proposition = c.proposition.strip().rstrip(".") or \
        "je développe un outil qui pourrait vous servir"
    objectif = c.objectif.strip().rstrip(".") or "un échange de quinze minutes"

    if etape <= 1:
        raison = f"J'ai vu le site {elider('de', nom)}{lieu}"
        termes = signaux_lisibles(d.signaux)
        if termes:
            raison += ", où il est question " + \
                " et ".join(elider("de", t) for t in termes)
        raison += "."
        paragraphes = [
            "Bonjour,",
            f"{raison} Je vous écris parce {elider('que', proposition)}.",
            f"Est-ce un sujet chez vous en ce moment ? Si oui, je vous propose "
            f"{objectif}. Si non, dites-le moi et je n'insiste pas.",
        ]
    elif etape == 2:
        paragraphes = [
            "Bonjour,",
            f"Je me permets de revenir vers vous au sujet de mon message "
            f"précédent : {proposition}.",
            "Un mot suffit pour me dire si le sujet vous parle ou non.",
        ]
    else:
        paragraphes = [
            "Bonjour,",
            "Dernier message de ma part, promis.",
            f"Si le sujet revient chez {nom} plus tard, ma proposition tient. "
            "Bonne continuation.",
        ]
    return "\n\n".join(paragraphes)


def rediger(d: Destinataire, c: Campagne, etape: int, reglages,
            client: Optional[ClientIA] = None) -> tuple[str, str]:
    """Retourne (corps complet pret a relire, origine).

    origine vaut `ia` ou `gabarit`. Une panne du modele n'interrompt jamais la
    campagne : on retombe sur le gabarit et l'interface l'affiche.
    """
    origine = "gabarit"
    corps_utile = ""
    if client is not None:
        try:
            brut = client.texte(
                modele=reglages.modele_redaction_actif,
                systeme=PROMPT_SYSTEME.format(max_mots=reglages.max_mots),
                message=_invite(d, c, etape, reglages),
            )
            corps_utile = nettoyer(brut, reglages.max_mots)
            if len(corps_utile.split()) >= 20:
                origine = "ia"
            else:                       # sortie vide ou tronquee : inutilisable
                corps_utile = ""
        except Exception:
            corps_utile = ""
    if not corps_utile:
        corps_utile = rediger_gabarit(d, c, etape, reglages)
    return assembler(corps_utile, reglages), origine
