"""Multilingual email reading (front D1): Italian and Spanish vendor formats for quotes,
footers, Takeout labels, automated/list addresses, bounce notices, and re-cutting `body_new`
when `data_languages` changes. Every name, address and message here is invented."""

from __future__ import annotations

import json
import re
import sqlite3

import pytest

from contacts import db, deliverability as dl, identity, ingest, lexicon, mbox, people, settings, text


@pytest.fixture(autouse=True)
def _fresh_cache():
    lexicon.clear_cache()
    yield
    lexicon.clear_cache()


# --- quotes & forwards: Gmail, Outlook, Apple Mail, Thunderbird, Yahoo -------------------------

@pytest.mark.parametrize("body, expected", [
    # Gmail IT (inline + wrapped)
    ("Perfetto, ci sentiamo domani!\n\n"
     "Il giorno lun 3 mar 2014 alle ore 10:22 Giulia Rossi <giulia@posta.example> ha scritto:\n"
     "> Ciao, possiamo sentirci domani mattina?",
     "Perfetto, ci sentiamo domani!"),
    ("Grazie mille!\n\n"
     "Il giorno mer 12 gen 2022 alle ore 14:35 Alessandro Conti\n"
     "<alessandro.conti@posta.example> ha scritto:\n"
     "> Ti allego la bozza.",
     "Grazie mille!"),
    # Thunderbird IT ("In data ... ha scritto:" and "Messaggio Inoltrato")
    ("D'accordo, procediamo così.\n\n"
     "In data 12/01/2022 14:35, Giulia Rossi <giulia@posta.example> ha scritto:\n"
     "> Confermi l'orario della riunione?",
     "D'accordo, procediamo così."),
    ("Ti giro questo messaggio.\n\n"
     "-------- Messaggio Inoltrato --------\n"
     "Oggetto: Seminario\nData: Wed, 12 Jan 2022 14:35:00 +0100\nDa: Marco Bianchi <marco@posta.example>",
     "Ti giro questo messaggio."),
    # Apple Mail IT (reply + "Inizio messaggio inoltrato:")
    ("Va bene, a dopo.\n\n"
     "Il giorno 3 mar 2014, alle ore 10:22, Giulia Rossi <giulia@posta.example> ha scritto:\n"
     "> Confermato per le 15.",
     "Va bene, a dopo."),
    ("Ti inoltro il programma.\n\n"
     "Inizio messaggio inoltrato:\n\n"
     "Da: Marco Bianchi <marco@posta.example>\n"
     "Oggetto: Programma del convegno\n"
     "Data: 12 gennaio 2022 14:57:18 CET\n"
     "A: Giulia Rossi <giulia@posta.example>\n\n"
     "Ecco il programma definitivo.",
     "Ti inoltro il programma."),
    # Outlook Desktop & Web IT ("Inviato:", "Inviato il:", "CC:", underscores, dashed separator)
    ("Confermo la mia presenza.\n\n"
     "Da: Giulia Rossi <giulia@posta.example>\n"
     "Inviato: lunedì 3 marzo 2014 10:22\n"
     "A: Marco Bianchi <marco@posta.example>\n"
     "Oggetto: Riunione di progetto\n\n"
     "Puoi partecipare giovedì?",
     "Confermo la mia presenza."),
    ("Ricevuto, grazie.\n\n"
     "Da: Giulia Rossi <giulia@posta.example>\n"
     "Inviato il: lunedì 3 marzo 2014 10:22\n"
     "A: Marco Bianchi <marco@posta.example>\n"
     "Oggetto: Bozza",
     "Ricevuto, grazie."),
    ("Tutto chiaro.\n\n"
     "Da: Giulia Rossi <giulia@posta.example>\n"
     "A: Marco Bianchi <marco@posta.example>\n"
     "CC: Luca Verdi <luca@posta.example>\n"
     "Inviato: lunedì 3 marzo 2014 10:22",
     "Tutto chiaro."),
    ("Grazie per l'aggiornamento.\n\n"
     "________________________________\n"
     "Da: Giulia Rossi <giulia@posta.example>\n"
     "Inviato: lunedì 3 marzo 2014 10:22",
     "Grazie per l'aggiornamento."),
    ("Vedi sotto.\n\n-----Messaggio Originale-----\nDa: Marco Bianchi\nTesto vecchio",
     "Vedi sotto."),
    # Gmail ES (accented + unaccented) & Yahoo Mail ES
    ("¡Perfecto, hablamos mañana!\n\n"
     "El lun, 3 mar 2014 a las 10:22, Carlos Ruiz (<carlos@correo.example>) escribió:\n"
     "> Hola, ¿podemos hablar mañana?",
     "¡Perfecto, hablamos mañana!"),
    ("Listo, gracias.\n\n"
     "El 03/03/2014 a las 10:22, Carlos Ruiz escribio:\n"
     "> Te envío el borrador.",
     "Listo, gracias."),
    ("De acuerdo, nos vemos allí.\n\n"
     "El jue, 11 de jul de 2024 a la(s) 5:03 p. m., ana@correo.example escribió:\n"
     "> ¿Nos vemos en la cafetería?",
     "De acuerdo, nos vemos allí."),
    # Apple Mail ES (reply + "Inicio del mensaje reenviado:")
    ("Genial, gracias.\n\n"
     "El 3 mar 2014, a las 10:22, Carlos Ruiz <carlos@correo.example> escribió:\n"
     "> Ya está todo listo.",
     "Genial, gracias."),
    ("Te reenvío este correo.\n\n"
     "Inicio del mensaje reenviado:\n\n"
     "De: Carlos Ruiz <carlos@correo.example>\n"
     "Asunto: Programa del congreso\n"
     "Fecha: 18 de julio de 2025, 14:25:47 GMT-6\n"
     "Para: Ana López <ana@correo.example>\n\n"
     "Adjunto el programa final.",
     "Te reenvío este correo."),
    # Outlook Desktop & Web ES ("Enviado el:", "Enviado:", "CC:", dashed separators)
    ("Confirmo mi asistencia.\n\n"
     "De: Carlos Ruiz <carlos@correo.example>\n"
     "Enviado el: lunes, 3 de marzo de 2014 10:22\n"
     "Para: Ana López <ana@correo.example>\n"
     "Asunto: Reunión de proyecto\n\n"
     "¿Puedes asistir el jueves?",
     "Confirmo mi asistencia."),
    ("Recibido, muchas gracias.\n\n"
     "De: Carlos Ruiz <carlos@correo.example>\n"
     "Enviado: lunes, 3 de marzo de 2014 10:22\n"
     "Para: Ana López <ana@correo.example>\n"
     "Asunto: Propuesta",
     "Recibido, muchas gracias."),
    ("Todo claro.\n\n"
     "De: Carlos Ruiz <carlos@correo.example>\n"
     "Para: Ana López <ana@correo.example>\n"
     "CC: Diego Pérez <diego@correo.example>\n"
     "Enviado el: lunes, 3 de marzo de 2014 10:22",
     "Todo claro."),
    ("Mira abajo.\n\n-----Mensaje Original-----\nDe: Carlos Ruiz\nTexto viejo",
     "Mira abajo."),
    ("Te paso esto.\n\n---------- Mensaje Reenviado ---------\nDe: Carlos Ruiz\nHola",
     "Te paso esto."),
])
def test_italian_and_spanish_quotes_strip_cleanly(body, expected):
    assert text.strip_quotes(body) == expected


