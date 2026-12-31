"""English. See the package docstring for the keys and how they are read."""

from . import Note

_TITLE = "followed by a name, a religious title"
_SLANG = "followed by a name, a friend's nickname"


def _alone(code, why):
    """A word that names the owner's relative in an agenda entry only on its own."""
    return Note(code, alone=True, why=why)


TABLES = {
    # --- mail (text.py, people.py, identity.py)
    "mail.quote.attribution": [r"On\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bwrote:"],
    "mail.quote.separator": [r"Original Message", r"Forwarded message"],
    "mail.outlook.from": ["From"],
    "mail.outlook.to": ["To"],
    "mail.outlook.sent": ["Sent", "Date"],
    "mail.footer": [
        r"Sent from my", r"Sent from Yahoo", r"Sent from Mail for Windows", r"Sent from Outlook", r"Sent from Mail\b",
        r"Sent with Proton Mail", r"Get Outlook for",
    ],
    "mail.reply_prefix": ["fw", "fwd"],
    "mail.labels": {
        **dict.fromkeys(("sent", "sent mail"), "sent"),
        **dict.fromkeys(("drafts", "draft"), "draft"),
        **dict.fromkeys(("spam", "junk"), "spam"),
        **dict.fromkeys(("trash", "bin"), "trash"),
        **dict.fromkeys(("chat", "chats"), "chat"),
        "inbox": "inbox",
    },
    "mail.machine_local": [
        r"no[-_]?reply", r"not?[-_]?reply", r"do[-_]?not[-_]?reply", r"donotreply", r"bounces?", r"notifications?", r"notify",
        r"newsletters?", r"mailer", r"alerts?", r"automated", r"unsubscribe", r"robot", r"bot",
    ],
    "mail.list_local": ["list", "lists", "group", "groups", "all", "staff", "team", "board", "users", "members",
                        "forum", "announce", "discuss"],
    # --- bounces (deliverability.py)
    "bounce.subject": [
        r"delivery status notification", r"undeliver", r"non-?deliver", r"returned mail", r"returning message",
        r"delivery fail", r"fail(ed|ure) delivery", r"failure notice", r"could ?n[o']t be delivered",
        r"not (been )?delivered", r"returned to sender", r"mail system error", r"delivery problem", r"delayed mail",
        r"delivery delayed", r"could not send message",
    ],
    "bounce.full": [
        r"quota", r"mailbox (is )?full", r"over ?quota", r"insufficient (disk |storage )?space", r"out of storage",
        r"storage (space|limit)",
    ],
    "bounce.hard": [
        r"user unknown", r"unknown (user|local.?part|recipient|address|mailbox|alias)",
        r"no such (user|mailbox|recipient|address|account|person)", r"does ?n[o']t exist", r"not exist",
        r"invalid (recipient|address|mailbox|user|account)", r"recipient (address )?rejected", r"address rejected",
        r"mailbox (is )?(not found|disabled|inactive|unknown)",
        r"account (has been |is |was )?(disabled|deactivated|closed|suspended|inactive|expired|deleted|blocked)",
        r"no mailbox", r"could ?n[o']t be found", r"could not be found", r"(user|recipient|account|address) not found",
        r"unrouteable", r"unroutable", r"host or domain name not found", r"domain (not found|does not exist)",
        r"not listed in", r"addressee unknown", r"no longer (active|available|valid)",
    ],
    "bounce.soft": [
        r"delay", r"will (be )?retr", r"retrying", r"still (being )?tr", r"temporar", r"try again",
        r"not yet been delivered", r"timed? ?out", r"connection (refused|reset)", r"spam", r"blocked", r"blacklist",
        r"block ?list", r"policy", r"reputation", r"relay(ing)? (denied|not permitted)", r"too (big|large)",
        r"size limit",
    ],
    "bounce.permanent": [
        r"mailbox (is )?unavailable", r"permanent", r"fatal", r"could ?n[o']t be delivered", r"was ?n[o']t delivered",
        r"failed",
    ],
    "bounce.copy_starts": [
        r"-{2,}\s*(original message|forwarded message)", r"original message follows",
        r"-+\s*(unsent message|message header|returned message|undelivered message)s?\b",
        r"below this line is a copy", r"this is a copy of the message", r"copy of (the|your) (original )?message",
        r"original message headers",
    ],
    # --- names (accent-free, lowercase)
    "names.titles": ["dr", "prof", "mr", "mrs", "ms"],
    "names.suffix": {"junior": "m", "jr": "m"},
    "gender.title": {"mr": "m", "mrs": "f", "ms": "f", "miss": "f", "sir": "m", "madam": "f", "lady": "f", "lord": "m"},
    "gender.greeting": {
        "dear mr": "m", "dear mrs": "f", "dear ms": "f", "dear miss": "f", "dear sir": "m", "dear madam": "f",
        "hello mr": "m", "hello mrs": "f", "hello ms": "f", "hi mr": "m", "hi mrs": "f", "hi ms": "f",
        "mr": "m", "mrs": "f", "ms": "f", "miss": "f",
    },
    "gender.self": {
        "i am a mother": ("f", "strong"), "i m a mom": ("f", "strong"), "i m a mother": ("f", "strong"),
        "as a woman": ("f", "strong"),
        "i am a father": ("m", "strong"), "i m a dad": ("m", "strong"), "i m a father": ("m", "strong"),
        "as a man": ("m", "strong"),
    },
    # --- kinship and couples
    "group.family_title": [r"family"],
    "kin.card": {"wife": "conjuge", "husband": "conjuge", "mother": "mae", "father": "pai", "son": "filho",
                 "daughter": "filha", "brother": "irmao", "sister": "irma", "friend": "amigos"},
    "kin.connector": ["of"],
    # The owner's own words for his relatives (agenda names, notes), read when his language is English.
    "kin.owner": {
        **dict.fromkeys(("mom", "mum", "mommy", "mummy"), ("genitor", "f")),
        "mother": _alone(("genitor", "f"), _TITLE),
        **dict.fromkeys(("dad", "daddy"), ("genitor", "m")),
        "father": _alone(("genitor", "m"), _TITLE),
        "sister": _alone(("irmao", "f"), _TITLE), "sis": _alone(("irmao", "f"), _SLANG),
        "brother": _alone(("irmao", "m"), _TITLE), "bro": _alone(("irmao", "m"), _SLANG),
        "son": _alone(("filho", "m"), "followed by a name, a first name (Vietnamese)"), "daughter": ("filho", "f"),
        **dict.fromkeys(("grandma", "granny", "grandmother"), ("avo", "f")),
        **dict.fromkeys(("grandpa", "grandfather"), ("avo", "m")),
        "grandson": ("neto", "m"), "granddaughter": ("neto", "f"),
        **dict.fromkeys(("aunt", "auntie"), ("tio", "f")), "uncle": ("tio", "m"),
        "nephew": ("sobrinho", "m"), "niece": ("sobrinho", "f"), "cousin": ("primo", None),
        "mother in law": ("sogro", "f"), "father in law": ("sogro", "m"),
        "son in law": ("genro", "m"), "daughter in law": ("genro", "f"),
        "sister in law": ("cunhado", "f"), "brother in law": ("cunhado", "m"),
        "wife": ("conjuge", "f"), "husband": ("conjuge", "m"),
        **dict.fromkeys(("stepmother", "stepmom"), ("padrasto", "f")),
        **dict.fromkeys(("stepfather", "stepdad"), ("padrasto", "m")),
        "stepson": ("enteado", "m"), "stepdaughter": ("enteado", "f"),
    },
    "kin.owner_possessive": ["my"],
    # --- organisations
    "org.business": ["store", "shop", "inc", "llc", "ltd", "corp", "group", "hostel", "bank", "support", "sales",
                     "marketing", "newsletter", "official", "beauty", "spa", "motors", "solutions"],
    "org.desk_local": ["contact", "sales", "booking", "info", "hello", "support", "help", "admin", "marketing",
                       "noreply", "no-reply", "news", "newsletter", "store", "orders", "billing", "office", "faq",
                       "notifications", "alerts"],
    "org.not_an_org": ["self employed", "selfemployed", "freelance", "freelancer", "independent", "retired",
                       "student", "home", "consultant", "unemployed"],
    # --- cues for the model (evidence.py): accent-free, lowercase
    "cues.familia": ["mom", "dad", "mother", "father", "sister", "brother"],
    "cues.socio": ["equity", "cap table", "vesting", "cofounder", r"founders?"],
    "cues.romance": ["i love you"],
    "cues.academico": ["paper", "workshop", "phd", "advisor", "thesis"],
    "cues.colega_trabalho": ["deploy", "sprint", "release", "pull request", "commit", "roadmap", "backlog",
                             "kickoff", "standup", "daily", "planning"],
    "sensitive.romance": ["breakup", "divorce"],
    "sensitive.money_hr": ["fired", "layoff", "severance", "debt", "overdue", "invoice"],
    "sensitive.health_grief": ["chemotherapy", "surgery", "hospitalized", "depression", "grief", "passed away",
                               "condolences"],
    # --- telling languages apart
    "detect.words": """the and you that with for this have are thanks thank what will just your from but not about would
             can could should is it it's of i'm i've i'll i'd don't didn't can't won't we our they their there
             them been were has had which when how all if any some please let know think like good great hope
             sorry sure see get got really much well also more here only why who hi hey dear regards cheers
             hello my to at be by or""",
    "detect.short": "the and you that with for this have are thanks what will just your from but not about would can",
    # --- the owner's questions (memoria.py): accent-free, lowercase
    "dates.months": {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
        "september": 9, "october": 10, "november": 11, "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4,
        "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    },
    "question.not_names": """
        the what when who whom which how many much did do does i my me with about since last first ever year
        where why is are was were has have tell show list give find anyone someone everyone nobody
        january february march april may june july august september october november december""",
    "question.subject_verbs": """
        did does practiced practised practice practise practices practises attended mentioned mention mentions""",
    "question.mention_verbs": """
        did done do does doing practiced practised practice practise attended attend went go mentioned mention talked talk
        wrote write about with me ever already have has who people persons person of in on the that which these
        those list my mine i you""",
    "question.framing": """
        change changed changes changing evolve evolved evolution transform transformed relationship relationships
        friendship history story summary summarize summarise overview panorama trajectory phase phases
        happened happen mostly main highlight highlights important notable significant memorable
        life time years year overall general everything done over like best worst moment moments our
        mostly mainly about doing going up basically marked between""",
    "note.negation": [
        Note("no", not_in=("pt",), why="'in the' (em + o) in Portuguese"),
        "not", "never", "none", "nobody", "nothing", "neither", "nor", "cannot",
        "can't", "won't", "don't", "doesn't", "didn't", "isn't", "aren't", "wasn't", "weren't",
        "haven't", "hasn't", "hadn't", "wouldn't", "couldn't", "shouldn't",
    ],
    "search.stopwords": """
        the an of to in on at for and or not was were is are be been have has had he she they them their you your we our
        it its this that these those said told wrote tell talk talked mention mentioned did ever any some something
        someone""",
    # --- a local model's yes or no
    "model.yes": ["yes*", "y"],
    "model.no": ["no*"],
}
