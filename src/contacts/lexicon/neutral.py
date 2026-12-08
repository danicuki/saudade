"""Entries of no language, read whatever the languages: dates, status codes, program names,
signs. See the package docstring for the keys."""

TABLES = {
    # A quote header made of a date and an address: "2019-03-04 10:22 GMT-03:00 Ana <ana@...>:".
    "mail.quote.attribution": [r"\d{4}[/-]\d{1,2}[/-]\d{1,2}[^\n]{0,200}<[^\n<>]+@[^\n<>]+>:?"],
    "mail.outlook.to": ["Cc"],
    "mail.reply_prefix": ["re"],
    "mail.machine_local": [r"mailer[-_]daemon", r"postmaster", r"daemon", r"listserv", r"majordomo"],
    "mail.list_local": [r"[a-z0-9]+-l"],      # mailman's "curso-l"
    # Status codes (RFC 3463 enhanced codes, SMTP replies): the same in every language.
    "bounce.full": [r"\b[45]\.2\.2\b"],
    "bounce.hard": [r"\b5\.1\.\d+\b", r"\b5\.2\.1\b", r"\b5\.4\.4\b"],
    # 5.7.x: security or policy, about the message or the sender, not the mailbox.
    "bounce.soft": [r"\b4\.\d\.\d+\b", r"\b4[25]\d\b", r"\b5\.7\.\d+\b"],
    "bounce.permanent": [r"\b5[0-5]\d\b", r"\b5\.\d\.\d+\b"],
    "bounce.copy_starts": [r"^(received|return-path):"],
    "names.particles": ["van"],
    "names.numeral": ["ii", "iii"],
    "org.not_an_org": ["", "none", "na", "n a"],
    "question.not_names": "whatsapp signal telegram linkedin facebook twitter instagram messenger email mail gmail",
    "channel.words": {
        **dict.fromkeys(("email", "emails", "mail", "gmail"), "email"), "whatsapp": "whatsapp", "signal": "signal",
        "telegram": "telegram", "linkedin": "linkedin", "facebook": "facebook", "messenger": "facebook",
        **dict.fromkeys(("twitter", "tweet", "dm"), "twitter"),
    },
}