def test_html_outlook_and_gmail_replies_in_italian_and_spanish():
    es_html = (
        "<html><body><p>De acuerdo, nos vemos el jueves.</p>"
        "<p>Obtener Outlook para Android</p>"
        "<div><p><b>De:</b> Carlos Ruiz &lt;carlos@correo.example&gt;<br>"
        "<b>Enviado el:</b> lunes, 3 de marzo de 2014 10:22<br>"
        "<b>Para:</b> Ana López &lt;ana@correo.example&gt;<br>"
        "<b>Asunto:</b> Reunión</p></div>"
        "<p>¿Quedamos el jueves?</p></body></html>"
    )
    assert text.strip_quotes(text.html_to_text(es_html)) == "De acuerdo, nos vemos el jueves."

    it_html = (
        "<html><body><div>Va bene, confermo.</div>"
        "<div>Scarica Outlook per iOS</div>"
        '<div class="gmail_quote">Il giorno lun 3 mar 2014 alle ore 10:22 Giulia Rossi &lt;giulia@posta.example&gt; ha scritto:'
        "<blockquote>Ci vediamo giovedì?</blockquote></div></body></html>"
    )
    assert text.strip_quotes(text.html_to_text(it_html)) == "Va bene, confermo."


# --- mobile & client footers ------------------------------------------------------------------

