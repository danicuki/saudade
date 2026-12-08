"""French: only the entries the rules already read. Not a data language yet (no setting): read
with every archive (lexicon.EXTRA)."""

TABLES = {
    "mail.quote.attribution": [r"Le\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\ba écrit ?:"],
    "mail.reply_prefix": ["tr"],
    "bounce.subject": [r"non remis"],
    "names.particles": ["du", "la", "le", "de"],
    "detect.words": """vous merci avec pour les une pas je suis bonjour très aussi c'est nous dans est et sont avez
             avoir être elle oui votre cette ces leur sur au aux tout tous toute beaucoup j'ai n'est qu'il d'un
             ça rien toujours fait peux peut veux salut bisous cordialement où""",
    "detect.short": "vous merci avec pour les une pas je suis bonjour très aussi c'est nous dans est",
    "model.yes": ["oui"],
    "model.no": ["non"],
}
