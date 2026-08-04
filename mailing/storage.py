"""Stockage SQLite : campagnes, destinataires, messages, reponses, journal.

Le journal sert de registre de traitement (RGPD) : quelle adresse, quand,
quelle action, pourquoi. C'est ce qu'on montre en cas de reclamation.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from .models import Campagne, Destinataire, Message, Reponse, Variante

SCHEMA = """
CREATE TABLE IF NOT EXISTS campagnes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nom         TEXT NOT NULL,
    segment     TEXT DEFAULT '',
    proposition TEXT DEFAULT '',
    objectif    TEXT DEFAULT '',
    consignes   TEXT DEFAULT '',
    relances    TEXT DEFAULT '3,7',
    quota_jour  INTEGER DEFAULT 0,
    statut      TEXT DEFAULT 'brouillon',
    fermetures  TEXT DEFAULT '',
    cree_le     TEXT
);

CREATE TABLE IF NOT EXISTS variantes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    campagne_id INTEGER NOT NULL,
    etape       INTEGER NOT NULL,
    objet       TEXT NOT NULL,
    actif       INTEGER DEFAULT 1,
    FOREIGN KEY (campagne_id) REFERENCES campagnes(id)
);

CREATE TABLE IF NOT EXISTS destinataires (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campagne_id        INTEGER NOT NULL,
    email              TEXT NOT NULL,
    nom                TEXT DEFAULT '',
    segment            TEXT DEFAULT '',
    ville              TEXT DEFAULT '',
    site               TEXT DEFAULT '',
    titre              TEXT DEFAULT '',
    accroche           TEXT DEFAULT '',
    signaux            TEXT DEFAULT '',
    angle              TEXT DEFAULT '',
    score              INTEGER DEFAULT 0,
    statut             TEXT DEFAULT 'actif',
    etape              INTEGER DEFAULT 0,
    prochaine_action_le TEXT DEFAULT '',
    ajoute_le          TEXT,
    UNIQUE (campagne_id, email),
    FOREIGN KEY (campagne_id) REFERENCES campagnes(id)
);

CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    destinataire_id INTEGER NOT NULL,
    etape           INTEGER NOT NULL,
    variante_id     INTEGER,
    objet           TEXT NOT NULL,
    corps           TEXT NOT NULL,
    statut          TEXT DEFAULT 'brouillon',
    origine         TEXT DEFAULT 'gabarit',
    message_id      TEXT DEFAULT '',
    erreur          TEXT DEFAULT '',
    cree_le         TEXT,
    envoye_le       TEXT,
    FOREIGN KEY (destinataire_id) REFERENCES destinataires(id)
);

CREATE TABLE IF NOT EXISTS reponses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    destinataire_id INTEGER NOT NULL,
    message_id      INTEGER,
    recu_le         TEXT,
    expediteur      TEXT,
    objet           TEXT,
    extrait         TEXT,
    categorie       TEXT DEFAULT 'inconnu',
    traitee         INTEGER DEFAULT 0,
    imap_uid        TEXT DEFAULT '',
    FOREIGN KEY (destinataire_id) REFERENCES destinataires(id)
);

CREATE TABLE IF NOT EXISTS journal (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    horodat TEXT NOT NULL,
    action  TEXT NOT NULL,
    cible   TEXT,
    detail  TEXT
);

