"""German: only the entries the rules already read. Not a data language yet (no setting): read
with every archive (lexicon.EXTRA)."""

TABLES = {
    "mail.reply_prefix": ["aw", "wg"],
    "bounce.subject": [r"unzustellbar"],
    "names.particles": ["von", "der"],
    "org.business": ["gmbh"],
    "detect.words": """und nicht ich sie mit danke ist für auch wir aber hallo gut der eine sind den dem zu von auf ein
             einen einem noch schon wie bin habe haben hast wird werden kann können uns euch dich mich mir dir
             bitte viele vielen grüße gruß liebe lieber herzliche jetzt heute morgen nur oder wenn dass weil
             über nach bei aus sehr""",
    "detect.short": "und nicht ich sie mit danke ist für auch wir aber hallo gut der eine sind",
    "model.yes": ["ja"],
    "model.no": ["nein"],
}
