"""Portuguese (Brazil and Portugal). See the package docstring for the keys and how they are read."""

from . import Note

TABLES = {
    # --- mail (text.py, people.py, identity.py)
    "mail.quote.attribution": [r"Em\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bescreveu:"],
    "mail.quote.separator": [r"Mensagem [Oo]riginal", r"Mensagem encaminhada"],
    "mail.outlook.from": ["De"],
    "mail.outlook.to": ["Para"],
    "mail.outlook.sent": ["Enviada em", "Enviado em", "Enviada", "Data"],
    "mail.footer": [
        r"Enviado do meu", r"Enviado de meu", r"Enviado via", r"Enviado do Email para Windows",
        r"Enviado do E-mail para Windows", r"Enviado do Outlook", r"Enviado com o Proton Mail", r"Obter o Outlook",
    ],
    "mail.reply_prefix": ["enc", "res"],
    "mail.labels": {
        **dict.fromkeys(("enviados", "enviado", "enviadas", "e-mails enviados", "mensagens enviadas"), "sent"),
        **dict.fromkeys(("rascunhos", "rascunho"), "draft"),
        **dict.fromkeys(("spam", "lixo eletrônico", "lixo eletronico"), "spam"),
        **dict.fromkeys(("lixeira", "lixo"), "trash"),
        **dict.fromkeys(("bate-papo", "bate-papos"), "chat"),
        **dict.fromkeys(("caixa de entrada", "entrada"), "inbox"),
    },
    "mail.machine_local": [r"nao[-_]?responda", r"naoresponder", r"notificacoes", r"notificacao", r"alertas?"],
    "mail.list_local": [
        "professores", "docentes", "alunos", "alunas", "todos", "todas", "lista", "grupo", "grupos", "equipe",
        "turma", "socios", "diretoria", "membros", "comunidade", "geral", r"lista[a-z]*",
    ],
    # --- bounces (deliverability.py)
    "bounce.subject": [
        r"n[aã]o (foi |p[oô]de ser )?entregue", r"falha (na|de) entrega", r"status de entrega",
        r"retorno de mensagem", r"mensagem devolvida",
    ],
    "bounce.full": [r"caixa (postal )?(est[aá] )?(cheia|lotada)"],
    "bounce.hard": [
        r"(conta|usu[aá]rio|endere[cç]o|caixa postal|destinat[aá]rio)[^.\n]{0,40}"
        r"(inexistente|n[aã]o existe|desconhecid|inv[aá]lid|desativad|cancelad|n[aã]o encontrad)",
    ],
    "bounce.permanent": [r"n[aã]o (foi |p[oô]de ser )?entregue"],
    "bounce.copy_starts": [r"mensagem original"],
    # --- names (accent-free, lowercase: identity.norm_name)
    "names.particles": ["de", "da", "do", "das", "dos", "e"],
    "names.titles": ["dr", "dra", "prof", "profa", "sr", "sra", "srta", "eng"],
    "names.suffix": {"filho": "m", "filha": "f", "neto": "m", "neta": "f", "junior": "m", "sobrinho": "m",
                     "segundo": "m", "terceiro": "m"},
    "gender.title": {"dra": "f", "profa": "f", "sra": "f", "srta": "f", "dona": "f", "sr": "m"},
    "gender.greeting": {
        "prezada": "f", "prezado": "m", "querida": "f", "querido": "m", "estimada": "f", "estimado": "m",
        "cara": "f", "caro": "m", "ilma": "f", "ilmo": "m", "amiga": "f", "amigo": "m",
        "minha amiga": "f", "meu amigo": "m", "grande amiga": "f", "grande amigo": "m",
        "sra": "f", "srta": "f", "dra": "f", "profa": "f", "dona": "f", "sr": "m",
    },
    "gender.self": {
        "obrigada": ("f", "strong"),
        "obrigado": ("m", "weak"),
        "agradecida": ("f", "strong"),
        "agradecido": ("m", "weak"),
        "grata": ("f", "strong"),
        "grato": ("m", "weak"),
        "eu mesma": ("f", "strong"),
        "eu mesmo": ("m", "strong"),
        "estou pronta": ("f", "strong"), "estou pronto": ("m", "strong"),
        "estou cansada": ("f", "strong"), "estou cansado": ("m", "strong"),
        "estou atrasada": ("f", "strong"), "estou atrasado": ("m", "strong"),
        "estou animada": ("f", "strong"), "estou animado": ("m", "strong"),
        "estou preocupada": ("f", "strong"), "estou preocupado": ("m", "strong"),
        "estou interessada": ("f", "strong"), "estou interessado": ("m", "strong"),
        "fiquei preocupada": ("f", "strong"), "fiquei preocupado": ("m", "strong"),
        "fiquei interessada": ("f", "strong"), "fiquei interessado": ("m", "strong"),
        "fiquei encantada": ("f", "strong"), "fiquei encantado": ("m", "strong"),
        "fui convidada": ("f", "strong"), "fui convidado": ("m", "strong"),
        "sou mae": ("f", "strong"), "sou pai": ("m", "strong"),
    },
    # --- kinship and couples (accent-free, lowercase)
    "group.family_title": [r"famil", r"parente", r"primos", r"primas", r"tios", r"irmaos", r"irmas", r"cla\b",
                           r"sobrinh", r"netos", r"avos"],
    "group.household_title": [r"casal", r"casa\b"],
    "kin.card": {
        **dict.fromkeys(("marido", "esposa", "esposo", "mulher", "namorada", "namorado", "noiva", "noivo",
                         "companheira", "companheiro"), "conjuge"),
        # The card's person is <word> of the one named after it: "Ana (filha do Roberto)" -> Ana is filha.
        **{w: w for w in ("pai", "mae", "filho", "filha", "irmao", "irma", "tio", "tia", "primo", "prima", "sogro",
                          "sogra", "cunhado", "cunhada", "genro", "nora", "neto", "neta", "sobrinho", "sobrinha")},
        "avo": "avo_a",
        **dict.fromkeys(("colega", "chefe", "socio", "socia", "secretaria", "assistente"), "colega"),
        **dict.fromkeys(("amigo", "amiga"), "amigos"),
    },
    "kin.connector": ["do", "da", "de", "dos", "das"],
    "kin.owner": {
        "mae": Note(("genitor", "f"), owner_only=True, why="Mae is a first name in English"),
        "mamae": ("genitor", "f"), "mainha": ("genitor", "f"), "pai": ("genitor", "m"),
        "papai": ("genitor", "m"), "painho": ("genitor", "m"), "irma": ("irmao", "f"), "mana": ("irmao", "f"),
        "irmao": ("irmao", "m"),
        "mano": Note(("irmao", "m"), not_in=("es", "it"), why="a hand in Spanish and Italian"),
        "filho": ("filho", "m"), "filha": ("filho", "f"),
        "vo": ("avo", None), "vovo": ("avo", None), "avo": ("avo", None), "neto": ("neto", "m"), "neta": ("neto", "f"),
        "tio": ("tio", "m"),
        "tia": Note(("tio", "f"), owner_only=True, why="Tia is a first name in English"),
        "titio": ("tio", "m"), "titia": ("tio", "f"),
        "sobrinho": ("sobrinho", "m"), "sobrinha": ("sobrinho", "f"), "primo": ("primo", "m"), "prima": ("primo", "f"),
        "sogro": ("sogro", "m"), "sogra": ("sogro", "f"), "genro": ("genro", "m"),
        "nora": Note(("genro", "f"), owner_only=True, why="Nora is a first name in many languages"),
        "cunhado": ("cunhado", "m"), "cunhada": ("cunhado", "f"), "esposa": ("conjuge", "f"),
        "esposo": ("conjuge", "m"), "marido": ("conjuge", "m"), "padrasto": ("padrasto", "m"),
        "madrasta": ("padrasto", "f"), "enteado": ("enteado", "m"), "enteada": ("enteado", "f"),
    },
    "kin.owner_possessive": ["meu", "minha"],
    # --- organisations
    "org.business": [
        "salao", "salão", "studio", "estudio", "estúdio", "clinica", "clínica", "consultorio", "consultório",
        "restaurante", "pizzaria", "padaria", "cafe", "café", "loja", "boutique", "ltda", "eireli", "s.a.", "s/a",
        "epp", "grupo", "holding", "escola", "colegio", "colégio", "academia", "faculdade", "instituto",
        "associacao", "associação", "fundacao", "fundação", "sindicato", "consultoria", "assessoria", "advocacia",
        "advogados", "contabilidade", "imoveis", "imóveis", "imobiliaria", "imobiliária", "construtora", "hotel",
        "pousada", "farmacia", "farmácia", "drogaria", "laboratorio", "laboratório", "hospital", "editora",
        "agencia", "agência", "produtora", "producoes", "produções", "eventos", "turismo", "viagens",
        "transportes", "seguros", "corretora", "banco", "atendimento", "suporte", "vendas", "reservas", "oficial",
        "petshop", "tecnologia", "solucoes", "soluções", "servicos", "serviços", "distribuidora", "comercio",
        "comércio", "industria", "indústria", "importadora", "exportadora",
    ],
    "org.desk_local": [
        "contato", "atendimento", "sac", "vendas", "comercial", "reserva", "reservas", "agendamento",
        "agendamentos", "informacoes", "faleconosco", "ola", "oi", "suporte", "financeiro", "rh", "loja",
        "pedidos", "cobranca", "secretaria", "recepcao", "recepção", "escritorio", "ajuda", "duvidas",
        "notificacoes", "alertas",
    ],
    "org.not_an_org": ["autonomo", "autonoma", "independente", "aposentado", "aposentada", "estudante", "casa",
                       "consultor", "consultora", "particular", "desempregado"],
    # --- cues for the model (evidence.py): accent-free, lowercase
    "cues.familia": [
        "mae", "mamae", "maezinha", "pai", "papai", "paizinho", r"filh[oa]s?", "filhao", "irma", "irmao", "mana",
        Note("mano", not_in=("es", "it"), why="a hand in Spanish and Italian"),
        "vo", "vovo", "avo", "tio", "tia", r"prim[oa]s?", r"sobrinh[oa]", r"cunhad[oa]", r"sogr[oa]",
        r"netinh[oa]",
    ],
    "cues.socio": [
        r"soci[oa]s?", "sociedade", "contrato social", r"cotas?", r"quotas?", "aporte", r"investidor(es)?",
        r"pro-?labore", "dividendos", r"co-?fundador(a)?", r"acordo de (socios|acionistas)",
        "participacao societaria",
    ],
    "cues.romance": [
        "te amo", "meu amor", "minha linda", "meu lindo", r"namorad[oa]", "namoro", "namorando", r"apaixonad[oa]",
        "paixao", "casamento", "esposa", "marido", r"noiv[oa]", "nosso relacionamento", r"terminar(mos)?",
    ],
    "cues.academico": [
        r"orientador(a)?", r"orientand[oa]", "tese", "dissertacao", "doutorado", "mestrado", "qualificacao", "banca",
        "defesa", "artigo", "congresso", r"pos-?graduacao", r"professor(a)?", "disciplina", "pesquisa",
    ],
    "cues.prestador": [
        r"honorarios?", "orcamento", "boleto", "nota fiscal", "recibo", "consulta", "aluguel", "locacao",
        "inquilino", "caucao", "mensalidade", "treino", "personal", "sessao", "procuracao", "processo",
        "escritura", "cobranca", "fatura",
    ],
    "cues.equipe": [
        "salario", "ferias", "contratacao", "demissao", "holerite", "estagio", r"estagiari[oa]",
        "folha de pagamento", "admissao", "secretaria", "assistente", "sua agenda", "agendei",
        "carteira assinada", "clt", "rescisao",
    ],
    "cues.colega_trabalho": ["reuniao", "cliente", "entrega", "prazo", "apresentacao"],
    "sensitive.romance": ["separacao", "divorcio", r"ex-namorad[oa]", "ex-marido", "ex-esposa"],
    "sensitive.money_hr": [
        r"honorarios?", "boleto", "cobranca", "fatura", "divida", "emprestimo", r"inadimplen\w*", "protesto",
        "pensao", "aluguel", "caucao", "salario", "holerite", "demissao", r"demitid[oa]", "demitir", "rescisao",
        "folha de pagamento", "justa causa", "processo trabalhista", r"desempregad[oa]",
    ],
    "sensitive.health_grief": [
        "hospital", r"internad[oa]", "internacao", "cirurgia", "cancer", "tumor", "quimioterapia", "diagnostico",
        "biopsia", "consulta medica", r"exames? de sangue", r"pronto-?socorro", "uti", "depressao", "ansiedade",
        r"psiquiatr\w*", r"psicolog\w*", "terapia", r"antidepressiv\w*", r"suicid\w*", "luto", "faleceu",
        "falecimento", "velorio", "enterro", "funeral", "morreu", "obito", "doenca", "enfermidade", "pesames",
    ],
    # --- telling languages apart: lowercase, with accents, and the spellings people type without them
    "detect.words": """não nao você voce vocês voces é isso isto também tambem obrigado obrigada obg então entao tudo
             muito muita muitos muitas estou estava vou abraço abraco abraços abracos abs beijo beijos bjs aqui
             agora ainda mas estão estao são sao foi foram com em os na nas pelo pela pelos pelas ao aos às nós
             minha minhas meu meus nossa nosso depois hoje amanhã amanha ontem fazer tem temos tenho já só pra
             né acho oi olá tá tô sim bom boa valeu tchau saudade saudades coisa coisas onde ele ela eles elas
             seu sua seus suas pode quero queria ficou um uma eu segue prezado prezada atenciosamente to""",
    "detect.short": "você voce vocês não nao uma isso também tambem obrigado obrigada então entao tudo muito estou vou "
                    "abraço abraços beijo beijos aqui agora ainda mas está estão são foi foram com em os dos pelo pela "
                    "pelos pelas ao às é nós minha meu nossa nosso depois hoje fazer",
    # --- the owner's questions (memoria.py): accent-free, lowercase
    "dates.months": {
        "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
        "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12, "jan": 1, "fev": 2,
        "mar": Note(3, why="also the sea"), "abr": 4,
        "mai": Note(5, not_in=("it",), why="'never' in Italian"), "jun": 6, "jul": 7,
        "ago": Note(8, not_in=("en",), why="'ago' in English"),
        "set": Note(9, not_in=("en",), why="'set' in English"),
        "out": Note(10, not_in=("en",), why="'out' in English"), "nov": 11, "dez": 12,
    },
    "question.not_names": """
        o a os as um uma e eu me mim meu minha voce voces ele ela nos quando quem que qual quais quanto quanta quantos
        quantas onde como por porque para pra com sem sobre desde depois antes ate em no na nos nas de da do das dos
        foi era ja ainda mais menos ultima ultimo primeira primeiro vez vezes conversa conversas mensagem mensagens
        devendo resposta respostas preciso lembra lembro diga mostre liste resuma resumo hoje ontem ano anos mes semana
        lista listar mostra mostrar quero queria
        alguem algum alguma existe houve tem teve sabe sei qualquer todos todas ninguem nunca sempre
        janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro zap""",
    "search.stopwords": """
        um uns umas aquele aquela aquilo isso isto esse essa este esta estes estas esses essas seu sua seus suas
        lhe lhes se nao sim ou mas tambem muito pouco algum alguma alguns algumas todo toda todos todas cada outro
        outra ser estar ter tem tinha tive teve ha havia vai vou fui fomos estava estou sao somos disse disseram falou
        falei falamos contou contei mandou mandei escreveu escrevi perguntou perguntei comentou mencionou indicou conversamos conversei
        troquei trocamos trocaram dizer falar algo alguem coisa coisas sabe saber""",
    "question.subject_verbs": """
        fizeram fez fazem faz praticam pratica praticou praticaram participaram participou citaram citou citam
        mencionaram mencionou mencionam""",
    "question.mention_verbs": """
        fizeram fez feito fizemos fazem faz fazer praticam pratica praticou praticaram praticar participaram participou
        foram foi vao citaram citou citam mencionaram mencionam falaram falam fala escreveram sobre comigo ja de do da
        dos das em no na nos nas com que quem pessoas pessoa gente quais qual destas destes dessas desses daquelas
        daqueles nesta neste nessa nesse lista listar me mim meu minha meus minhas eu voce""",
    "question.framing": """
        ao aos pelo pela pelos pelas mudou mudaram mudanca mudancas evoluiu evoluiram evolucao transformou
        relacao relacionamento amizade historia convivencia trajetoria fases fase panorama resumo resuma resumir
        longo tempo anos ano vida aconteceu aconteceram acontecimentos geral tudo importante importantes
        destaque destaques marcante marcantes principal principais fiz fez fizemos fazer feito passei vivi
        nosso nossa nossos nossas foi foram era eram melhor melhores pior piores convivi convivemos conte conta contar fale
        rolou rolaram marcou marcaram andava andei fazendo vivendo acontecendo passando basicamente resumidamente sobretudo maioria faca faz""",
    "note.negation": ["nao", "nunca", "jamais", "nenhum", "nenhuma", "nenhuns", "nenhumas", "ninguem", "nada", "nem", "tampouco"],
    "channel.words": {"e mail": "email", "e mails": "email", "zap": "whatsapp", "wpp": "whatsapp"},
    # --- a local model's yes or no ("*": a longer token starting so counts too)
    "model.yes": ["sim*", "s"],
    "model.no": ["não*", "nao*", "n"],
}