CREATE INDEX IF NOT EXISTS idx_dest_campagne ON destinataires(campagne_id, statut);
CREATE INDEX IF NOT EXISTS idx_dest_due      ON destinataires(prochaine_action_le);
CREATE INDEX IF NOT EXISTS idx_msg_dest      ON messages(destinataire_id, etape);
CREATE INDEX IF NOT EXISTS idx_msg_statut    ON messages(statut);
CREATE INDEX IF NOT EXISTS idx_msg_smtp      ON messages(message_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reponse_uid ON reponses(imap_uid)
    WHERE imap_uid != '';
"""

# Colonnes ajoutees apres la premiere version : appliquees par ALTER TABLE.
# `CREATE TABLE IF NOT EXISTS` ne modifie pas une table deja creee.
COLONNES_AJOUTEES: dict[str, dict[str, str]] = {
    "campagnes": {"fermetures": "TEXT DEFAULT ''"},
    "messages": {},
    "destinataires": {},
    "reponses": {},
}


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Base:
    def __init__(self, chemin: Path | str):
        self.chemin = Path(chemin)
        if str(chemin) != ":memory:":
            self.chemin.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(chemin, timeout=30)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=30000")
        except sqlite3.Error:      # systeme de fichiers sans WAL
            pass
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrer()
        self.conn.commit()

    def _migrer(self) -> None:
        for table, colonnes in COLONNES_AJOUTEES.items():
            if not colonnes:
                continue
            presentes = {
                ligne["name"]
                for ligne in self.conn.execute(f"PRAGMA table_info({table})")
            }
            for nom, definition in colonnes.items():
                if nom not in presentes:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {nom} {definition}")

    # --- campagnes ------------------------------------------------------
    def creer_campagne(self, c: Campagne) -> int:
        cur = self.conn.execute(
            """INSERT INTO campagnes
               (nom, segment, proposition, objectif, consignes, relances,
                quota_jour, statut, fermetures, cree_le)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (c.nom, c.segment, c.proposition, c.objectif, c.consignes,
             c.relances, c.quota_jour, c.statut, c.fermetures, maintenant()),
        )
        self.conn.commit()
        c.id = int(cur.lastrowid)
        self.journaliser("campagne_creee", c.nom, {"id": c.id})
        return c.id

    def campagne(self, campagne_id: int) -> Optional[Campagne]:
        ligne = self.conn.execute(
            "SELECT * FROM campagnes WHERE id = ?", (campagne_id,)).fetchone()
        return self._vers_campagne(ligne) if ligne else None

    def campagnes(self) -> list[Campagne]:
        return [
            self._vers_campagne(l)
            for l in self.conn.execute("SELECT * FROM campagnes ORDER BY id DESC")
        ]

    @staticmethod
    def _vers_campagne(l: sqlite3.Row) -> Campagne:
        return Campagne(
            id=l["id"], nom=l["nom"], segment=l["segment"] or "",
            proposition=l["proposition"] or "", objectif=l["objectif"] or "",
            consignes=l["consignes"] or "",
            # Chaine vide = aucune relance, et ca doit le rester. Un `or "3,7"`
            # ici rendait deux relances a une campagne qui n'en voulait aucune.
            relances=l["relances"] if l["relances"] is not None else "3,7",
            quota_jour=l["quota_jour"] or 0, statut=l["statut"] or "brouillon",
            fermetures=l["fermetures"] or "",
        )

    def maj_campagne(self, campagne_id: int, **champs) -> None:
        autorises = {"nom", "segment", "proposition", "objectif", "consignes",
                     "relances", "quota_jour", "statut", "fermetures"}
        champs = {k: v for k, v in champs.items() if k in autorises}
        if not champs:
            return
        sql = ", ".join(f"{k} = ?" for k in champs)
        self.conn.execute(f"UPDATE campagnes SET {sql} WHERE id = ?",
                          [*champs.values(), campagne_id])
        self.conn.commit()

    # --- variantes ------------------------------------------------------
    def ajouter_variante(self, v: Variante) -> int:
        cur = self.conn.execute(
            "INSERT INTO variantes (campagne_id, etape, objet, actif) VALUES (?,?,?,?)",
            (v.campagne_id, v.etape, v.objet, v.actif),
        )
        self.conn.commit()
        v.id = int(cur.lastrowid)
        return v.id

    def variantes(self, campagne_id: int, etape: Optional[int] = None,
                  actives_seulement: bool = True) -> list[Variante]:
        sql = "SELECT * FROM variantes WHERE campagne_id = ?"
        params: list = [campagne_id]
        if etape is not None:
            sql += " AND etape = ?"
            params.append(etape)
        if actives_seulement:
            sql += " AND actif = 1"
        sql += " ORDER BY etape, id"
        return [
            Variante(id=l["id"], campagne_id=l["campagne_id"], etape=l["etape"],
                     objet=l["objet"], actif=l["actif"])
            for l in self.conn.execute(sql, params)
        ]

    def basculer_variante(self, variante_id: int, actif: bool) -> None:
        self.conn.execute("UPDATE variantes SET actif = ? WHERE id = ?",
                          (1 if actif else 0, variante_id))
        self.conn.commit()

    def stats_variantes(self, campagne_id: int) -> list[dict]:
        """Envois et reponses utiles par variante d'objet.

        Les reponses automatiques (absence du bureau) sont exclues : elles ne
        disent rien de la qualite de l'objet.
        """
        lignes = self.conn.execute(
            """SELECT v.id, v.etape, v.objet, v.actif,
                      COUNT(DISTINCT m.id) AS envois,
                      COUNT(DISTINCT CASE WHEN r.categorie IN
                            ('interesse','pas_interesse','desinscription')
                            THEN r.id END) AS reponses,
                      COUNT(DISTINCT CASE WHEN r.categorie = 'interesse'
                            THEN r.id END) AS interesses
                 FROM variantes v
                 LEFT JOIN messages m
                        ON m.variante_id = v.id AND m.statut = 'envoye'
                 LEFT JOIN reponses r ON r.message_id = m.id
                WHERE v.campagne_id = ?
                GROUP BY v.id
                ORDER BY v.etape, v.id""",
            (campagne_id,),
        ).fetchall()
        return [dict(l) for l in lignes]

    def assignations_variantes(self, campagne_id: int) -> dict[int, int]:
        """Combien de messages portent chaque variante, brouillons compris.

        Le comptage des seuls envois ne suffit pas : sans ca, un lot de
        cinquante brouillons ecrits d'un coup recoit cinquante fois le meme
        objet, puisque aucun n'est encore parti.
        """
        lignes = self.conn.execute(
            """SELECT m.variante_id AS id, COUNT(*) AS n
                 FROM messages m
                 JOIN destinataires d ON d.id = m.destinataire_id
                WHERE d.campagne_id = ? AND m.variante_id IS NOT NULL
                  AND m.statut != 'rejete'
                GROUP BY m.variante_id""",
            (campagne_id,)).fetchall()
        return {l["id"]: l["n"] for l in lignes}

    # --- destinataires --------------------------------------------------
    def ajouter_destinataire(self, d: Destinataire) -> Optional[int]:
        """None si l'adresse est deja dans cette campagne (pas de doublon)."""
        try:
            cur = self.conn.execute(
                """INSERT INTO destinataires
                   (campagne_id, email, nom, segment, ville, site, titre,
                    accroche, signaux, angle, score, statut, etape,
                    prochaine_action_le, ajoute_le)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (d.campagne_id, d.email.lower().strip(), d.nom, d.segment,
                 d.ville, d.site, d.titre, d.accroche, d.signaux, d.angle,
                 d.score, d.statut, d.etape, d.prochaine_action_le, maintenant()),
            )
        except sqlite3.IntegrityError:
            return None
        self.conn.commit()
        d.id = int(cur.lastrowid)
        return d.id

    def destinataire(self, dest_id: int) -> Optional[Destinataire]:
        l = self.conn.execute(
            "SELECT * FROM destinataires WHERE id = ?", (dest_id,)).fetchone()
        return self._vers_destinataire(l) if l else None

    def destinataire_par_email(self, email: str) -> Optional[Destinataire]:
        l = self.conn.execute(
            "SELECT * FROM destinataires WHERE email = ? ORDER BY id DESC LIMIT 1",
            (email.lower().strip(),)).fetchone()
        return self._vers_destinataire(l) if l else None

    def destinataires(self, campagne_id: Optional[int] = None,
                      statut: Optional[str] = None,
                      limite: Optional[int] = None) -> list[Destinataire]:
        sql = "SELECT * FROM destinataires WHERE 1=1"
        params: list = []
        if campagne_id is not None:
            sql += " AND campagne_id = ?"
            params.append(campagne_id)
        if statut:
            sql += " AND statut = ?"
            params.append(statut)
        sql += " ORDER BY score DESC, id"
        if limite:
            sql += " LIMIT ?"
            params.append(limite)
        return [self._vers_destinataire(l)
                for l in self.conn.execute(sql, params)]

    @staticmethod
    def _vers_destinataire(l: sqlite3.Row) -> Destinataire:
        return Destinataire(
            id=l["id"], campagne_id=l["campagne_id"], email=l["email"],
            nom=l["nom"] or "", segment=l["segment"] or "",
            ville=l["ville"] or "", site=l["site"] or "",
            titre=l["titre"] or "", accroche=l["accroche"] or "",
            signaux=l["signaux"] or "", angle=l["angle"] or "",
            score=l["score"] or 0, statut=l["statut"] or "actif",
            etape=l["etape"] or 0,
            prochaine_action_le=l["prochaine_action_le"] or "",
        )

    def maj_destinataire(self, dest_id: int, **champs) -> None:
        autorises = {"statut", "etape", "prochaine_action_le", "score"}
        champs = {k: v for k, v in champs.items() if k in autorises}
        if not champs:
            return
        sql = ", ".join(f"{k} = ?" for k in champs)
        self.conn.execute(f"UPDATE destinataires SET {sql} WHERE id = ?",
                          [*champs.values(), dest_id])
        self.conn.commit()

    def arreter_sequence(self, dest_id: int, statut: str, motif: str = "") -> None:
        """Sort le destinataire de la sequence et annule ses brouillons."""
        self.conn.execute(
            "UPDATE destinataires SET statut = ?, prochaine_action_le = '' WHERE id = ?",
            (statut, dest_id))
        self.conn.execute(
            "UPDATE messages SET statut = 'rejete', erreur = ? "
            "WHERE destinataire_id = ? AND statut IN ('brouillon','valide')",
            (motif or statut, dest_id))
        self.conn.commit()
        self.journaliser("sequence_arretee", str(dest_id),
                         {"statut": statut, "motif": motif})

    # --- messages -------------------------------------------------------
    def creer_message(self, m: Message) -> int:
        cur = self.conn.execute(
            """INSERT INTO messages
               (destinataire_id, etape, variante_id, objet, corps, statut,
                origine, message_id, erreur, cree_le)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (m.destinataire_id, m.etape, m.variante_id, m.objet, m.corps,
             m.statut, m.origine, m.message_id, m.erreur, maintenant()),
        )
        self.conn.commit()
        m.id = int(cur.lastrowid)
        return m.id

    def message(self, message_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()

    def message_par_smtp_id(self, smtp_id: str) -> Optional[sqlite3.Row]:
        if not smtp_id:
            return None
        return self.conn.execute(
            "SELECT * FROM messages WHERE message_id = ?", (smtp_id,)).fetchone()

    def messages(self, destinataire_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM messages WHERE destinataire_id = ? ORDER BY etape, id",
            (destinataire_id,)).fetchall()

    def maj_message(self, message_id: int, **champs) -> None:
        autorises = {"objet", "corps", "statut", "origine", "erreur",
                     "message_id", "variante_id"}
        champs = {k: v for k, v in champs.items() if k in autorises}
        if not champs:
            return
        sql = ", ".join(f"{k} = ?" for k in champs)
        self.conn.execute(f"UPDATE messages SET {sql} WHERE id = ?",
                          [*champs.values(), message_id])
        self.conn.commit()

    def reprendre_messages_en_erreur(self, campagne_id: Optional[int] = None) -> int:
        """Remet en file les messages tombes sur une erreur d'envoi.

        Un echec technique passe le message en `erreur` (`boucle.envoyer_lot`),
        et il n'en ressort jamais tout seul : le lot du lendemain ne regarde que
        les `valide`. Sans ca, une coupure du serveur d'envoi retire
        definitivement des destinataires de la campagne, en silence.

        On ne touche qu'au statut `erreur` : un `rejete` est une decision
        (desinscription, reponse recue), pas un incident, et il doit le rester.
        L'envoi reste conditionne a `m.etape = d.etape + 1`, donc un message
        deja parti ne peut pas etre reexpedie par ce biais.
        """
        sql = ("UPDATE messages SET statut = 'valide', erreur = '' "
               "WHERE statut = 'erreur'")
        params: list = []
        if campagne_id is not None:
            sql += (" AND destinataire_id IN (SELECT id FROM destinataires"
                    " WHERE campagne_id = ?)")
            params.append(campagne_id)
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        repris = int(cur.rowcount)
        if repris:
            self.journaliser("messages_repris", str(campagne_id or "toutes"),
                             {"repris": repris})
        return repris

    def marquer_envoye(self, message_id: int, smtp_id: str, horodat: str) -> None:
        self.conn.execute(
            "UPDATE messages SET statut = 'envoye', message_id = ?, envoye_le = ?,"
            " erreur = '' WHERE id = ?",
            (smtp_id, horodat, message_id))
        self.conn.commit()

    def envois_du_jour(self, jour: str) -> int:
        """jour au format AAAA-MM-JJ (UTC, comme les horodatages stockes)."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM messages WHERE statut = 'envoye' "
            "AND substr(envoye_le, 1, 10) = ?", (jour,)).fetchone()[0]

    def envois_du_jour_campagne(self, jour: str, campagne_id: int) -> int:
        return self.conn.execute(
            """SELECT COUNT(*) FROM messages m
                 JOIN destinataires d ON d.id = m.destinataire_id
                WHERE m.statut = 'envoye' AND substr(m.envoye_le, 1, 10) = ?
                  AND d.campagne_id = ?""",
            (jour, campagne_id)).fetchone()[0]

    # --- files d'attente ------------------------------------------------
    def a_rediger(self, campagne_id: int, nb_etapes: int, horodat: str,
                  limite: int = 50) -> list[Destinataire]:
        """Destinataires dont l'etape suivante est due et n'a pas de brouillon."""
        lignes = self.conn.execute(
            """SELECT d.* FROM destinataires d
                WHERE d.campagne_id = ? AND d.statut = 'actif'
                  AND d.etape < ?
                  AND (d.prochaine_action_le = '' OR d.prochaine_action_le <= ?)
                  AND NOT EXISTS (
                        SELECT 1 FROM messages m
                         WHERE m.destinataire_id = d.id
                           AND m.etape = d.etape + 1
                           AND m.statut IN ('brouillon','valide','envoye'))
                ORDER BY d.score DESC, d.id
                LIMIT ?""",
            (campagne_id, nb_etapes, horodat, limite),
        ).fetchall()
        return [self._vers_destinataire(l) for l in lignes]

    def a_envoyer(self, campagne_id: Optional[int], horodat: str,
                  limite: int = 50) -> list[sqlite3.Row]:
        """Messages valides dont l'echeance est atteinte, meilleurs scores d'abord."""
        sql = """SELECT m.*, d.email, d.nom AS dest_nom, d.campagne_id,
                        d.score AS dest_score
                   FROM messages m
                   JOIN destinataires d ON d.id = m.destinataire_id
                   JOIN campagnes c ON c.id = d.campagne_id
                  WHERE m.statut = 'valide' AND d.statut = 'actif'
                    AND c.statut = 'active'
                    AND m.etape = d.etape + 1
                    AND (d.prochaine_action_le = '' OR d.prochaine_action_le <= ?)"""
        params: list = [horodat]
        if campagne_id is not None:
            sql += " AND d.campagne_id = ?"
            params.append(campagne_id)
        sql += " ORDER BY d.score DESC, m.id LIMIT ?"
        params.append(limite)
        return self.conn.execute(sql, params).fetchall()

    # --- reponses -------------------------------------------------------
    def enregistrer_reponse(self, r: Reponse, imap_uid: str = "") -> Optional[int]:
        """None si ce message a deja ete releve (idempotence du releve IMAP)."""
        try:
            cur = self.conn.execute(
                """INSERT INTO reponses
                   (destinataire_id, message_id, recu_le, expediteur, objet,
                    extrait, categorie, traitee, imap_uid)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (r.destinataire_id, r.message_id, r.recu_le, r.expediteur,
                 r.objet, r.extrait, r.categorie, r.traitee, imap_uid),
            )
        except sqlite3.IntegrityError:
            return None
        self.conn.commit()
        r.id = int(cur.lastrowid)
        return r.id

    def reponses(self, campagne_id: Optional[int] = None,
                 limite: int = 200) -> list[sqlite3.Row]:
        sql = """SELECT r.*, d.email, d.nom AS dest_nom, d.campagne_id
                   FROM reponses r
                   JOIN destinataires d ON d.id = r.destinataire_id"""
        params: list = []
        if campagne_id is not None:
            sql += " WHERE d.campagne_id = ?"
            params.append(campagne_id)
        sql += " ORDER BY r.recu_le DESC, r.id DESC LIMIT ?"
        params.append(limite)
        return self.conn.execute(sql, params).fetchall()

    def marquer_reponse_traitee(self, reponse_id: int) -> None:
        self.conn.execute("UPDATE reponses SET traitee = 1 WHERE id = ?",
                          (reponse_id,))
        self.conn.commit()

    # --- journal et stats -----------------------------------------------
    def journaliser(self, action: str, cible: str = "", detail=None) -> None:
        self.conn.execute(
            "INSERT INTO journal (horodat, action, cible, detail) VALUES (?,?,?,?)",
            (maintenant(), action, cible,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None),
        )
        self.conn.commit()

    def journal(self, limite: int = 200) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM journal ORDER BY id DESC LIMIT ?", (limite,)).fetchall()

    def stats_campagne(self, campagne_id: int) -> dict:
        c = self.conn
        par_statut = {
            l["statut"]: l["n"] for l in c.execute(
                "SELECT statut, COUNT(*) n FROM destinataires WHERE campagne_id = ?"
                " GROUP BY statut", (campagne_id,))
        }
        envoyes = c.execute(
            """SELECT COUNT(*) FROM messages m JOIN destinataires d
                 ON d.id = m.destinataire_id
                WHERE d.campagne_id = ? AND m.statut = 'envoye'""",
            (campagne_id,)).fetchone()[0]
        brouillons = c.execute(
            """SELECT COUNT(*) FROM messages m JOIN destinataires d
                 ON d.id = m.destinataire_id
                WHERE d.campagne_id = ? AND m.statut = 'brouillon'""",
            (campagne_id,)).fetchone()[0]
        valides = c.execute(
            """SELECT COUNT(*) FROM messages m JOIN destinataires d
                 ON d.id = m.destinataire_id
                WHERE d.campagne_id = ? AND m.statut = 'valide'""",
            (campagne_id,)).fetchone()[0]
        reponses = c.execute(
            """SELECT COUNT(*) FROM reponses r JOIN destinataires d
                 ON d.id = r.destinataire_id
                WHERE d.campagne_id = ? AND r.categorie IN
                      ('interesse','pas_interesse','desinscription')""",
            (campagne_id,)).fetchone()[0]
        interesses = c.execute(
            """SELECT COUNT(*) FROM reponses r JOIN destinataires d
                 ON d.id = r.destinataire_id
                WHERE d.campagne_id = ? AND r.categorie = 'interesse'""",
            (campagne_id,)).fetchone()[0]
        return {
            "destinataires": sum(par_statut.values()),
            "par_statut": par_statut,
            "envoyes": envoyes,
            "brouillons": brouillons,
            "valides": valides,
            "reponses": reponses,
            "interesses": interesses,
            "taux_reponse": round(100 * reponses / envoyes, 1) if envoyes else 0.0,
        }

    def tableau_de_bord(self, jour: str, depuis: str) -> dict:
        """Vue d'ensemble, toutes campagnes confondues.

        `jour` au format AAAA-MM-JJ pour le compteur du jour, `depuis` en ISO
        pour borner l'activite recente.
        """
        c = self.conn
        envoyes = c.execute(
            "SELECT COUNT(*) FROM messages WHERE statut = 'envoye'").fetchone()[0]
        a_relire = c.execute(
            "SELECT COUNT(*) FROM messages WHERE statut = 'brouillon'").fetchone()[0]
        prets = c.execute(
            "SELECT COUNT(*) FROM messages WHERE statut = 'valide'").fetchone()[0]
        en_erreur = c.execute(
            "SELECT COUNT(*) FROM messages WHERE statut = 'erreur'").fetchone()[0]

        par_categorie = {
            l["categorie"]: l["n"] for l in c.execute(
                "SELECT categorie, COUNT(*) n FROM reponses GROUP BY categorie")
        }
        par_statut = {
            l["statut"]: l["n"] for l in c.execute(
                "SELECT statut, COUNT(*) n FROM destinataires GROUP BY statut")
        }
        # Les reponses automatiques ne disent rien : elles ne comptent pas dans
        # le taux, comme pour le score des variantes.
        utiles = sum(par_categorie.get(k, 0)
                     for k in ("interesse", "pas_interesse", "desinscription"))

        activite = [
            {"jour": l["j"], "envoyes": l["n"]} for l in c.execute(
                """SELECT substr(envoye_le, 1, 10) j, COUNT(*) n
                     FROM messages
                    WHERE statut = 'envoye' AND envoye_le >= ?
                    GROUP BY j ORDER BY j""", (depuis,))
        ]

        a_traiter = c.execute(
            """SELECT r.*, d.email, d.nom AS dest_nom
                 FROM reponses r JOIN destinataires d ON d.id = r.destinataire_id
                WHERE r.categorie IN ('interesse', 'inconnu') AND r.traitee = 0
                ORDER BY CASE r.categorie WHEN 'interesse' THEN 0 ELSE 1 END,
                         r.recu_le DESC
                LIMIT 10""").fetchall()

        return {
            "envoyes": envoyes,
            "envoyes_aujourdhui": self.envois_du_jour(jour),
            "a_relire": a_relire,
            "prets": prets,
            "en_erreur": en_erreur,
            "reponses": utiles,
            "interesses": par_categorie.get("interesse", 0),
            "rebonds": par_categorie.get("rebond", 0),
            "desinscrits": par_statut.get("desinscrit", 0),
            "taux_reponse": round(100 * utiles / envoyes, 1) if envoyes else 0.0,
            "par_categorie": par_categorie,
            "par_statut": par_statut,
            "activite": activite,
            "a_traiter": a_traiter,
        }

    def fermer(self) -> None:
        self.conn.close()


def ouvrir(chemin: Path | str) -> Base:
    return Base(chemin)


def emails_connus(base: Base, emails: Iterable[str]) -> set[str]:
    """Adresses deja presentes dans une campagne, toutes campagnes confondues.

    Sert a ne pas contacter deux fois la meme structure depuis deux campagnes.
    """
    emails = [e.lower().strip() for e in emails]
    if not emails:
        return set()
    trouves = set()
    for i in range(0, len(emails), 400):     # SQLite limite le nombre de ?
        lot = emails[i:i + 400]
        lignes = base.conn.execute(
            f"SELECT email FROM destinataires WHERE email IN ({','.join('?' * len(lot))})",
            lot)
        trouves.update(l["email"] for l in lignes)
    return trouves