@pytest.mark.parametrize("footer", [
    # Italian
    "Inviato da iPhone",
    "Inviato da iPad",
    "Inviato dal mio iPhone",
    "Inviato dal mio Samsung Galaxy",
    "Inviato da Posta per Windows",
    "Inviato da Outlook",
    "Inviato da Yahoo Mail",
    "Inviato con Proton Mail email sicura.",
    "Inviato con ProtonMail",
    "Scarica Outlook per Android",
    "Scarica Outlook per iOS",
    "Ottieni Outlook per Android",
    "Ottieni Outlook per iOS",
    # Spanish
    "Enviado desde mi iPhone",
    "Enviado desde mi iPad",
    "Enviado desde mi Galaxy",
    "Enviado desde iPhone",
    "Enviado desde iPad",
    "Enviado desde Outlook",
    "Enviado desde Correo para Windows",
    "Enviado desde Mail para Windows",
    "Enviado desde Yahoo Mail para Android",
    "Enviado desde Proton Mail para dispositivos móviles",
    "Enviado con Proton Mail correo electrónico seguro",
    "Obtener Outlook para Android",
    "Obtener Outlook para iOS",
    "Consigue Outlook para Android",
])
def test_italian_and_spanish_footers_strip_cleanly(footer):
    assert text.strip_quotes(f"Ciao / Hola!\n\n{footer}") == "Ciao / Hola!"


def test_ordinary_prose_is_never_truncated_by_it_es_rules():
    prose = (
        "Em 2001 eu morava na Itália.\n"
        "Il caffè è pronto e in data odierna confermo la mia presenza.\n"
        "El fin de semana voy a escribir sobre el viaje.\n"
        "Sentimentos à parte, seguimos juntos.\n"
        "On the road again."
    )
    assert text.strip_quotes(prose) == prose


# --- Takeout system labels, machine addresses, list addresses ---------------------------------

def test_takeout_labels_work_in_italian_and_spanish_alone():
    settings.save({"data_languages": ["it"]})
    for label, kind in (
        ("Posta inviata", "sent"), ("Inviati", "sent"), ("Messaggi inviati", "sent"), ("E-mail inviate", "sent"),
        ("Bozze", "draft"), ("Spam", "spam"), ("Posta indesiderata", "spam"),
        ("Cestino", "trash"), ("Posta eliminata", "trash"), ("Chat", "chat"),
        ("Posta in arrivo", "inbox"), ("In arrivo", "inbox"),
        ("Tutti i messaggi", None), ("Speciali", None), ("Lavoro", None),
    ):
        assert identity.label_kind(label) == kind, label

    settings.save({"data_languages": ["es"]})
    for label, kind in (
        ("Enviados", "sent"), ("Elementos enviados", "sent"), ("Mensajes enviados", "sent"),
        ("Correo enviado", "sent"), ("Borradores", "draft"), ("Borrador", "draft"),
        ("Spam", "spam"), ("Correo no deseado", "spam"), ("Correo basura", "spam"),
        ("Papelera", "trash"), ("Elementos eliminados", "trash"), ("Chat", "chat"),
        ("Recibidos", "inbox"), ("Bandeja de entrada", "inbox"),
        ("Todos", None), ("Destacados", None), ("Trabajo", None),
    ):
        assert identity.label_kind(label) == kind, label


