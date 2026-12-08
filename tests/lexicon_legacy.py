"""The vocabulary tables as they were before the lexicon (src/contacts/lexicon/), copied verbatim
from each module, so tests/test_lexicon.py can prove the move changed nothing. Frozen: never edit
these to follow a later change of the lexicon; a deliberate change of behaviour gets its own test."""

import re

# --- text.py
TEXT_REPLY_HEADER = re.compile(
    r"^(?:"
    r"On\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bwrote:"
    r"|Em\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bescreveu:"
    r"|Il\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bha scritto:"
    r"|El\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bescribió:"
    r"|Le\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\ba écrit ?:"
    r"|\d{4}[/-]\d{1,2}[/-]\d{1,2}[^\n]{0,200}<[^\n<>]+@[^\n<>]+>:?"
    r"|-{2,} ?(?:Original Message|Mensagem [Oo]riginal|Messaggio originale|Mensaje original"
    r"|Forwarded message|Mensagem encaminhada|Messaggio inoltrato|Mensaje reenviado) ?-{2,}"
    r"|_{10,}\n(?:From|De|Da):"
    r"|(?:From|De|Da): [^\n]+\n(?:(?:To|Para|A|Cc): [^\n]+\n){0,3}?"
    r"(?:Sent|Date|Enviada em|Enviado em|Enviada|Data|Inviato|Fecha): "
    r")",
    re.M,
)
TEXT_FOOTER = re.compile(
    r"^(?:Sent from my|Sent from Yahoo|Sent from Mail for Windows|Sent from Outlook|Sent from Mail\b"
    r"|Sent with Proton Mail|Enviado do meu|Enviado de meu|Enviado desde mi|Inviato da|Enviado via"
    r"|Enviado do Email para Windows|Enviado do E-mail para Windows|Enviado do Outlook|Enviado com o Proton Mail"
    r"|Get Outlook for|Obter o Outlook)[^\n]*$",
    re.M | re.I,
)

# --- deliverability.py
DELIVERABILITY_BOUNCE_SUBJECT = re.compile(
    r"delivery status notification|undeliver|non-?deliver|returned mail|returning message|"
    r"delivery fail|fail(ed|ure) delivery|failure notice|could ?n[o']t be delivered|not (been )?delivered|"
    r"returned to sender|mail system error|delivery problem|delayed mail|delivery delayed|"
    r"could not send message|non remis|unzustellbar|non recapitabile|"
    r"n[aã]o (foi |p[oô]de ser )?entregue|falha (na|de) entrega|status de entrega|"
    r"retorno de mensagem|mensagem devolvida|error de entrega|no se puede entregar",
    re.I,
)
DELIVERABILITY_REPLY_PREFIX = re.compile(r"^\s*(re|fw|fwd|enc|res|tr|rv|aw|wg)\s*:", re.I)
DELIVERABILITY_FULL = re.compile(
    r"quota|mailbox (is )?full|over ?quota|insufficient (disk |storage )?space|out of storage|"
    r"storage (space|limit)|caixa (postal )?(est[aá] )?(cheia|lotada)|\b[45]\.2\.2\b",
    re.I,
)
DELIVERABILITY_HARD = re.compile(
    r"user unknown|unknown (user|local.?part|recipient|address|mailbox|alias)|"
    r"no such (user|mailbox|recipient|address|account|person)|does ?n[o']t exist|not exist|"
    r"invalid (recipient|address|mailbox|user|account)|recipient (address )?rejected|address rejected|"
    r"mailbox (is )?(not found|disabled|inactive|unknown)|"
    r"account (has been |is |was )?(disabled|deactivated|closed|suspended|inactive|expired|deleted|blocked)|"
    r"no mailbox|could ?n[o']t be found|could not be found|(user|recipient|account|address) not found|"
    r"unrouteable|unroutable|host or domain name not found|domain (not found|does not exist)|"
    r"not listed in|addressee unknown|no longer (active|available|valid)|"
    r"(conta|usu[aá]rio|endere[cç]o|caixa postal|destinat[aá]rio)[^.\n]{0,40}"
    r"(inexistente|n[aã]o existe|desconhecid|inv[aá]lid|desativad|cancelad|n[aã]o encontrad)|"
    r"\b5\.1\.\d+\b|\b5\.2\.1\b|\b5\.4\.4\b",
    re.I,
)
DELIVERABILITY_SOFT = re.compile(
    r"delay|will (be )?retr|retrying|still (being )?tr|temporar|try again|not yet been delivered|"
    r"timed? ?out|connection (refused|reset)|spam|blocked|blacklist|block ?list|policy|reputation|"
    r"relay(ing)? (denied|not permitted)|too (big|large)|size limit|\b4\.\d\.\d+\b|\b4[25]\d\b|"
    r"\b5\.7\.\d+\b",  # security or policy: about the message or the sender, not the mailbox
    re.I,
)
DELIVERABILITY_PERMANENT = re.compile(
    r"mailbox (is )?unavailable|"
    r"\b5[0-5]\d\b|\b5\.\d\.\d+\b|permanent|fatal|could ?n[o']t be delivered|was ?n[o']t delivered|"
    r"failed|n[aã]o (foi |p[oô]de ser )?entregue",
    re.I,
)
DELIVERABILITY_COPY_STARTS = re.compile(
    r"-{2,}\s*(original message|forwarded message)|original message follows|"
    r"-+\s*(unsent message|message header|returned message|undelivered message)s?\b|"
    r"below this line is a copy|this is a copy of the message|copy of (the|your) (original )?message|"
    r"original message headers|mensagem original|^(received|return-path):",
    re.I | re.M,
)

