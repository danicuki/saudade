"""Italian. Started: what the rules already read in Italian, plus the owner's own words and
dates (read only when the owner writes Italian). Fronts D1 (mail) and D2 (people and kin)
complete it from real samples of each vendor's text (docs/I18N.md)."""

from . import Note

TABLES = {
    # --- mail (text.py, people.py, identity.py)
    "mail.quote.attribution": [
        r"Il\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bha scritto:",
        r"In data\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bha scritto:",
        r"Inizio messaggio inoltrato:",
    ],
    "mail.quote.separator": [r"Messaggio [Oo]riginale", r"Messaggio [Ii]noltrato"],
    "mail.outlook.from": ["Da"],
    "mail.outlook.to": ["A", "CC"],
    "mail.outlook.sent": ["Inviato il", "Inviato", "Data"],
    "mail.footer": [
        r"Inviato da", r"Inviato con Proton ?Mail", r"Scarica Outlook per", r"Ottieni Outlook per",
    ],
    "mail.reply_prefix": ["r", "i", "rif"],
    "mail.labels": {
        **dict.fromkeys(("posta inviata", "inviati", "inviata", "messaggi inviati", "email inviate", "e-mail inviate"), "sent"),
        **dict.fromkeys(("bozze", "bozza"), "draft"),
        **dict.fromkeys(("spam", "posta indesiderata"), "spam"),
        **dict.fromkeys(("cestino", "posta eliminata"), "trash"),
        "chat": "chat",
        **dict.fromkeys(("posta in arrivo", "in arrivo"), "inbox"),
    },
    "mail.machine_local": [r"non[-_]?rispondere", r"nessuna[-_]?risposta", r"notifiche", r"notifica", r"avvisi"],
    "mail.list_local": [
        "tutti", "tutte", "gruppo", "gruppi", "docenti", "studenti", "membri", "squadra",
        "direzione", "comunita", "generale", "lista", "liste", r"lista[a-z]*",
    ],
    # --- bounces (deliverability.py)
    "bounce.subject": [
        r"non recapitabile", r"impossibile (?:recapitare|consegnare)", r"mancat[oa] (?:recapito|consegna)",
        r"stato del recapito", r"messaggio non (?:recapitato|consegnato)",
        r"(?:recapito|consegna) non (?:[èe]'?\s+)?riuscit[oa]", r"errore di (?:recapito|consegna)",
    ],
    "bounce.full": [
        r"(?:casella|cassetta)(?: di posta| postale)?[^.\n]{0,35}(?:piena|esaurita)",
        r"spazio (?:di archiviazione )?(?:insufficiente|esaurito)",
        r"quota[^.\n]{0,35}(?:superata|esaurita|piena)",
        r"(?:superat[oa]|esaurit[oa])[^.\n]{0,15}quota",
    ],
    "bounce.hard": [
        r"(?:utente|destinatario|indirizzo|casella|cassetta postale|account|dominio)[^.\n]{0,45}"
        r"(?:sconosciut[oa]|inesistente|non esiste|non valid[oa]|non (?:[èe]'?\s+)?(?:stat[oa]\s+)?trovat[oa]|"
        r"disattivat[oa]|disabilitat[oa]|chius[oa]|cancellat[oa]|eliminat[oa]|non pi[uù] attiv[oa])",
    ],
    "bounce.soft": [
        r"temporane[oa]", r"recapito incompleto", r"ritard(?:o|at[oa])", r"riprov(?:a|er[àa])",
        r"tentativi di recapito", r"messaggio (?:bloccato|rifiutato)",
        r"(?:bloccato|rifiutato) (?:come|per) spam", r"criteri di sicurezza",
        r"connessione rifiutata", r"tempo scaduto", r"messaggio troppo grande", r"dimensione massima",
    ],
    "bounce.permanent": [
        r"impossibile (?:recapitare|consegnare)",
        r"non (?:[èe]'?\s+)?stato (?:possibile )?(?:recapitare|recapitato|consegnare|consegnato)",
        r"non recapitabile", r"errore permanente",
        r"(?:casella|cassetta postale) non disponibile", r"(?:recapito|consegna) non (?:[èe]'?\s+)?riuscit[oa]",
    ],
    "bounce.copy_starts": [
        r"-{2,}\s*messaggio (?:originale|inoltrato)",
        r"intestazioni (?:del messaggio )?original[ei]",
        r"di seguito [^.\n]{0,35}copia del messaggio",
        r"copia del messaggio(?: originale)?",
        r"^messaggio originale\s*:?",
    ],
    # --- names
    "names.particles": [
        "di", "de", "del", "della", "dello", "dell", "degli", "dei", "delle",
        "da", "dal", "dalla", "dallo", "dall", "dagli", "dalle", "la",
    ],
    "names.titles": ["dr", "prof", "dott", "dottssa", "profssa", "ssa", "ing", "avv", "arch", "sig", "sigra", "geom", "rag"],
    "names.suffix": {"jr": "m", "junior": "m"},
    "gender.title": {
        "dottssa": "f", "profssa": "f", "sigra": "f", "signora": "f", "gentma": "f",
        "signor": "m", "egregio": "m", "gentmo": "m",
    },
    "gender.greeting": {
        "cara": "f", "caro": "m", "carissima": "f", "carissimo": "m",
        "gentilissima": "f", "gentilissimo": "m", "egregio": "m",
        "gentile sigra": "f", "gentile signora": "f", "gentile dottssa": "f", "gentile profssa": "f",
        "gentile signor": "m", "sigra": "f", "dottssa": "f", "profssa": "f",
    },
    "gender.self": {
        "sono contenta": ("f", "strong"), "sono contento": ("m", "strong"),
        "sono pronta": ("f", "strong"), "sono pronto": ("m", "strong"),
        "sono stanca": ("f", "strong"), "sono stanco": ("m", "strong"),
        "sono interessata": ("f", "strong"), "sono interessato": ("m", "strong"),
        "sono riuscita": ("f", "strong"), "sono riuscito": ("m", "strong"),
        "sono arrivata": ("f", "strong"), "sono arrivato": ("m", "strong"),
        "sono tornata": ("f", "strong"), "sono tornato": ("m", "strong"),
        "io stessa": ("f", "strong"), "io stesso": ("m", "strong"),
    },
    # --- kinship and couples (accent-free, lowercase)
    "group.family_title": [
        r"famiglia", r"famiglie", r"parenti", r"cugini", r"cugine", r"zii\b", r"zie\b",
        r"fratelli", r"sorelle", r"nipoti", r"nonni", r"cognati",
    ],
    "group.household_title": [r"casa\b", r"coppia\b"],
    "kin.card": {
        **dict.fromkeys(("moglie", "marito", "fidanzato", "fidanzata"), "conjuge"),
        "compagno": Note("conjuge", owner_only=True, why="also classmate or teammate in Italian"),
        "compagna": Note("conjuge", owner_only=True, why="also classmate or teammate in Italian"),
        "madre": Note("mae", not_in=("pt",), why="a nun in Portuguese"),
        "mamma": "mae",
        "padre": Note("pai", not_in=("pt",), why="a priest in Portuguese"),
        "papa": Note("pai", not_in=("pt",), why="the Pope in Portuguese"),
        "babbo": "pai",
        "fratello": "irmao", "sorella": "irma",
        "figlio": "filho", "figlia": "filha",
        "nonno": "avo", "nonna": "avo_f",
        "zio": "tio", "zia": "tia",
        "cugino": "primo", "cugina": "prima",
        "suocero": "sogro", "suocera": "sogra",
        "cognato": "cunhado", "cognata": "cunhada",
        "genero": Note("genro", not_in=("pt", "es"), why="'gender' or 'genre' in Portuguese and Spanish"),
        "nuora": "nora",
        "nipote": Note("familia", why="ambiguous in Italian: grandchild or nephew/niece"),
        "patrigno": "padrasto", "matrigna": "madrasta",
        "figliastro": "enteado", "figliastra": "enteada",
        **dict.fromkeys(("collega", "socio", "socia", "segretaria", "segretario", "assistente"), "colega"),
        **dict.fromkeys(("amico", "amica"), "amigos"),
    },
    "kin.connector": ["di", "del", "della", "dello", "dell", "dei", "degli", "delle"],
    "kin.owner": {
        "mamma": ("genitor", "f"),
        "madre": Note(("genitor", "f"), not_in=("pt",), alone=True,
                      why="a nun in Portuguese, and a religious title before a name"),
        "babbo": ("genitor", "m"),
        "papa": Note(("genitor", "m"), not_in=("pt",), alone=True,
                     why="the Pope in Portuguese, and followed by a name in Italian"),
        "padre": Note(("genitor", "m"), not_in=("pt",), alone=True,
                      why="a priest in Portuguese, and a religious title before a name"),
        "sorella": ("irmao", "f"), "fratello": ("irmao", "m"), "figlio": ("filho", "m"), "figlia": ("filho", "f"),
        "nonna": ("avo", "f"), "nonno": ("avo", "m"), "zia": ("tio", "f"), "zio": ("tio", "m"),
        "cugina": ("primo", "f"), "cugino": ("primo", "m"), "suocera": ("sogro", "f"), "suocero": ("sogro", "m"),
        "nuora": ("genro", "f"),
        "genero": Note(("genro", "m"), not_in=("pt", "es"), why="'gender' or 'genre' in Portuguese and Spanish"),
        "cognata": ("cunhado", "f"), "cognato": ("cunhado", "m"),
        "moglie": ("conjuge", "f"), "marito": ("conjuge", "m"),
        "compagna": Note(("conjuge", "f"), owner_only=True, why="also classmate or teammate in Italian"),
        "compagno": Note(("conjuge", "m"), owner_only=True, why="also classmate or teammate in Italian"),
        "nipote": Note(("parente", None), why="ambiguous in Italian: grandchild or nephew/niece"),
        "matrigna": ("padrasto", "f"), "patrigno": ("padrasto", "m"),
        "figliastra": ("enteado", "f"), "figliastro": ("enteado", "m"),
    },
    "kin.owner_possessive": ["mio", "mia", "miei", "mie"],
    # --- organisations
    "org.business": [
        "s.r.l", "srl", "s.r.l.s", "srls", "s.p.a", "spa", "s.n.c", "snc", "s.a.s", "onlus",
        "azienda", "impresa", "societa", "società", "fondazione", "associazione", "studio", "gruppo",
        "banca", "clinica", "ospedale", "farmacia", "laboratorio", "scuola", "universita", "università", "istituto",
        "ristorante", "pizzeria", "panificio", "negozio", "albergo", "agenzia", "editore", "consulenza",
        "immobiliare", "assicurazioni", "trasporti", "viaggi", "turismo", "servizi", "soluzioni", "tecnologia",
        "officina", "assistenza", "supporto", "vendite", "prenotazioni", "ufficiale",
    ],
    "org.desk_local": [
        "assistenza", "supporto", "info", "contatti", "contatto", "vendite", "commerciale", "amministrazione",
        "fatturazione", "contabilita", "contabilità", "prenotazioni", "prenotazione", "ufficio", "ufficiostampa",
        "ufficio_stampa", "segreteria", "servizio", "servizioclienti", "servizio_clienti", "risorseumane",
        "risorse_umane", "acquisti", "ordini", "stampa", "notifiche", "avvisi", "ciao",
    ],
    "org.not_an_org": [
        "libero professionista", "libera professionista", "autonomo", "autonoma", "indipendente",
        "pensionato", "pensionata", "studente", "studentessa", "casa", "consulente", "privato",
        "disoccupato", "disoccupata",
    ],
    # --- cues for the model (evidence.py): accent-free, lowercase
    "cues.familia": [
        "mamma", Note("papa", not_in=("pt",), why="the Pope in Portuguese"),
        "fratello", "sorella", "figlio", "zio", "zia", r"cugin[oa]",
    ],
    "cues.romance": ["ti amo", "amore mio"],
    # --- telling languages apart
    "detect.words": """che sono grazie anche questo questa questi quello quella della delle dello degli nella nelle
             nello ciao molto molta hai perché perche cosa bene ancora però tutto tutti gli nel di ci ho abbiamo
             siamo essere stato stata fatto allora adesso domani oggi stasera presto ieri buon buona buongiorno
             buonasera settimana tuo tua tuoi mio miei nostro nostra vostro voi noi loro sto sta fare qualcosa
             niente mai già piace alla allo agli sul sulla dove perfetto bello bella scusa prego vediamo
             sentiamo prossima prossimo mille è""",
    "detect.short": "che sono grazie anche questo questa della ciao molto hai perché cosa bene ancora però tutto "
                    "gli nel",
    # --- dates (accent-free, lowercase)
    "dates.months": {
        "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6, "luglio": 7, "agosto": 8,
        "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12, "gen": 1, "feb": 2, "mar": 3, "apr": 4,
        "mag": 5, "giu": 6, "lug": 7, "ago": 8, "set": 9, "ott": 10, "nov": 11, "dic": 12,
    },
    "question.framing": """
        cosa che come quale quali quanto nel nella negli nello del della degli dello dei dal dalla dagli
        di da in su tra fra con per mio mia miei mie nostro nostra nostri nostre sono stato stata stati erano era
        ho abbiamo cambiato cambiata cambiamento evoluto evoluzione rapporto relazione amicizia storia riassunto
        panorama vita tempo anni anno successo accaduto fatto fatti importante importanti principale principali
        momento momenti tutto migliore migliori peggiore raccontami
        facendo stavo com soprattutto segnato""",
    "note.negation": [
        "non",
        Note("no", not_in=("pt",), why="'in the' (em + o) in Portuguese"),
        Note("mai", not_in=("pt",), why="May abbreviation in Portuguese"),
        "nessuno", "nessuna", "nessun", "niente", "nulla", "neanche", "nemmeno", "neppure",
    ],
    # --- a local model's yes or no
    "model.yes": ["sì", "si"],
    "model.no": ["no"],
}