def test_mbox_decodes_rfc2047_italian_and_spanish_gmail_labels():
    raw = (
        b"From 1638457295838578593@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-Gmail-Labels: =?UTF-8?Q?Correo_no_deseado?=,=?UTF-8?Q?Bandeja_de_entrada?=\n"
        b"Date: Mon, 05 Mar 2018 10:30:00 +0100\n"
        b"From: Carlos Ruiz <carlos@correo.example>\n"
        b"To: ana@correo.example\n"
        b"Subject: Hola\n\n"
        b"Nos vemos.\n\nObtener Outlook para Android\n"
    )
    parsed = mbox.parse_message(raw)
    assert parsed["labels"] == ["Correo no deseado", "Bandeja de entrada"]
    assert [identity.label_kind(lbl) for lbl in parsed["labels"]] == ["spam", "inbox"]
    assert parsed["body_new"] == "Nos vemos."


def test_machine_and_list_addresses_in_italian_and_spanish():
    for addr in (
        "nonrispondere@banca.example", "non-rispondere@servizio.example", "nessunarisposta@ente.example",
        "nessuna-risposta@ente.example", "notifiche@portale.example", "avvisi@comune.example",
        "no-responder@banco.example", "noresponder@servicio.example", "no-contestar@portal.example",
        "notificaciones@empresa.example", "alerta@sistema.example", "corso@liste.uni.example",
    ):
        assert identity.is_machine(addr), addr

    # Real people and previously guarded addresses are never marked as machines.
    for addr in ("giulia.rossi@posta.example", "carlos.ruiz@correo.example", "avisos@turma.example.org"):
        assert not identity.is_machine(addr), addr

    lists = lexicon.compile(people.LIST_WORDS, lexicon.langs("archive"))
    for local in ("tutti", "docenti", "studenti", "gruppo", "liste", "equipo", "alumnos", "profesores", "miembros"):
        assert lists.search(local), local
    for local in ("giulia.rossi", "marco.bianchi", "carlos.ruiz"):
        assert not lists.search(local), local


# --- bounces (deliverability.py) --------------------------------------------------------------

GMAIL_IT_HARD = """Indirizzo non trovato

Il tuo messaggio non è stato recapitato a marco.vecchio@posta.example perché l'indirizzo non è stato trovato o non può ricevere email.

----- Messaggio originale -----

From: owner@posta.example
To: marco.vecchio@posta.example
Cc: luca.vivo@posta.example
Subject: Ciao

Ciao Marco, anche Luca (luca.vivo@posta.example) viene domani.
"""

EXCHANGE_IT_HARD = """Il recapito non è riuscito ai seguenti destinatari o gruppi:

giulia.chiusa@azienda.example
L'indirizzo di posta elettronica immesso non è stato trovato. Verificare l'indirizzo del destinatario.

Intestazioni del messaggio originale:

From: owner@posta.example
To: giulia.chiusa@azienda.example
Cc: chiara.viva@azienda.example
"""

GMAIL_IT_FULL = """Messaggio non recapitato

Si è verificato un problema durante il recapito del messaggio a paolo.pieno@posta.example.
La casella di posta del destinatario è piena e al momento non può accettare messaggi.

----- Messaggio originale -----

Cc: sara.viva@posta.example
"""

GMAIL_IT_SOFT = """Recapito incompleto

Si è verificato un problema temporaneo durante il recapito del messaggio a elena.attesa@posta.example.
Gmail riproverà per altre 44 ore.
"""

GMAIL_IT_SPAM = """Messaggio bloccato

Il tuo messaggio a davide.filtro@posta.example è stato bloccato come spam.
"""

GMAIL_ES_HARD = """No se ha encontrado la dirección

Tu mensaje no se ha entregado a carlos.viejo@correo.example porque no se ha encontrado la dirección o esta no puede recibir correo.

----- Mensaje original -----

From: owner@correo.example
To: carlos.viejo@correo.example
Cc: diego.vivo@correo.example
Subject: Hola

Hola Carlos, también viene Diego (diego.vivo@correo.example).
"""

EXCHANGE_ES_HARD = """No se pudo entregar a estos destinatarios o grupos:

laura.baja@empresa.example
No se encontró la dirección de correo electrónico que escribió. Compruebe la dirección del destinatario.

Encabezados del mensaje original:

From: owner@correo.example
To: laura.baja@empresa.example
Cc: marta.viva@empresa.example
"""

GMAIL_ES_FULL = """No se ha podido entregar el mensaje

El buzón del destinatario está lleno y no puede aceptar mensajes en este momento: pedro.lleno@correo.example.

----- Mensaje original -----

Cc: sofia.viva@correo.example
"""