# --- identity.py
IDENTITY_LABEL_KINDS = {
    "sent": {"sent", "sent mail", "enviados", "enviado", "enviadas", "e-mails enviados",
             "mensagens enviadas", "posta inviata", "inviati", "inviata"},
    "draft": {"drafts", "draft", "rascunhos", "rascunho", "bozze", "bozza", "borradores"},
    "spam": {"spam", "lixo eletrônico", "lixo eletronico", "junk"},
    "trash": {"trash", "bin", "lixeira", "lixo", "cestino", "papelera"},
    "chat": {"chat", "chats", "bate-papo", "bate-papos"},
    "inbox": {"inbox", "caixa de entrada", "entrada", "posta in arrivo", "recibidos"},
}
IDENTITY_MACHINE_LOCAL = re.compile(
    r"(?:^|[._+-])(?:no-?reply|not?-?reply|do-?not-?reply|donotreply|nao-?responda|naoresponder"
    r"|noresponder|mailer-daemon|postmaster|bounces?|notifications?|notificacoes|notificacao|notify"
    r"|newsletters?|mailer|daemon|alerts?|alertas?|automated|unsubscribe|listserv|majordomo"
    r"|robot|bot)(?:$|[._+-])"
)

# --- people.py
PEOPLE_LIST_WORDS = re.compile(
    r"(^|[._-])(professores|docentes|alunos|alunas|todos|todas|lista|list|lists|grupo|grupos|group|groups|all|"
    r"staff|equipe|team|turma|socios|diretoria|board|users|membros|members|comunidade|forum|announce|"
    r"discuss|geral|lista[a-z]*|[a-z0-9]+-l)([._-]|\d|$)")

# --- resolve.py
RESOLVE_DROP = {"de", "da", "do", "das", "dos", "e", "di", "del", "della", "van", "von", "der", "du", "la", "le",
         "dr", "dra", "prof", "profa", "sr", "sra", "srta", "mr", "mrs", "ms", "eng"}
RESOLVE_SUFFIX = {"filho", "filha", "neto", "neta", "junior", "jr", "sobrinho", "segundo", "terceiro"}

