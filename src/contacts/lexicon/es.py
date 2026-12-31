"""Spanish. Started: what the rules already read in Spanish, plus the owner's own words and
dates (read only when the owner writes Spanish). Fronts D1 (mail) and D2 (people and kin)
complete it from real samples of each vendor's text (docs/I18N.md)."""

from . import Note

TABLES = {
    # --- mail (text.py, people.py, identity.py)
    "mail.quote.attribution": [
        r"El\b[^\n]{4,300}?(?:\n[^\n]{0,120})?\bescribi[oó]:",
        r"Inicio del mensaje reenviado:",
    ],
    "mail.quote.separator": [r"Mensaje [Oo]riginal", r"Mensaje [Rr]eenviado"],
    "mail.outlook.from": ["De"],
    "mail.outlook.to": ["Para", "CC"],
    "mail.outlook.sent": ["Enviado el", "Enviado", "Fecha"],
    "mail.footer": [
        r"Enviado desde mi", r"Enviado desde iPhone", r"Enviado desde iPad",
        r"Enviado desde Outlook", r"Enviado desde Correo para Windows",
        r"Enviado desde Mail para Windows", r"Enviado desde Yahoo",
        r"Enviado desde Proton ?Mail", r"Enviado con Proton ?Mail",
        r"Obtener Outlook para", r"Consigue Outlook para",
    ],
    "mail.reply_prefix": ["rv"],
    "mail.labels": {
        **dict.fromkeys(("enviados", "enviado", "enviadas", "elementos enviados", "mensajes enviados", "correo enviado"), "sent"),
        **dict.fromkeys(("borradores", "borrador"), "draft"),
        **dict.fromkeys(("spam", "correo no deseado", "correo basura"), "spam"),
        **dict.fromkeys(("papelera", "elementos eliminados"), "trash"),
        **dict.fromkeys(("chat", "chats"), "chat"),
        **dict.fromkeys(("recibidos", "bandeja de entrada"), "inbox"),
    },
    "mail.machine_local": [r"no[-_]?responder", r"no[-_]?contestar", r"notificaciones", r"notificacion", r"alertas?"],
    "mail.list_local": [
        "todos", "todas", "grupo", "grupos", "lista", "listas", r"lista[a-z]*", "equipo",
        "alumnos", "alumnas", "estudiantes", "profesores", "docentes", "miembros", "socios",
        "directiva", "comunidad", "general",
    ],
    # --- bounces (deliverability.py)
    "bounce.subject": [
        r"error (?:de|en la) entrega", r"fallo (?:de|en la) entrega",
        r"no se (?:puede|pudo|ha podido) entregar", r"imposible entregar",
        r"estado de entrega", r"entrega fallida",
        r"(?:mensaje|correo) (?:devuelto|no entregado)",
    ],
    "bounce.full": [
        r"buz[oó]n(?: de correo)?[^.\n]{0,35}lleno",
        r"bandeja de entrada[^.\n]{0,35}llena",
        r"cuota[^.\n]{0,35}(?:excedida|superada|llena|alcanzada)",
        r"(?:excedid[oa]|superad[oa])[^.\n]{0,15}cuota",
        r"(?:espacio|almacenamiento)[^.\n]{0,20}(?:insuficiente|lleno|agotado)",
        r"l[ií]mite de almacenamiento",
    ],
    "bounce.hard": [
        r"(?:usuario|destinatario|direcci[oó]n|buz[oó]n|cuenta|dominio)[^.\n]{0,60}"
        r"(?:desconocid[oa]|inexistente|no existe|no (?:es )?v[aá]lid[oa]|inv[aá]lid[oa]|"
        r"no (?:se )?(?:ha )?encontrad[oa]|no se encontr[oó]|desactivad[oa]|deshabilitad[oa]|"
        r"cerrad[oa]|cancelad[oa]|eliminad[oa]|dada de baja)",
        r"(?:no se (?:ha encontrado|encontr[oó]|pudo encontrar)|no existe)[^.\n]{0,35}"
        r"(?:usuario|destinatario|direcci[oó]n|buz[oó]n|cuenta|dominio)",
    ],
    "bounce.soft": [
        r"temporal(?:mente)?", r"entrega incompleta", r"retras(?:o|ad[oa])",
        r"reintentar[aá]?", r"volver[aá] a intentar", r"int[eé]nt(?:elo|alo) de nuevo",
        r"mensaje bloqueado", r"(?:bloqueado|rechazado) (?:como|por) spam",
        r"directivas de seguridad", r"lista negra", r"conexi[oó]n rechazada",
        r"tiempo de espera", r"demasiado grande", r"tama[nñ]o m[aá]ximo",
    ],
    "bounce.permanent": [
        r"no se (?:puede|pudo|ha podido) entregar", r"no se ha entregado",
        r"imposible entregar", r"error permanente", r"buz[oó]n no disponible",
    ],
    "bounce.copy_starts": [
        r"-{2,}\s*mensaje (?:original|reenviado)",
        r"(?:encabezados|cabeceras) del mensaje original",
        r"debajo de esta l[ií]nea [^.\n]{0,25}copia",
        r"copia del mensaje(?: original)?",
        r"^mensaje original\s*:?",
    ],
    # --- names
    "names.particles": ["de", "del", "la", "las", "los", "y", "e"],
    "names.titles": ["dr", "dra", "prof", "profa", "sr", "sra", "srta", "ing", "lic", "arq"],
    "names.suffix": {"jr": "m", "junior": "m", "hijo": "m"},
    "gender.title": {"dra": "f", "profa": "f", "sra": "f", "srta": "f", "dona": "f", "sr": "m", "don": "m"},
    "gender.greeting": {
        "estimada": "f", "estimado": "m", "querida": "f", "querido": "m",
        "apreciada": "f", "apreciado": "m", "distinguida": "f", "distinguido": "m",
        "amiga": "f", "amigo": "m", "sra": "f", "srta": "f", "dra": "f", "dona": "f", "sr": "m", "don": "m",
    },
    "gender.self": {
        "quedo atenta": ("f", "strong"), "quedo atento": ("m", "weak"),
        "estoy encantada": ("f", "strong"), "estoy encantado": ("m", "strong"),
        "estoy lista": ("f", "strong"), "estoy listo": ("m", "strong"),
        "estoy interesada": ("f", "strong"), "estoy interesado": ("m", "strong"),
        "estoy cansada": ("f", "strong"), "estoy cansado": ("m", "strong"),
        "muy agradecida": ("f", "strong"), "muy agradecido": ("m", "weak"),
        "yo misma": ("f", "strong"), "yo mismo": ("m", "strong"),
        "soy madre": ("f", "strong"), "soy padre": ("m", "strong"),
    },
    # --- kinship and couples (accent-free, lowercase)
    "group.family_title": [
        r"familia", r"parientes", r"primos", r"primas", r"tios", r"tias",
        r"hermanos", r"hermanas", r"sobrinos", r"sobrinas", r"nietos", r"nietas",
        r"abuelos", r"abuelas", r"cunados", r"cunadas",
    ],
    "group.household_title": [r"casa\b", r"pareja\b", r"hogar\b"],
    "kin.card": {
        **dict.fromkeys(("esposa", "esposo", "marido", "pareja", "novio", "novia"), "conjuge"),
        "mujer": Note("conjuge", owner_only=True, why="also generic 'woman' in Spanish"),
        "madre": Note("mae", not_in=("pt",), why="a nun in Portuguese"),
        "mama": Note("mae", not_in=("pt",), why="'breast' or 'nurses' in Portuguese"),
        "padre": Note("pai", not_in=("pt",), why="a priest in Portuguese"),
        "papa": Note("pai", not_in=("pt",), why="the Pope in Portuguese"),
        "hermano": "irmao", "hermana": "irma",
        "hijo": "filho", "hija": "filha",
        "abuelo": "avo", "abuela": "avo_f",
        "nieto": "neto", "nieta": "neta",
        "tio": "tio",
        "tia": Note("tia", owner_only=True, why="Tia is a first name in English"),
        "sobrino": "sobrinho", "sobrina": "sobrinha",
        "primo": Note("primo", not_in=("it",), why="'first' and a given name in Italian"),
        "prima": Note("prima", not_in=("it",), why="'before' or 'first' in Italian"),
        "suegro": "sogro", "suegra": "sogra",
        "cunado": "cunhado", "cunada": "cunhada",
        "yerno": "genro", "nuera": "nora",
        "padrastro": "padrasto", "madrastra": "madrasta",
        "hijastro": "enteado", "hijastra": "enteada",
        **dict.fromkeys(("colega", "jefe", "jefa", "socio", "socia", "secretaria", "secretario", "asistente"), "colega"),
        **dict.fromkeys(("amigo", "amiga"), "amigos"),
    },
    "kin.connector": ["de", "del", "la", "los", "las"],
    "kin.owner": {
        "mama": Note(("genitor", "f"), not_in=("pt",), why="'breast' or 'nurses' in Portuguese"),
        "madre": Note(("genitor", "f"), not_in=("pt",), alone=True,
                      why="a nun in Portuguese, and a religious title before a name"),
        "papa": Note(("genitor", "m"), not_in=("pt",), alone=True,
                     why="the Pope in Portuguese, and followed by a name in Spanish"),
        "padre": Note(("genitor", "m"), not_in=("pt",), alone=True,
                      why="a priest in Portuguese, and a religious title before a name"),
        "hermana": ("irmao", "f"), "hermano": ("irmao", "m"), "hija": ("filho", "f"), "hijo": ("filho", "m"),
        "abuela": ("avo", "f"), "abuelo": ("avo", "m"), "nieta": ("neto", "f"), "nieto": ("neto", "m"),
        "tia": Note(("tio", "f"), owner_only=True, why="Tia is a first name in English"),
        "tio": ("tio", "m"), "sobrina": ("sobrinho", "f"), "sobrino": ("sobrinho", "m"),
        "prima": Note(("primo", "f"), not_in=("it",), why="'before' or 'first' in Italian"),
        "primo": Note(("primo", "m"), not_in=("it",), why="'first' and a given name in Italian"),
        "suegra": ("sogro", "f"), "suegro": ("sogro", "m"),
        "nuera": ("genro", "f"), "yerno": ("genro", "m"), "cunada": ("cunhado", "f"), "cunado": ("cunhado", "m"),
        "esposa": ("conjuge", "f"), "esposo": ("conjuge", "m"), "marido": ("conjuge", "m"),
        "pareja": ("conjuge", None),
        "madrastra": ("padrasto", "f"), "padrastro": ("padrasto", "m"), "hijastra": ("enteado", "f"),
        "hijastro": ("enteado", "m"),
    },
    "kin.owner_possessive": ["mi", "mis"],
    # --- organisations
    "org.business": [
        "s.l", "s.l.u", "slu", "s.a", "s.a.u", "s.a. de c.v", "s. de r.l", "s.r.l", "srl", "ltda",
        "empresa", "sociedad", "fundacion", "fundación", "asociacion", "asociación", "sindicato",
        "estudio", "clinica", "clínica", "consultorio", "hospital", "farmacia", "laboratorio",
        "restaurante", "pizzeria", "pizzería", "panaderia", "panadería", "cafeteria", "cafetería",
        "tienda", "almacen", "almacén", "comercio", "distribuidora", "industria",
        "escuela", "colegio", "academia", "universidad", "instituto",
        "consultoria", "consultoría", "asesoria", "asesoría", "abogados", "contabilidad",
        "inmobiliaria", "constructora", "hotel", "hostal",
        "editorial", "agencia", "productora", "eventos", "turismo", "viajes", "transportes", "seguros", "corredora", "banco",
        "atencion", "atención", "soporte", "ventas", "reservas", "oficial",
        "tecnologia", "tecnología", "soluciones", "servicios", "grupo",
    ],
    "org.desk_local": [
        "hola", "soporte", "atencion", "atención", "atencionclientes", "atencion_clientes",
        "atencioncliente", "atencion_cliente", "ayuda", "contacto", "contactos", "info",
        "informacion", "información", "ventas", "comercial", "administracion", "administración",
        "facturacion", "facturación", "contabilidad", "reservas", "reserva", "oficina",
        "secretaria", "secretaría", "recepcion", "recepción", "prensa", "rrhh",
        "recursoshumanos", "recursos_humanos", "compras", "pedidos", "tienda", "clientes",
        "notificaciones", "alertas",
    ],
    "org.not_an_org": [
        "autonomo", "autonoma", "independiente", "jubilado", "jubilada", "pensionado", "pensionada",
        "estudiante", "casa", "consultor", "consultora", "particular", "desempleado", "desempleada",
        "cuenta propia", "por cuenta propia",
    ],
    # --- telling languages apart
    "detect.words": """usted ustedes gracias muy también tambien los las el hola eres tengo tienes tiene puedes puedo
             nosotros aquí ahora y yo qué cuando donde dónde hay estoy bueno buena buenos buenas hasta pues
             entonces ella ellos nuestro nuestra eso esto esa ese hacer saludos abrazo besos mucho muchas
             muchos quiero creo es""",
    "detect.short": "usted gracias pero muy también los las el del hola eres tengo puedes nosotros aquí ahora",
    # --- dates (accent-free, lowercase)
    "dates.months": {
        "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
        "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12, "ene": 1, "feb": 2,
        "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11,
        "dic": 12,
    },
    "question.framing": """
        que como cual cuales cuanto en el la lo del los las un una unos unas con por para sin sobre entre hasta desde
        mi mis nuestro nuestra nuestros nuestras fue fueron era eran he hemos ha han
        cambio cambiaron evolucion evoluciono relacion amistad historia resumen panorama trayectoria etapas
        vida tiempo anos ano paso pasaron ocurrio sucedio hice hicimos hecho importante importantes
        destacado destacados principal principales momento momentos todo general mejor mejores peor cuenta cuentame
        haciendo estaba estuve marco andaba sobre todo""",
    "note.negation": [
        Note("no", not_in=("pt",), why="'in the' (em + o) in Portuguese"),
        "nunca", "jamas", "ningun", "ninguno", "ninguna", "nadie", "nada", "ni", "tampoco",
    ],
    # --- a local model's yes or no
    "model.yes": ["sí", "si"],
    "model.no": ["no"],
}