GMAIL_ES_SOFT = """Entrega incompleta

Se ha producido un problema temporal al entregar tu mensaje a lucia.espera@correo.example.
Gmail volverá a intentar la entrega durante 44 horas más.
"""

GMAIL_ES_SPAM = """Mensaje bloqueado

Tu mensaje a jorge.filtro@correo.example ha sido bloqueado por spam.
"""


def test_italian_and_spanish_bounce_notices_are_classified_and_ignore_original_copy():
    assert dl.read_notice(None, GMAIL_IT_HARD, "Notifica sullo stato del recapito (errore)") == {
        "marco.vecchio@posta.example": ("hard", ""),
    }
    assert dl.read_notice(None, EXCHANGE_IT_HARD, "Non recapitabile: Riunione") == {
        "giulia.chiusa@azienda.example": ("hard", ""),
    }
    assert dl.read_notice(None, GMAIL_IT_FULL, "Messaggio non recapitato") == {
        "paolo.pieno@posta.example": ("full", ""),
    }
    assert dl.read_notice(None, GMAIL_IT_SOFT, "Notifica sullo stato del recapito (ritardo)") == {
        "elena.attesa@posta.example": ("soft", ""),
    }
    assert dl.read_notice(None, GMAIL_IT_SPAM, "Messaggio non recapitato") == {
        "davide.filtro@posta.example": ("soft", ""),
    }

    assert dl.read_notice(None, GMAIL_ES_HARD, "Notificación de estado de entrega (fallo)") == {
        "carlos.viejo@correo.example": ("hard", ""),
    }
    assert dl.read_notice(None, EXCHANGE_ES_HARD, "No se pudo entregar: Propuesta") == {
        "laura.baja@empresa.example": ("hard", ""),
    }
    assert dl.read_notice(None, GMAIL_ES_FULL, "Error en la entrega") == {
        "pedro.lleno@correo.example": ("full", ""),
    }
    assert dl.read_notice(None, GMAIL_ES_SOFT, "Notificación de estado de entrega (retraso)") == {
        "lucia.espera@correo.example": ("soft", ""),
    }
    assert dl.read_notice(None, GMAIL_ES_SPAM, "Error de entrega") == {
        "jorge.filtro@correo.example": ("soft", ""),
    }


def test_italian_and_spanish_bounce_subjects_and_reply_prefixes():
    for subject in (
        "Non recapitabile: Riunione", "Impossibile recapitare: Bozza", "Avviso di mancato recapito",
        "Notifica sullo stato del recapito (errore)", "Messaggio non recapitato", "Errore di consegna",
        "No se puede entregar: Propuesta", "No se pudo entregar: Reunión", "Error de entrega",
        "Error en la entrega", "Fallo de entrega", "Notificación de estado de entrega (fallo)",
        "Mensaje devuelto",
    ):
        assert dl.looks_like_bounce("postino@servizio.example", None, subject), subject

    # Replies and forwards of bounces in Italian (R:, I:, RIF:) and Spanish (RV:) are not bounces.
    for subject in (
        "R: Non recapitabile: Riunione", "I: Non recapitabile: Riunione", "RIF: Undeliverable: Meeting",
        "RV: No se pudo entregar: Propuesta",
    ):
        assert not dl.looks_like_bounce("giulia@posta.example", "Giulia Rossi", subject), subject

    # Ordinary Italian/Spanish subjects starting with R/I are not mistaken for reply prefixes.
    for subject in ("Riunione: programma", "Informazioni: orari", "Reunión: lunes"):
        assert not lexicon.compile(dl.REPLY_PREFIX, lexicon.langs("archive"), re.I).match(subject), subject