# --- relations.py
RELATIONS_FAMILY_TITLE = re.compile(r"\b(famil|family|famiglia|parente|primos|primas|tios|irmaos|irmas|cla\b|sobrinh|"
                          r"netos|avos|casal|casa\b)", re.I)
RELATIONS_PARTICLES = {"de", "da", "do", "das", "dos", "e", "di", "del", "della", "van", "von", "der", "la", "le", "du",
             "junior", "jr", "filho", "neto", "sobrinho", "segundo", "terceiro", "ii", "iii"}
RELATIONS_CARD_WORDS = {
    **dict.fromkeys(("marido", "esposa", "esposo", "mulher", "namorada", "namorado", "noiva", "noivo", "companheira",
                     "companheiro", "wife", "husband", "moglie", "marito"), "conjuge"),
    # The card's person is <word> of the one named after it: "Ana (filha do Roberto)" -> Ana is filha.
    **{w: w for w in ("pai", "mae", "filho", "filha", "irmao", "irma", "tio", "tia", "primo", "prima", "sogro", "sogra",
                      "cunhado", "cunhada", "genro", "nora", "neto", "neta", "sobrinho", "sobrinha")},
    "avo": "avo_a", "mother": "mae", "father": "pai", "son": "filho", "daughter": "filha", "brother": "irmao",
    "sister": "irma", "madre": "mae", "padre": "pai", "fratello": "irmao", "sorella": "irma",
    **dict.fromkeys(("colega", "chefe", "socio", "socia", "secretaria", "assistente"), "colega"),
    **dict.fromkeys(("amigo", "amiga", "friend"), "amigos"),
}
RELATIONS_NOT_AN_ORG = {"", "self employed", "selfemployed", "freelance", "freelancer", "autonomo", "autonoma", "independent",
              "independente", "aposentado", "aposentada", "retired", "estudante", "student", "none", "na", "n a",
              "home", "casa", "consultor", "consultora", "consultant", "particular", "desempregado", "unemployed"}
RELATIONS_OWNER_KIN_WORDS = {
    "mae": ("genitor", "f"), "mamae": ("genitor", "f"), "mainha": ("genitor", "f"), "pai": ("genitor", "m"),
    "papai": ("genitor", "m"), "painho": ("genitor", "m"), "irma": ("irmao", "f"), "mana": ("irmao", "f"),
    "irmao": ("irmao", "m"), "mano": ("irmao", "m"), "filho": ("filho", "m"), "filha": ("filho", "f"),
    "vo": ("avo", None), "vovo": ("avo", None), "avo": ("avo", None), "neto": ("neto", "m"), "neta": ("neto", "f"),
    "tio": ("tio", "m"), "tia": ("tio", "f"), "titio": ("tio", "m"), "titia": ("tio", "f"),
    "sobrinho": ("sobrinho", "m"), "sobrinha": ("sobrinho", "f"), "primo": ("primo", "m"), "prima": ("primo", "f"),
    "sogro": ("sogro", "m"), "sogra": ("sogro", "f"), "genro": ("genro", "m"), "nora": ("genro", "f"),
    "cunhado": ("cunhado", "m"), "cunhada": ("cunhado", "f"), "esposa": ("conjuge", "f"), "esposo": ("conjuge", "m"),
    "marido": ("conjuge", "m"), "padrasto": ("padrasto", "m"), "madrasta": ("padrasto", "f"),
    "enteado": ("enteado", "m"), "enteada": ("enteado", "f"),
}

# --- roles_estimate.py
ROLES_ESTIMATE_FAMILY_TITLE = re.compile(r"\b(famil|family|famiglia|parente|primos|primas|tios|irmaos|irmas|cla\b|sobrinh|"
                          r"netos|avos)", re.I)