def test_italian_and_spanish_failure_kind_and_false_positive_safety():
    assert dl.failure_kind("error de entrega: usuario desconocido") == "hard"
    assert dl.failure_kind("Utente sconosciuto") == "hard"
    assert dl.failure_kind("La casella di posta è piena") == "full"
    assert dl.failure_kind("El buzón está lleno") == "full"
    assert dl.failure_kind("Impossibile recapitare il messaggio: errore temporaneo, riprova più tardi") == "soft"
    assert dl.failure_kind("No se pudo entregar el mensaje: error temporal, inténtelo de nuevo") == "soft"
    assert dl.failure_kind("Impossibile recapitare il messaggio") == "hard"
    assert dl.failure_kind("No se pudo entregar el mensaje") == "hard"

    # Non-bounce sentences in IT/ES must not trigger failure_kind.
    for normal in (
        "Grazie per il messaggio di ieri",
        "La casella postale in centro",
        "Gracias por el correo de ayer",
        "La cuota mensual del gimnasio",
    ):
        assert dl.failure_kind(normal) is None, normal

    # Italian-only archive: bare "quota" (English's bounce.full) does not misfire on "quota di iscrizione".
    settings.save({"data_languages": ["it"]})
    assert dl.failure_kind("Quota di iscrizione: 50 euro") is None
    assert dl.failure_kind("Quota della casella superata") == "full"


def test_disabling_it_and_es_turns_off_their_mail_and_bounce_rules():
    settings.save({"data_languages": ["pt", "en"]})
    assert "Scarica Outlook per Android" in text.strip_quotes("Ciao\n\nScarica Outlook per Android")
    assert "Enviado el:" in text.strip_quotes("Hola\n\nDe: Ana\nEnviado el: lunes\nPara: Beto")
    assert "Inizio messaggio inoltrato:" in text.strip_quotes("Vedi\n\nInizio messaggio inoltrato:\nDa: A")
    assert "Inicio del mensaje reenviado:" in text.strip_quotes("Mira\n\nInicio del mensaje reenviado:\nDe: A")
    assert dl.failure_kind("error de entrega: usuario desconocido") is None
    assert dl.failure_kind("Utente sconosciuto") is None
    assert not lexicon.compile(dl.REPLY_PREFIX, lexicon.langs("archive"), re.I).match("R: Non recapitabile")
    assert not identity.is_machine("nonrispondere@banca.example")
    assert identity.label_kind("Posta indesiderata") is None
    assert identity.label_kind("Correo no deseado") is None
    # Portuguese and English continue working identically.
    assert text.strip_quotes("Oi\n\nObter o Outlook para Android") == "Oi"
    assert dl.failure_kind("Conta de usuário inexistente") == "hard"


# --- recutting messages.body_new when data_languages changes ----------------------------------

class _InlinePool:
    def __init__(self, workers, initializer, initargs):
        initializer(*initargs)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if ingest._mm is not None:   # the worker processes end and let go of the mailbox
            ingest._mm.close()
            ingest._mm = None
        return False

    def imap(self, func, tasks):
        for task in tasks:
            yield func(task)