# --- orgs.py
ORGS_BUSINESS_WORDS = re.compile(
    r"\b(salao|salão|studio|estudio|estúdio|clinica|clínica|consultorio|consultório|restaurante|pizzaria|padaria|"
    r"cafe|café|loja|store|shop|boutique|ltda|eireli|s\.a\.|s/a|epp|inc|llc|ltd|gmbh|corp|group|grupo|holding|"
    r"escola|colegio|colégio|academia|faculdade|instituto|associacao|associação|fundacao|fundação|sindicato|"
    r"consultoria|assessoria|advocacia|advogados|contabilidade|imoveis|imóveis|imobiliaria|imobiliária|construtora|"
    r"hotel|pousada|hostel|farmacia|farmácia|drogaria|laboratorio|laboratório|hospital|editora|agencia|agência|"
    r"produtora|producoes|produções|eventos|turismo|viagens|transportes|seguros|corretora|banco|bank|"
    r"atendimento|suporte|support|vendas|sales|reservas|marketing|newsletter|oficial|official|"
    r"beauty|spa|petshop|motors|tecnologia|solutions|solucoes|soluções|servicos|serviços|"
    r"distribuidora|comercio|comércio|industria|indústria|importadora|exportadora)\b", re.I)
ORGS_GENERIC_LOCAL = re.compile(
    r"^(contato|contact|atendimento|sac|vendas|sales|comercial|reservas?|agendamentos?|booking|info|informacoes|"
    r"faleconosco|hello|hola|ola|oi|support|suporte|help|admin|financeiro|rh|marketing|noreply|no-reply|news|"
    r"newsletter|loja|store|pedidos|orders|cobranca|billing|secretaria|recepcao|recepção|office|escritorio|"
    r"ajuda|duvidas|faq|notificacoes|notifications|alertas|alerts)\b", re.I)

# --- evidence.py
EVIDENCE_CUES = {
    "familia": r"\b(mae|mamae|maezinha|pai|papai|paizinho|filh[oa]s?|filhao|irma|irmao|mana|mano|vo|vovo|avo|tio|tia|"
               r"prim[oa]s?|sobrinh[oa]|cunhad[oa]|sogr[oa]|netinh[oa]|mamma|papa|mom|dad|mother|father|sister|brother|"
               r"fratello|sorella|figlio|zio|zia|cugin[oa])\b",
    "socio": r"\b(soci[oa]s?|sociedade|contrato social|cotas?|quotas?|equity|cap table|vesting|aporte|investidor(es)?|"
             r"pro-?labore|dividendos|co-?fundador(a)?|cofounder|founders?|acordo de (socios|acionistas)|participacao societaria)\b",
    "romance": r"\b(te amo|meu amor|minha linda|meu lindo|namorad[oa]|namoro|namorando|apaixonad[oa]|paixao|casamento|"
               r"esposa|marido|noiv[oa]|nosso relacionamento|terminar(mos)?|ti amo|amore mio|i love you)\b",
    "academico": r"\b(orientador(a)?|orientand[oa]|tese|dissertacao|doutorado|mestrado|qualificacao|banca|defesa|paper|"
                 r"artigo|congresso|workshop|pos-?graduacao|professor(a)?|disciplina|pesquisa|phd|advisor|thesis)\b",
    "prestador": r"\b(honorarios?|orcamento|boleto|nota fiscal|recibo|consulta|aluguel|locacao|inquilino|caucao|"
                 r"mensalidade|treino|personal|sessao|procuracao|processo|escritura|cobranca|fatura)\b",
    "equipe": r"\b(salario|ferias|contratacao|demissao|holerite|estagio|estagiari[oa]|folha de pagamento|admissao|"
              r"secretaria|assistente|sua agenda|agendei|carteira assinada|clt|rescisao)\b",
    "colega_trabalho": r"\b(reuniao|deploy|sprint|release|pull request|commit|roadmap|backlog|cliente|entrega|prazo|"
                       r"apresentacao|kickoff|standup|daily|planning)\b",
}
EVIDENCE_SENSITIVE = {
    "romance": EVIDENCE_CUES["romance"] + r"|\b(separacao|divorcio|ex-namorad[oa]|ex-marido|ex-esposa|breakup|divorce)\b",
    "money_hr": (
        r"\b(honorarios?|boleto|cobranca|fatura|divida|emprestimo|inadimplen\w*|protesto|pensao|aluguel|caucao|"
        r"salario|holerite|demissao|demitid[oa]|demitir|rescisao|folha de pagamento|justa causa|processo trabalhista|"
        r"desempregad[oa]|fired|layoff|severance|debt|overdue|invoice)\b"
    ),
    "health_grief": (
        r"\b(hospital|internad[oa]|internacao|cirurgia|cancer|tumor|quimioterapia|diagnostico|biopsia|"
        r"consulta medica|exames? de sangue|pronto-?socorro|uti|depressao|ansiedade|psiquiatr\w*|psicolog\w*|"
        r"terapia|antidepressiv\w*|suicid\w*|luto|faleceu|falecimento|velorio|enterro|funeral|morreu|obito|"
        r"doenca|enfermidade|pesames|chemotherapy|surgery|hospitalized|depression|grief|passed away|condolences)\b"
    ),
}