def test_changing_data_languages_recuts_body_new_without_mbox(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    monkeypatch.setattr(ingest, "MBOX", tmp_path / "all-mail.mbox")
    monkeypatch.setattr(ingest.mp, "Pool", _InlinePool)

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"me": ["owner@mail.example"], "data_languages": ["pt", "en"]}))
    monkeypatch.setattr(identity, "CONFIG", cfg)
    monkeypatch.setattr("contacts.paths.CONFIG", cfg)
    settings.reset_cache()

    mbox_bytes = (
        b"From 1638457295838578591@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-Gmail-Labels: Inbox\nDate: Mon, 05 Mar 2018 10:30:00 +0100\n"
        b"From: Ana <ana@mail.example>\nTo: owner@mail.example\nSubject: pt\n\n"
        b"Oi!\n\nEm 3 de mar de 2018, Owner escreveu:\n> antigo\n\n"
        b"From 1638457295838578592@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-Gmail-Labels: Posta in arrivo\nDate: Mon, 05 Mar 2018 11:30:00 +0100\n"
        b"From: Giulia <giulia@posta.example>\nTo: owner@mail.example\nSubject: it\n\n"
        b"Grazie!\n\nScarica Outlook per Android\n\n"
        b"From 1638457295838578593@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-Gmail-Labels: Recibidos\nDate: Mon, 05 Mar 2018 12:30:00 +0100\n"
        b"From: Carlos <carlos@correo.example>\nTo: owner@mail.example\nSubject: es\n\n"
        b"Perfecto.\n\nDe: Owner <owner@mail.example>\nEnviado el: lunes, 5 de marzo de 2018\nPara: Carlos\n"
    )
    (tmp_path / "all-mail.mbox").write_bytes(mbox_bytes)
    ingest.ingest(workers=1)
    (tmp_path / "all-mail.mbox").unlink()   # mbox is gone: recutting uses stored `messages.body`

    con = sqlite3.connect(db.DB)
    try:
        assert db.get_meta(con, "body_new_langs") == "pt,en,fr,de"
        assert not ingest.body_new_stale(con)
        before = dict(con.execute("SELECT subject, body_new FROM messages"))
        assert before["pt"] == "Oi!"
        assert "Scarica Outlook per Android" in before["it"]
        assert "Enviado el:" in before["es"]
    finally:
        con.close()

    # Enable Italian and Spanish: `identify()` detects stale `body_new_langs` and recuts in place.
    settings.save({"data_languages": ["pt", "en", "it", "es"]})
    con = sqlite3.connect(db.DB)
    try:
        assert ingest.body_new_stale(con)
    finally:
        con.close()

    identity.identify()

    con = sqlite3.connect(db.DB)
    try:
        assert db.get_meta(con, "body_new_langs") == "pt,en,it,es,fr,de"
        assert not ingest.body_new_stale(con)
        after = dict(con.execute("SELECT subject, body_new FROM messages"))
        assert after == {"pt": "Oi!", "it": "Grazie!", "es": "Perfecto."}
        assert ingest.recut_bodies(con) == 0   # second call is a no-op
        # Label kinds were also refreshed under the new archive languages.
        kinds = dict(con.execute("SELECT label, kind FROM label_kinds"))
        assert kinds["Posta in arrivo"] == "inbox" and kinds["Recibidos"] == "inbox"
        # `force=True` re-cuts even when `body_new_langs` already matches.
        con.execute("UPDATE messages SET body_new = body WHERE subject = 'it'")
        con.commit()
        assert ingest.recut_bodies(con) == 0
        assert ingest.recut_bodies(con, force=True) == 1
        assert con.execute("SELECT body_new FROM messages WHERE subject = 'it'").fetchone() == ("Grazie!",)
    finally:
        con.close()

    # Empty database without `messages`: no-op.
    empty = sqlite3.connect(":memory:")
    assert not ingest.body_new_stale(empty) and ingest.recut_bodies(empty) == 0
    empty.close()


def test_raw_italian_and_spanish_bounce_messages_and_own_text():
    raw_it = (
        b"From: MAILER-DAEMON@posta.example\n"
        b"To: owner@posta.example\n"
        b"X-Failed-Recipients: marco.vecchio@posta.example\n"
        b"Subject: Messaggio non recapitato\n"
        b"Content-Type: text/plain; charset=UTF-8\n\n"
        + GMAIL_IT_FULL.replace("paolo.pieno@posta.example", "marco.vecchio@posta.example").encode("utf-8")
    )
    assert dl.read_notice(raw_it) == {"marco.vecchio@posta.example": ("full", "")}

    raw_es = (
        b"From: MAILER-DAEMON@correo.example\n"
        b"To: owner@correo.example\n"
        b"Subject: No se pudo entregar: Propuesta\n"
        b"Content-Type: text/plain; charset=UTF-8\n\n"
        + EXCHANGE_ES_HARD.encode("utf-8")
    )
    assert dl.read_notice(raw_es) == {"laura.baja@empresa.example": ("hard", "")}

    # `own_text` keeps the sender's signature phone and drops quoted signatures in IT and ES.
    it_body = (
        "A domani!\nGiulia\n+39 347 111 2222\n\n"
        "Inizio messaggio inoltrato:\n\nDa: Marco <marco@posta.example>\nTel +39 347 999 8888"
    )
    assert "111 2222" in people.own_text(it_body) and "999 8888" not in people.own_text(it_body)

    es_body = (
        "¡Hasta mañana!\nCarlos\n+34 611 222 333\n\n"
        "De: Ana <ana@correo.example>\nEnviado el: lunes, 3 de marzo de 2014 10:22\nPara: Carlos\nTel +34 699 888 777"
    )
    assert "222 333" in people.own_text(es_body) and "888 777" not in people.own_text(es_body)