# --- memoria.py
MEMORIA_CHANNEL_WORDS = {
    "email": ("email", "emails", "e mail", "e mails", "mail", "gmail"), "whatsapp": ("whatsapp", "zap", "wpp"),
    "signal": ("signal",), "telegram": ("telegram",), "linkedin": ("linkedin",),
    "facebook": ("facebook", "messenger"), "twitter": ("twitter", "tweet", "dm"),
}
MEMORIA_NOT_NAMES = set("""
o a os as um uma e eu me mim meu minha voce voces ele ela nos quando quem que qual quais quanto quanta quantos
quantas onde como por porque para pra com sem sobre desde depois antes ate em no na nos nas de da do das dos
foi era ja ainda mais menos ultima ultimo primeira primeiro vez vezes conversa conversas mensagem mensagens
devendo resposta respostas preciso lembra lembro diga mostre liste resuma resumo hoje ontem ano anos mes semana
lista listar mostra mostrar quero queria
alguem algum alguma existe houve tem teve sabe sei qualquer todos todas ninguem nunca sempre
the what when who whom which how many much did do does i my me with about since last first ever year
where why is are was were has have tell show list give find anyone someone everyone nobody
janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro
january february march april may june july august september october november december
whatsapp signal telegram linkedin facebook twitter instagram messenger email mail gmail zap
""".split())
MEMORIA_MONTHS = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
    "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12, "january": 1, "february": 2, "march": 3,
    "april": 4, "may": 5, "june": 6, "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12, "jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "mai": 5, "jun": 6, "jul": 7,
    "ago": 8, "aug": 8, "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12,
}
MEMORIA_STOPWORDS = MEMORIA_NOT_NAMES | set("""
um uns umas aquele aquela aquilo isso isto esse essa este esta estes estas esses essas seu sua seus suas lhe lhes
se nao sim ou mas tambem muito pouco algum alguma alguns algumas todo toda todos todas cada outro outra ser estar
ter tem tinha tive teve ha havia vai vou fui fomos estava estou sao somos disse disseram falou falei falamos contou
contei mandou mandei escreveu escrevi perguntou perguntei comentou mencionou indicou conversamos conversei
troquei trocamos trocaram dizer falar algo alguem coisa coisas sabe saber the an of to in on at for and or not was
were is are be been have has had he she they them their you your we our it its this that these those said told
wrote tell talk talked mention mentioned did ever any some something someone
""".split())

# --- languages.py
LANGUAGES_WORDS = {
    "pt": """não nao você voce vocês voces é isso isto também tambem obrigado obrigada obg então entao tudo
             muito muita muitos muitas estou estava vou abraço abraco abraços abracos abs beijo beijos bjs aqui
             agora ainda mas estão estao são sao foi foram com em os na nas pelo pela pelos pelas ao aos às nós
             minha minhas meu meus nossa nosso depois hoje amanhã amanha ontem fazer tem temos tenho já só pra
             né acho oi olá tá tô sim bom boa valeu tchau saudade saudades coisa coisas onde ele ela eles elas
             seu sua seus suas pode quero queria ficou um uma eu segue prezado prezada atenciosamente to""",
    "en": """the and you that with for this have are thanks thank what will just your from but not about would
             can could should is it it's of i'm i've i'll i'd don't didn't can't won't we our they their there
             them been were has had which when how all if any some please let know think like good great hope
             sorry sure see get got really much well also more here only why who hi hey dear regards cheers
             hello my to at be by or""",
    "it": """che sono grazie anche questo questa questi quello quella della delle dello degli nella nelle
             nello ciao molto molta hai perché perche cosa bene ancora però tutto tutti gli nel di ci ho abbiamo
             siamo essere stato stata fatto allora adesso domani oggi stasera presto ieri buon buona buongiorno
             buonasera settimana tuo tua tuoi mio miei nostro nostra vostro voi noi loro sto sta fare qualcosa
             niente mai già piace alla allo agli sul sulla dove perfetto bello bella scusa prego vediamo
             sentiamo prossima prossimo mille è""",
    "es": """usted ustedes gracias muy también tambien los las el hola eres tengo tienes tiene puedes puedo
             nosotros aquí ahora y yo qué cuando donde dónde hay estoy bueno buena buenos buenas hasta pues
             entonces ella ellos nuestro nuestra eso esto esa ese hacer saludos abrazo besos mucho muchas
             muchos quiero creo es""",
    "fr": """vous merci avec pour les une pas je suis bonjour très aussi c'est nous dans est et sont avez
             avoir être elle oui votre cette ces leur sur au aux tout tous toute beaucoup j'ai n'est qu'il d'un
             ça rien toujours fait peux peut veux salut bisous cordialement où""",
    "de": """und nicht ich sie mit danke ist für auch wir aber hallo gut der eine sind den dem zu von auf ein
             einen einem noch schon wie bin habe haben hast wird werden kann können uns euch dich mich mir dir
             bitte viele vielen grüße gruß liebe lieber herzliche jetzt heute morgen nur oder wenn dass weil
             über nach bei aus sehr""",
}

# --- campaigns.py
CAMPAIGNS_LANGUAGE_WORDS = {
    "pt": "você voce vocês não nao uma isso também tambem obrigado obrigada então entao tudo muito estou vou "
          "abraço abraços beijo beijos aqui agora ainda mas está estão são foi foram com em os dos pelo pela pelos "
          "pelas ao às é nós minha meu nossa nosso depois hoje fazer",
    "en": "the and you that with for this have are thanks what will just your from but not about would can",
    "it": "che sono grazie anche questo questa della ciao molto hai perché cosa bene ancora però tutto gli nel",
    "es": "usted gracias pero muy también los las el del hola eres tengo puedes nosotros aquí ahora",
    "fr": "vous merci avec pour les une pas je suis bonjour très aussi c'est nous dans est",
    "de": "und nicht ich sie mit danke ist für auch wir aber hallo gut der eine sind",
}

# --- circles.py
CIRCLES_NOT_AN_ORG = {"", "self employed", "selfemployed", "freelance", "freelancer", "autonomo", "autonoma", "independent",
              "independente", "aposentado", "aposentada", "retired", "estudante", "student", "none", "na", "n a",
              "home", "casa", "consultor", "consultora", "consultant", "particular", "desempregado", "unemployed"}

# relations._cards_naming's connectors, written inline
RELATIONS_CONNECTORS = ("do", "da", "de", "of", "del", "di", "dos", "das")

