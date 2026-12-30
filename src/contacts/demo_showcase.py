"""Showcase synthetic archive (`demo.generate(..., showcase=True)`).

Designed for public demonstrations and first-run exploration ("dados de exemplo"):
- 8 to 12 distinct relationship circles (some with sub-circles), human names only,
  varied sizes (6 to 60), computed from raw groups/lists/orgs by `circles.build`;
- 15 named companies with staff linked to them;
- multi-paragraph stories (with active years) for the most present people;
- >70% role coverage among the 150 most present people;
- a small, clear duplicate review queue (<= 25 pairs);
- FTS5 word search index (`memoria.db`) built out of the box, no vectors or model;
- 100% single-language content (`pt` or `en`) with varied back-and-forth dialogues.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import random
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

SHOWCASE_PEOPLE = 330

FIRST_POOL = {
    "pt": [
        "Adriana", "Aline", "Amanda", "Ana", "André", "Antônio", "Beatriz", "Bernardo", "Bianca", "Bruna",
        "Bruno", "Caio", "Camila", "Carla", "Carlos", "Carolina", "Cecília", "Clara", "Cláudia", "Cristiano",
        "Dante", "Daniela", "Davi", "Débora", "Diego", "Diogo", "Eduardo", "Elisa", "Emanuel", "Fábio",
        "Fabiano", "Fernanda", "Fabíola", "Francisco", "Gabriel", "Gabriela", "Guilherme", "Gustavo", "Heloísa", "Henrique",
        "Hugo", "Igor", "Isabela", "Ítalo", "Joana", "João", "Jorge", "Júlia", "Juliana", "Larissa",
        "Laura", "Leandro", "Leonardo", "Letícia", "Lívia", "Lorena", "Lucas", "Luciana", "Luís", "Luísa",
        "Manuela", "Marcelo", "Márcia", "Marcos", "Mariana", "Marina", "Mateus", "Matias", "Mauro", "Melissa",
        "Miguel", "Mônica", "Murilo", "Natália", "Nicolas", "Olívia", "Otávio", "Patrícia", "Paula", "Paulo",
        "Pedro", "Priscila", "Rafael", "Raquel", "Rebeca", "Renan", "Renata", "Ricardo", "Roberta", "Roberto",
        "Rodrigo", "Rogério", "Sabrina", "Samuel", "Sérgio", "Silvana", "Sofia", "Sônia", "Tatiana", "Teresa",
        "Thiago", "Tiago", "Tomás", "Valentina", "Vanessa", "Vera", "Vicente", "Vinícius", "Vítor", "Yasmin",
    ],
    "en": [
        "Abigail", "Adam", "Adrian", "Alice", "Alison", "Amanda", "Amber", "Amelia", "Amy", "Andrew",
        "Anna", "Anthony", "Arthur", "Audrey", "Beatrice", "Benjamin", "Bethany", "Brian", "Caleb", "Caroline",
        "Catherine", "Charles", "Charlotte", "Chloe", "Christopher", "Claire", "Clara", "Colin", "Desmond", "David",
        "Deborah", "diana".capitalize(), "Dominic", "Douglas", "Edward", "Eleanor", "eliot".capitalize(), "Elizabeth", "Ella", "Emily",
        "Emma", "Ethan", "Evelyn", "Fiona", "Florence", "Frances", "Gabriel", "Gareth", "George", "Georgia",
        "Georgina", "Graham", "Gregory", "Hannah", "Harriet", "Harold", "Heather", "Hilary", "Humphrey", "Hugh",
        "Ian", "Imogen", "Isaac", "Isabel", "Jack", "Jacob", "James", "jasmine".capitalize(), "Jason", "Jessica",
        "Joanna", "Jonathan", "Joseph", "Joshua", "Julia", "Julian", "Katherine", "Kenneth", "Laura", "Lauren",
        "Leo", "Liam", "Lily", "Lucy", "Luke", "Lydia", "Madeleine", "malcolm".capitalize(), "Marcus", "Margaret",
        " Martha".strip(), "Martin", "Matthew", " Megan".strip(), "Michael", "Miriam", "Naomi", "Natalie", "Nathan", "Nicholas",
        "Noah", "Oliver", "Olivia", "Oscar", "Owen", " Patrick".strip(), "Paul", "Penelope", "Peter", "Philip",
        "Phoebe", "Rachel", "Rebecca", "Richard", "Robert", "Rose", "Ruth", "Samuel", "Sarah", " Simon".strip(),
        "Sophie", "Stephen", "steven".capitalize(), "Susan", "Theodore", "Thomas", "Timothy", "Victoria", "William", "Zoe",
    ],
}

LAST_POOL = {
    "pt": [
        "Albuquerque", "Alencar", "Almeida", "Amaral", "Andrade", "Antunes", "Araújo", "Azevedo", "Barbosa", "Barreto",
        "Barros", "Bastos", "Batista", "Bezerra", "Bittencourt", "Borges", "Braga", "Brandão", "Brito", "Cabral",
        "Caldeira", "Camargo", "Campos", "Cardoso", "Carneiro", "Carvalho", "Castilho", "Castro", "Cavalcanti", "Coelho",
        "Correia", "Corvelo", "Costa", "Coutinho", "Cunha", "Dantas", "Dias", "Duarte", "Esteves", "Faria",
        "Fernandes", "Ferreira", "Figueiredo", "Fonseca", "Fontes", "Franco", "Freitas", "Furtado", "Galvão", "Garcia",
        "Gomes", "Gonçalves", "Guedes", "Guimarães", "Henriques", "Lacerda", "Leal", "Leite", "Lemos", "Lima",
        "Lopes", "Macedo", "Machado", "Magalhães", "Maia", "Marinho", "Marques", "Martins", "Medeiros", "Meireles",
        "Melo", "Mendes", "Menezes", "Miranda", "Monteiro", "Moraes", "Moreira", "Moura", "Muniz", "Nascimento",
        "Neves", "Nogueira", "Novaes", "Nunes", "Oliveira", "Paiva", "Peixoto", "Pereira", "Pimentel", "Pinheiro",
        "Pinto", "Pires", "Porto", "Prado", "Queiroz", "Quintela", "Ramos", "Reis", "Rezende", "Ribeiro",
        "Rocha", "Rodrigues", "Sampaio", "Santana", "Santos", "Saraiva", "Seixas", "Serra", "Silva", "Silveira",
        "Siqueira", "Soares", "Souza", "Tavares", "Teixeira", "Toledo", "Torres", "Valente", "Vasconcelos", "Viana",
        "Vieira", "Xavier", "Yunes", "Zamith",
    ],
    "en": [
        " Abbott".strip(), "Adams", "Aldridge", "Allen", "Anderson", "Andrews", "Armstrong", "Arnold", "Ashton", "Atkinson",
        "Austin", "Bailey", "Baker", "Baldwin", "Barker", "Barnes", "Barnett", "Barrett", "Barton", "Bates",
        "Baxter", "Bell", "Bennett", "Benson", "Berry", "Bishop", "Blackwell", "Blair", "Booth", "Bowen",
        "Bradshaw", "Brady", "Brennan", "Briggs", "Brooks", "Brown", "Bryant", "Buckley", "Burgess", "Burns",
        "Burton", "Butler", "Byrne", "Caldwell", "Cameron", "Campbell", "Carey", "carpenter".capitalize(), "Carr", "Carroll",
        "Carter", "Chambers", "Chapman", "Clark", "Clarke", "Clayton", "Coleman", "Collins", "Conway", "Cook",
        "Cooper", " Cox".strip(), "Craig", "Crawford", "Cross", "Cunningham", "Curtis", "Dalton", "Daniels", "Davidson",
        "Davies", "Davis", "Dawson", "Dean", "Dixon", "Douglas", "Doyle", "Duncan", "Dunn", "Edwards",
        "Elliott", "Ellis", "Evans", "Farrell", "Ferguson", "Field", "Fisher", "Fleming", "Fletcher", "Flynn",
        "Ford", "Foster", "Fowler", "Fox", "Francis", "Fraser", "Freeman", "Fuller", "Gardner", "Gibson",
        "Gilbert", "Gill", "Glover", "Gordon", "Graham", "Grant", "Gray", "Green", "griffiths".capitalize(), "Hall",
        "Hamilton", "Hammond", "Harding", "Harper", "Harris", "Harrison", "Hart", "Harvey", "Hawkins", "Hayes",
        "Henderson", "Higgins", "Hill", "Hodgson", "Holland", "Holloway", "Hopkins", "Hornsby", "Hawthorne", "Hutchins",
        "Hughes", "Hunt", "Hunter", "Jackson", "Jenkins", "Johnson", "Johnston", "Jones", "Jordan",
        "Kelly", "Kennedy", "Kerr", "King", "Knight", "Lambert", " Lane".strip(), "Lawrence", "Lawson", "Lewis",
    ],
}

CITIES = {
    "pt": [
        ("São Paulo", "Brasil"), ("São Paulo", "Brasil"), ("Rio de Janeiro", "Brasil"), ("Rio de Janeiro", "Brasil"),
        ("Campinas", "Brasil"), ("Belo Horizonte", "Brasil"), ("Florianópolis", "Brasil"), ("Curitiba", "Brasil"),
        ("Porto Alegre", "Brasil"), ("Recife", "Brasil"), ("Brasília", "Brasil"), ("Salvador", "Brasil"),
        ("Lisboa", "Portugal"), ("Porto", "Portugal"), ("Londres", "Reino Unido"), ("Nova York", "EUA"),
        ("San Francisco", "EUA"), ("Toronto", "Canadá"), ("Berlim", "Alemanha"), ("Milão", "Itália"),
        ("Madri", "Espanha"), ("Buenos Aires", "Argentina"), ("Tóquio", "Japão"), ("Sydney", "Austrália"),
    ],
    "en": [
        ("London", "United Kingdom"), ("London", "United Kingdom"), ("Oxford", "United Kingdom"),
        ("Edinburgh", "United Kingdom"), ("Manchester", "United Kingdom"), ("Cambridge", "United Kingdom"),
        ("Bristol", "United Kingdom"), ("Boston", "USA"), ("New York", "USA"), ("San Francisco", "USA"),
        ("Toronto", "Canada"), ("Dublin", "Ireland"), ("Lisbon", "Portugal"), ("Berlin", "Germany"),
        ("Paris", "France"), ("Milan", "Italy"), ("São Paulo", "Brazil"), ("Sydney", "Australia"), ("Tokyo", "Japan"),
    ],
}

MAIL_DOMAINS = {
    "pt": ["mail.example", "correio.example", "caixa.example", "postal.example"],
    "en": ["mail.example", "inbox.example", "postbox.example", "webmail.example"],
}

COMPANIES = {
    "pt": [
        # (name, desk_local, domain, linked_sphere_or_tag, n_linked_extra)
        ("Aurora Sistemas", "contato", "aurora.example", "aurora", 0),
        ("Editora Horizonte", "atendimento", "horizonte.example", "horizonte", 0),
        ("Universidade Exemplo", "secretaria", "universidade-exemplo.example", "lab", 0),
        ("Consultoria Vértice", "contato", "vertice-consultoria.example", "extra_prestador", 4),
        ("Clínica Modelo", "agendamento", "clinica-modelo.example", "extra_prestador", 3),
        ("Estúdio do Farol", "projetos", "estudio-farol.example", "extra_negocios", 3),
        ("Contabilidade Alvorada", "fiscal", "alvorada-contabil.example", "extra_prestador", 2),
        ("Advocacia Monteiro & Associados", "escritorio", "monteiro-adv.example", "extra_prestador", 2),
        ("Imobiliária Jardim", "locacao", "imobiliaria-jardim.example", "extra_prestador", 2),
        ("Livraria Imaginária", "pedidos", "livraria-imaginaria.example", "extra_negocios", 2),
        ("Instituto de Dados Abertos", "contato", "dados-abertos.example", "dados", 4),
        ("Banco Exemplo", "atendimento", "banco-exemplo.example", None, 0),
        ("Seguradora Horizonte Sul", "apolices", "seguradora-sul.example", None, 0),
        ("Operadora Fictícia Telecom", "suporte", "ficticia-telecom.example", None, 0),
        ("Companhia Aérea Atlântica", "reservas", "aerea-atlantica.example", None, 0),
    ],
    "en": [
        ("Aurora Systems", "contact", "aurora.example", "aurora", 0),
        ("Horizon Press", "editorial", "horizonpress.example", "horizonte", 0),
        ("Example University", "registrar", "example-university.example", "lab", 0),
        ("Vertex Consulting", "hello", "vertex-consulting.example", "extra_prestador", 4),
        ("Model Clinic", "appointments", "model-clinic.example", "extra_prestador", 3),
        ("Atlantic Design Studio", "projects", "atlantic-studio.example", "extra_negocios", 3),
        ("Dawn Accounting", "tax", "dawn-accounting.example", "extra_prestador", 2),
        ("Fletcher & Partners Law", "office", "fletcher-law.example", "extra_prestador", 2),
        ("Garden Realty", "lettings", "garden-realty.example", "extra_prestador", 2),
        ("Imaginary Books", "orders", "imaginary-books.example", "extra_negocios", 2),
        ("Open Data Institute Demo", "info", "opendata-demo.example", "dados", 4),
        ("Example Bank", "service", "example-bank.example", None, 0),
        ("South Horizon Insurance", "policies", "south-insurance.example", None, 0),
        ("Fictional Telecom", "support", "fictional-telecom.example", None, 0),
        ("Atlantic Airways Demo", "bookings", "atlantic-air.example", None, 0),
    ],
}

# Coherent multi-turn chat dialogues (alternating speakers) so conversations read naturally.
DIALOGUES = {
    "pt": [
        [
            "Conseguiu revisar as anotações da reunião de ontem?",
            "Revisei sim, deixei três comentários na parte do cronograma.",
            "Acabei de ler! Concordo com o ajuste do prazo de entrega.",
            "Ótimo, atualizo a versão final hoje à tarde e mando para o grupo.",
        ],
        [
            "Vocês chegam que horas para o almoço de domingo?",
            "Vamos sair daqui por volta do meio-dia, levamos a sobremesa.",
            "Maravilha, o café já vai estar pronto quando chegarem.",
            "Perfeito! Até domingo então, um beijo grande.",
        ],
        [
            "Faz tempo que a gente não marca aquele café perto da livraria.",
            "Verdade! Essa semana está mais tranquila na quinta depois das 17h.",
            "Quinta às 17h30 funciona muito bem pra mim.",
            "Combinado, nos vemos lá na porta!",
        ],
        [
            "Li o rascunho do capítulo novo ontem à noite, gostei muito do ritmo.",
            "Que alívio ouvir isso! Fiquei em dúvida sobre a segunda seção.",
            "Acho que ela ficou clara, só enxugaria o penúltimo parágrafo.",
            "Faz todo sentido, vou cortar aquela repetição agora.",
        ],
        [
            "Vai ter jogo na quadra neste domingo ou a chuva atrapalhou?",
            "A previsão limpou para domingo cedo, quadra confirmada às 9h!",
            "Boa! Levo a bola nova e água.",
            "Fechado, já somos doze confirmados na lista.",
        ],
        [
            "Obrigado pela indicação daquele livro de história das redes.",
            "Você já começou a ler? A parte sobre os primeiros protocolos é ótima.",
            "Estou na metade, não consegui largar no fim de semana.",
            "Quando terminar me conta, tenho outro parecido para te emprestar.",
        ],
        [
            "Como foi a mudança para o apartamento novo?",
            "Ainda cercado de caixas de livros, mas a sala já ganhou cara de casa.",
            "Se precisar de ajuda para montar as estantes no sábado é só falar.",
            "Vou aceitar! Faço um almoço simples pra gente comemorar.",
        ],
        [
            "O artigo da oficina foi aceito com pequenas correções!",
            "Que notícia excelente! Parabéns pelo trabalho todo no experimento.",
            "Você ajudou demais na revisão das tabelas, obrigado mesmo.",
            "Vamos comemorar na próxima reunião do laboratório!",
        ],
        [
            "Vi que a portaria avisou sobre a manutenção do elevador amanhã.",
            "Sim, vai ser das 9h às 12h no bloco B.",
            "Bom saber cedo, vou descer as compras antes das nove.",
            "Valeu por confirmar!",
        ],
        [
            "Lembrei da nossa viagem para a serra vendo umas fotos antigas hoje.",
            "Nossa, aquela pousada com lareira! Já faz quase seis anos.",
            "Precisamos repetir um roteiro desses no inverno.",
            "Com certeza, vamos olhar datas para julho.",
        ],
        [
            "Consegue me mandar o contato do arquiteto que reformou sua cozinha?",
            "Claro, acabei de enviar o cartão dele aqui na conversa.",
            "Recebi, vou ligar ainda hoje para pedir um orçamento.",
            "Ele é super cuidadoso com prazo, pode falar em meu nome.",
        ],
        [
            "Terminamos a migração do banco de dados sem nenhum erro!",
            "Sensacional, o tempo de resposta caiu pela metade nos testes.",
            "Valeu a pena termos testado o lote inteiro ontem à noite.",
            "Agora é descansar que a semana foi puxada!",
        ],
    ],
    "en": [
        [
            "Did you get a chance to look over yesterday's meeting notes?",
            "Yes, I left three comments on the release timeline section.",
            "Just read them — moving the date by a week makes total sense.",
            "Great, I'll send the updated schedule to everyone this afternoon.",
        ],
        [
            "What time are you heading over for Sunday lunch?",
            "We should leave around noon and we're bringing apple tart.",
            "Wonderful, the kettle will be on when you arrive.",
            "Can't wait to see everyone — see you Sunday!",
        ],
        [
            "It's been far too long since we caught up for coffee near the bookshop.",
            "It really has! Thursday after five looks wide open for me.",
            "Thursday at 5:30 works great on my end.",
            "Booked — see you right outside the entrance!",
        ],
        [
            "I read the new chapter draft last night and loved the pacing.",
            "That's such a relief! I wasn't sure about the middle section.",
            "It reads clearly — I'd only trim the second-to-last paragraph a touch.",
            "Good catch, I'll tighten that paragraph right now.",
        ],
        [
            "Are we still on for Sunday volleyball or did the rain win?",
            "Forecast cleared up for Sunday morning — court is booked for 9am!",
            "Brilliant, I'll bring the spare ball and water.",
            "See you there, twelve of us confirmed already.",
        ],
        [
            "Thanks again for recommending that history of networking book.",
            "Did you start it already? The chapters on early packet switching are great.",
            "Halfway through — couldn't put it down over the weekend.",
            "Let me know when you finish, I have a follow-up you'll enjoy.",
        ],
        [
            "How did the move into the new flat go?",
            "Still surrounded by book boxes, though the living room feels like home now.",
            "Say the word if you want an extra pair of hands with shelves on Saturday.",
            "I'll take you up on that — lunch is on me afterwards!",
        ],
        [
            "Our workshop paper was accepted with minor revisions!",
            "Fantastic news! Huge congratulations on pulling the dataset together.",
            "Your pass on the evaluation tables made all the difference, thank you.",
            "Let's celebrate properly after Friday's seminar!",
        ],
        [
            "Saw the notice downstairs about the lift maintenance tomorrow morning.",
            "Yes, between 9am and noon in the north wing.",
            "Glad I checked — I'll carry the groceries up before nine.",
            "No problem at all!",
        ],
        [
            "Came across old photos from our trip to the coast today and smiled.",
            "That little inn by the harbour! Hard to believe that was six years ago.",
            "We really ought to plan another long weekend there this autumn.",
            "Count me in — let's look at October dates.",
        ],
        [
            "Could you share the number for the architect who redesigned your kitchen?",
            "Of course, just sent her details right above.",
            "Got it, I'll ring her today to ask about a quote.",
            "She's wonderful with timelines — feel free to mention my name.",
        ],
        [
            "Database migration finished cleanly with zero errors!",
            "Brilliant result — query latency dropped by half on the test suite.",
            "Running the full rehearsal last night really paid off.",
            "Time for a proper rest after a long week!",
        ],
    ],
}

# More conversation than twelve dialogues can give: each subject has four openings, each with
# its own answer (same position in the second list), four follow-ups and four closings that
# fit after any of them, and a few words that change (a day, a time, a number). `_talks`
# draws whole dialogues from them, so a search in Messages shows different lines in different
# conversations instead of one line many times over.
TALK = {
    "pt": {
        "slots": {
            "dia": ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"],
            "hora": ["8h", "9h", "10h30", "14h", "17h30", "19h"],
            "n": ["oito", "dez", "doze", "quinze"],
            "cap": ["três", "cinco", "sete", "nove"],
            "mes": ["março", "maio", "agosto", "outubro"],
        },
        "subjects": [
            (["Vai ter jogo na quadra {dia}?", "Quem confirma o vôlei de {dia}?",
              "A quadra está reservada para {dia} às {hora}?", "Alguém leva a rede nova {dia}?"],
             ["Confirmado, {dia} às {hora} na quadra de sempre.", "Está de pé! Já somos {n} na lista.",
              "Sim, reservei a quadra para {dia} às {hora}.", "Eu levo, e a previsão é de tempo firme."],
             ["Levo a bola e água para todo mundo.", "Chego uns dez minutos antes para montar a rede.",
              "Posso dar carona para quem vem do centro.", "Depois do jogo tem o lanche de sempre?"],
             ["Fechado, até {dia}!", "Combinado, nos vemos na quadra.", "Perfeito, aviso o resto do grupo.",
              "Boa! Não esqueçam o protetor solar."]),
            (["Já terminou o livro deste mês do clube?", "O que achou do capítulo {cap} do livro do clube?",
              "O encontro do clube de leitura continua {dia}?", "Qual vai ser a próxima leitura do clube?"],
             ["Estou no capítulo {cap}, não consigo largar.", "Gostei muito, principalmente do final dessa parte.",
              "Continua {dia} às {hora}, na casa de sempre.", "Ainda estou em dúvida entre dois títulos."],
             ["Anotei três trechos para a gente discutir.", "Levo o bolo desta vez.",
              "Posso emprestar o meu exemplar depois.", "A tradução nova ficou bem melhor que a antiga."],
             ["Ótimo, conversamos melhor {dia}.", "Combinado, até o encontro!", "Boa, me avisa quando terminar.",
              "Perfeito, mando a lista para o grupo."]),
            (["A versão nova entrou no ar sem erro?", "Conseguiu revisar a mudança que mandei {dia}?",
              "A reunião de planejamento fica para {dia} às {hora}?", "Os testes passaram depois do ajuste?"],
             ["Entrou, e o tempo de resposta caiu bastante.", "Revisei, deixei {n} comentários pequenos.",
              "Fica para {dia} às {hora}, na sala de sempre.", "Passaram todos, só faltou atualizar a documentação."],
             ["Atualizo o cronograma ainda hoje.", "Amanhã cedo eu olho os registros com calma.",
              "Vale escrever um resumo curto para a equipe.", "Deixei as anotações na pasta do projeto."],
             ["Ótimo trabalho, obrigado!", "Combinado, seguimos assim.", "Perfeito, falamos {dia}.",
              "Boa, qualquer coisa me chama."]),
            (["Vocês vêm para o almoço de {dia}?", "Que horas vocês chegam {dia}?",
              "Já decidiram a data da viagem em família?", "Quem leva a sobremesa {dia}?"],
             ["Vamos sim, chegamos por volta das {hora}.", "Estamos saindo cedo, levamos a sobremesa.",
              "Pensamos na segunda semana de {mes}.", "Deixa comigo, faço aquele pudim."],
             ["As crianças estão contando os dias.", "Levo também as fotos da última viagem.",
              "A vó perguntou se alguém precisa de carona.", "Reservei a mesa grande da varanda."],
             ["Que bom, um beijo grande!", "Perfeito, até {dia}.", "Combinado, aviso todo mundo.",
              "Maravilha, estamos esperando vocês."]),
            (["Viu o aviso da manutenção do elevador de {dia}?", "A assembleia do condomínio ficou para {dia}?",
              "O pintor confirmou o começo da obra?", "Sabe se a água volta ainda hoje?"],
             ["Vi, vai ser das {hora} até o meio-dia.", "Ficou para {dia} às {hora}, no salão.",
              "Confirmou, começa na semana que vem.", "O síndico disse que volta até o fim da tarde."],
             ["Vou subir as compras antes disso.", "Preciso pedir uma cópia da ata.",
              "O orçamento veio um pouco acima do esperado.", "Deixei um recado na portaria."],
             ["Obrigado por avisar!", "Combinado, nos vemos lá.", "Boa, qualquer novidade eu conto.",
              "Perfeito, tomara que acabe logo."]),
            (["O artigo foi aceito na oficina?", "Conseguiu rodar o experimento de novo?",
              "O seminário do laboratório é {dia} às {hora}?", "Já mandou a versão revisada para os coautores?"],
             ["Foi aceito, com pequenas correções!", "Rodei, e os números ficaram estáveis.",
              "É sim, {dia} às {hora}, na sala do segundo andar.", "Mando até {dia}, falta revisar as tabelas."],
             ["Os revisores pediram mais um gráfico.", "Guardei os dados na pasta compartilhada.",
              "Posso apresentar os resultados na próxima reunião.", "Vale comemorar depois do seminário."],
             ["Que notícia boa, parabéns!", "Ótimo, seguimos {dia}.", "Perfeito, obrigado pela ajuda.",
              "Combinado, até a reunião."]),
            (["O encontro da comunidade continua {dia}?", "Quem vai apresentar na oficina de {mes}?",
              "Já abriram as inscrições para a oficina?", "Sobrou vaga na mesa de {dia}?"],
             ["Continua, {dia} às {hora}, no espaço de sempre.", "Ainda estamos fechando a lista, já são {n} propostas.",
              "Abrem {dia}, mando o endereço no grupo.", "Sobrou, coloco o seu nome na lista."],
             ["Preparei uma apresentação curta sobre o projeto.", "Levo os adesivos novos.",
              "Vai ter transmissão para quem está longe.", "Precisamos de mais uma pessoa para a recepção."],
             ["Boa, conto com você!", "Combinado, até {dia}.", "Perfeito, divulgo ainda hoje.",
              "Ótimo, obrigado por organizar."]),
            (["Faz tempo que a gente não toma um café.", "Você está livre {dia} depois das {hora}?",
              "Lembrei de você hoje, como estão as coisas?", "Vamos marcar aquele almoço que ficou para depois?"],
             ["Verdade, {dia} eu consigo.", "Estou sim, {dia} às {hora} fica ótimo.",
              "Tudo bem por aqui, com saudade de conversar.", "Vamos! Esta semana está mais tranquila."],
             ["Conheço um lugar novo perto da praça.", "Tenho novidades para contar.",
              "Levo o livro que prometi emprestar.", "Pode ser no lugar de sempre."],
             ["Combinado, nos vemos lá!", "Fechado, até {dia}.", "Que bom, mal posso esperar.",
              "Perfeito, te mando mensagem antes."]),
        ],
    },
    "en": {
        "slots": {
            "dia": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
            "hora": ["8am", "9am", "10:30", "2pm", "5:30", "7pm"],
            "n": ["eight", "ten", "twelve", "fifteen"],
            "cap": ["three", "five", "seven", "nine"],
            "mes": ["March", "May", "August", "October"],
        },
        "subjects": [
            (["Is the game on at the court on {dia}?", "Who's in for volleyball on {dia}?",
              "Is the court booked for {dia} at {hora}?", "Can someone bring the new net on {dia}?"],
             ["Confirmed, {dia} at {hora} on the usual court.", "It's on! Already {n} of us on the list.",
              "Yes, I booked the court for {dia} at {hora}.", "I will, and the forecast looks dry."],
             ["I'll bring the ball and water for everyone.", "I'll get there ten minutes early to set up the net.",
              "I can give a lift to anyone coming from the centre.", "Are we having the usual snack after the game?"],
             ["Done, see you on {dia}!", "Sounds good, see you at the court.", "Perfect, I'll tell the rest of the group.",
              "Great! Don't forget sunscreen."]),
            (["Have you finished this month's book for the club?", "What did you think of chapter {cap} of the club book?",
              "Is the book club still meeting on {dia}?", "What is the club reading next?"],
             ["I'm on chapter {cap} and can't put it down.", "I liked it a lot, especially the end of that part.",
              "Still on, {dia} at {hora}, at the usual house.", "I'm still torn between two titles."],
             ["I marked three passages for us to discuss.", "I'll bring the cake this time.",
              "I can lend you my copy afterwards.", "The new translation reads much better than the old one."],
             ["Great, let's talk properly on {dia}.", "Sounds good, see you at the meeting!",
              "Nice, let me know when you finish.", "Perfect, I'll send the list to the group."]),
            (["Did the new version go live without errors?", "Did you get to review the change I sent on {dia}?",
              "Is the planning meeting on {dia} at {hora}?", "Did the tests pass after the fix?"],
             ["It did, and response times dropped a lot.", "I did, and left {n} small comments.",
              "Yes, {dia} at {hora}, in the usual room.", "All of them passed; only the documentation is missing."],
             ["I'll update the schedule later today.", "I'll go through the logs calmly tomorrow morning.",
              "It's worth writing a short summary for the team.", "I left my notes in the project folder."],
             ["Great work, thank you!", "Sounds good, let's carry on like this.", "Perfect, we'll talk on {dia}.",
              "Nice, call me if anything comes up."]),
            (["Are you coming for lunch on {dia}?", "What time do you arrive on {dia}?",
              "Have you settled the date for the family trip?", "Who is bringing dessert on {dia}?"],
             ["We are, we'll be there around {hora}.", "We're leaving early and bringing dessert.",
              "We were thinking of the second week of {mes}.", "Leave it to me, I'll make that pudding."],
             ["The children are counting the days.", "I'll bring the photos from the last trip too.",
              "Grandma asked if anyone needs a lift.", "I booked the big table on the terrace."],
             ["Lovely, big hug!", "Perfect, see you on {dia}.", "Sounds good, I'll let everyone know.",
              "Wonderful, we'll be waiting for you."]),
            (["Did you see the notice about the lift maintenance on {dia}?", "Is the residents' meeting set for {dia}?",
              "Did the painter confirm when the work starts?", "Do you know if the water is back today?"],
             ["I did, it's from {hora} until noon.", "It's set for {dia} at {hora}, in the hall.",
              "He did, it starts next week.", "The manager said it's back by late afternoon."],
             ["I'll carry the shopping up before then.", "I need to ask for a copy of the minutes.",
              "The estimate came in a little above what we expected.", "I left a note with the doorman."],
             ["Thanks for the heads-up!", "Sounds good, see you there.", "Nice, I'll tell you if anything changes.",
              "Perfect, let's hope it ends soon."]),
            (["Was the paper accepted at the workshop?", "Did you manage to run the experiment again?",
              "Is the lab seminar on {dia} at {hora}?", "Have you sent the revised version to the co-authors?"],
             ["It was accepted, with minor corrections!", "I did, and the numbers held steady.",
              "It is, {dia} at {hora}, in the room on the second floor.", "I'll send it by {dia}; the tables still need a pass."],
             ["The reviewers asked for one more chart.", "I saved the data in the shared folder.",
              "I can present the results at the next meeting.", "We should celebrate after the seminar."],
             ["What good news, congratulations!", "Great, we'll continue on {dia}.", "Perfect, thanks for the help.",
              "Sounds good, see you at the meeting."]),
            (["Is the community meetup still on for {dia}?", "Who is presenting at the {mes} workshop?",
              "Has sign-up for the workshop opened yet?", "Is there a seat left at the {dia} table?"],
             ["Still on, {dia} at {hora}, at the usual place.", "We're still closing the list, {n} proposals so far.",
              "It opens on {dia}; I'll post the address in the group.", "There is, I'll put your name on the list."],
             ["I prepared a short talk about the project.", "I'll bring the new stickers.",
              "There will be a stream for those far away.", "We need one more person at the welcome desk."],
             ["Nice, I'm counting on you!", "Sounds good, see you on {dia}.", "Perfect, I'll spread the word today.",
              "Great, thanks for organising."]),
            (["It's been a while since we had coffee.", "Are you free on {dia} after {hora}?",
              "I thought of you today, how are things?", "Shall we book that lunch we keep putting off?"],
             ["True, {dia} works for me.", "I am, {dia} at {hora} is great.",
              "All well here, and missing our talks.", "Let's! This week is calmer."],
             ["I know a new place near the square.", "I have news to tell you.",
              "I'll bring the book I promised to lend you.", "The usual place is fine."],
             ["Sounds good, see you there!", "Done, see you on {dia}.", "Lovely, I can't wait.",
              "Perfect, I'll message you beforehand."]),
        ],
    },
}
TALKS_PER_SUBJECT = 40


def _talks(lang: str, per_subject: int = TALKS_PER_SUBJECT) -> list[list[str]]:
    """Whole dialogues drawn from TALK, the same ones on every run: an opening with its answer,
    a follow-up and a closing, and one value for each changing word, kept through the four
    lines of a dialogue."""
    rnd = random.Random(f"talk-{lang}")
    slots, made = TALK[lang]["slots"], []
    for openings, answers, follow_ups, closings in TALK[lang]["subjects"]:
        seen: set[tuple[str, ...]] = set()
        while len(seen) < per_subject:
            words = {name: rnd.choice(values) for name, values in slots.items()}
            which = rnd.randrange(len(openings))
            lines = (openings[which], answers[which], rnd.choice(follow_ups), rnd.choice(closings))
            seen.add(tuple(line.format(**words) for line in lines))
        made.extend(list(lines) for lines in sorted(seen))
    return made


for _lang in DIALOGUES:   # the twelve written by hand stay first, in their places
    DIALOGUES[_lang] = DIALOGUES[_lang] + _talks(_lang)

EMAIL_THREADS = {
    "pt": [
        ("Revisão do cronograma de entrega", [
            "Segue a proposta atualizada com as etapas do próximo trimestre para alinharmos antes de sexta.",
            "Li o documento com calma. A divisão das duas primeiras fases ficou excelente; sugeri apenas um ajuste na semana de testes.",
            "Perfeito, incorporei sua sugestão na tabela final. Obrigado pela leitura atenta!",
        ]),
        ("Notas do encontro do clube de leitura", [
            "Reuni os trechos que comentamos ontem sobre o romance e a lista de sugestões para o mês que vem.",
            "Adorei o resumo! Meu voto vai para o segundo livro da lista, faz anos que quero ler.",
            "Já temos maioria para ele então — aviso o pessoal no grupo hoje à noite.",
        ]),
        ("Roteiro e hospedagem da viagem em família", [
            "Conferi a disponibilidade das duas casas na serra para o feriado; seguem os valores e as fotos.",
            "A segunda casa tem varanda maior e fica perto da trilha. Por nós podemos reservar essa!",
            "Reserva confirmada! Mando o endereço certinho e a lista do mercado na semana que vem.",
        ]),
        ("Artigo em conjunto para o simpósio", [
            "Anexei a versão revisada da seção de metodologia com os gráficos novos que rodamos no laboratório.",
            "Os gráficos deixaram a comparação muito mais nítida. Fiz pequenas correções nas referências bibliográficas.",
            "Submetido dentro do prazo! Agora é torcer pelos pareceres.",
        ]),
        ("Orçamento e plantas da reforma", [
            "Envio o detalhamento da marcenaria da biblioteca e o cronograma estimado de montagem.",
            "Gostei bastante do desenho das prateleiras altas. Podemos confirmar a medição para terça às 10h?",
            "Terça às 10h está ótimo, levo as amostras de madeira para escolhermos juntos.",
        ]),
        ("Convite para mesa na oficina de dados abertos", [
            "Estamos montando a programação da oficina deste semestre e adoraríamos contar com um relato seu sobre arquivos locais.",
            "Fico muito feliz com o convite! Tenho disponibilidade no sábado de manhã.",
            "Maravilha, incluímos sua fala na abertura de sábado às 10h30.",
        ]),
        (" Relatório editorial e provas do livro".strip(), [
            "Seguem as provas diagramadas dos capítulos 1 a 5 para conferência final antes da gráfica.",
            "Encontrei apenas duas gralhas nas notas de rodapé da página 42; o restante está impecável.",
            "Corrigido no arquivo mestre! Seguimos para impressão na segunda-feira.",
        ]),
        ("Ata da assembleia do condomínio", [
            "Compartilho o resumo das decisões sobre a pintura da fachada e a reforma do jardim interno.",
            "Obrigado por organizar os pontos com tanta clareza, ajudou quem não pôde ficar até o fim.",
        ]),
        ("Notícias e mudança de endereço", [
            "Passando para contar que mudamos de bairro no mês passado e deixar nosso endereço novo para quando vierem à cidade.",
            "Que alegria receber notícias suas! Vou a trabalho no mês que vem e faço questão de jantar com vocês.",
            "Vai ser ótimo rever você, nossa casa já está de portas abertas!",
        ]),
        ("Documentos para fechamento anual", [
            "Encaminho os comprovantes organizados por mês para a declaração deste ano.",
            "Tudo recebido em ordem, até quinta-feira envio a minuta para sua conferência.",
        ]),
    ],
    "en": [
        ("Updated delivery schedule for next quarter", [
            "Attached is the revised plan for next quarter so we can align before Friday's review.",
            "Went through it carefully — splitting the first two phases makes the rollout much safer. I only suggested one tweak to the testing week.",
            "Folded your suggestion into the final table. Thanks for the sharp eye!",
        ]),
        ("Notes from last night's book club", [
            "Here are the passages we highlighted yesterday along with the three nominations for next month.",
            "Loved reading these back! Put my vote down for the second novel on the list — it's been on my shelf all year.",
            "That gives it a clear majority — I'll post the pick in the group chat tonight.",
        ]),
        ("Cottage options for the family holiday", [
            "Checked availability on the two countryside cottages for the long weekend; rates and photos below.",
            "The second house has the bigger garden and sits right by the footpath. Let's book that one!",
            "All booked! I'll circulate directions and the shopping list next week.",
        ]),
        ("Joint paper draft for the symposium", [
            "Here is the revised methodology section with the new plots from this week's lab runs.",
            "The new figures make the comparison crystal clear. I tightened the abstract and fixed two citations.",
            "Submitted ahead of the deadline! Fingers crossed for the reviews.",
        ]),
        ("Library shelving drawings and quote", [
            "Sharing the updated joinery drawings for the study shelves along with the installation timeline.",
            "The upper shelf proportions look spot on. Could we confirm site measurements for Tuesday at 10am?",
            "Tuesday at 10am is in my diary — I'll bring the timber samples along.",
        ]),
        ("Invitation to speak at the Open Data Workshop", [
            "We're putting together this term's workshop programme and would love a short talk from you on local-first archives.",
            "Delighted to join! Saturday morning works very well for me.",
            "Wonderful — we've pencilled you in for the Saturday 10:30am opening session.",
        ]),
        ("Page proofs for chapters 1 to 5", [
            "Please find the typeset proofs for chapters 1 through 5 for a final check before we go to print.",
            "Spotted only two small typos in the footnotes on page 42; everything else looks crisp.",
            "Fixed in the master file! Heading to press on Monday morning.",
        ]),
        ("Minutes from the residents' meeting", [
            "Sharing a brief summary of last night's decisions on courtyard planting and exterior repainting.",
            "Thanks for writing this up so clearly — very helpful for those of us travelling this week.",
        ]),
        ("Life update and our new address", [
            "Writing with a long-overdue catch-up: we moved across town last month and wanted you to have our new address whenever you visit.",
            "So lovely to hear from you! I'm actually in town on the 18th next month and would love to take you both to dinner.",
            "That makes our week — let's lock in the 18th!",
        ]),
        ("Annual tax receipts and summary", [
            "Forwarding the monthly statements and receipts organised for this year's return.",
            "Received in good order — I'll send the draft return over by Thursday afternoon for review.",
        ]),
    ],
}

SHOWCASE_TOPICS = {
    "pt": [
        ("engenharia de software e arquitetura", ("equipe", "socio", "colega")),
        ("livros, leitura e edição", ("amigo", "colega", "academico")),
        ("pesquisa em redes e sistemas", ("academico", "equipe")),
        ("família, viagens e encontros", ("familia", "romance", "amigo")),
        ("projetos editoriais e escrita", ("colega", "amigo", "negocios")),
        ("esporte e vôlei de fim de semana", ("amigo",)),
        ("dados abertos e software livre", ("academico", "equipe", "colega", "amigo")),
        ("vida no condomínio e reforma", ("conhecido", "prestador", "familia")),
        ("contratos, contabilidade e gestão", ("socio", "prestador", "negocios")),
        ("saúde e rotina", ("familia", "prestador", "amigo")),
    ],
    "en": [
        ("software engineering and architecture", ("equipe", "socio", "colega")),
        ("books, reading and publishing", ("amigo", "colega", "academico")),
        ("networking and systems research", ("academico", "equipe")),
        ("family, travel and gatherings", ("familia", "romance", "amigo")),
        ("editorial projects and essays", ("colega", "amigo", "negocios")),
        ("weekend sports and volleyball", ("amigo",)),
        ("open data and free software", ("academico", "equipe", "colega", "amigo")),
        ("building life and home renovation", ("conhecido", "prestador", "familia")),
        ("contracts, accounting and operations", ("socio", "prestador", "negocios")),
        ("health and daily routines", ("familia", "prestador", "amigo")),
    ],
}


def _story_text(lang: str, p: dict, first_year: int, peak_year: int, last_year: int, close_state: str) -> str:
    arch = p["arch"]
    sphere = p.get("sphere_label") or ""
    org = p.get("org") or ("Aurora Sistemas" if lang == "pt" else "Aurora Systems")
    if lang == "pt":
        opening = {
            "familia": f"Vocês se falam com constância desde {first_year}, começando por e-mails longos nos primeiros anos e passando para conversas quase diárias no WhatsApp e no Signal.",
            "romance": f"A história de vocês nos registros começa em {first_year} e ganha ritmo diário a partir de {peak_year}, atravessando viagens, mudanças de casa e planos compartilhados.",
            "socio": f"Começaram a trabalhar lado a lado em {first_year} na fundação e crescimento da {org}, com trocas intensas sobre produto, equipe e decisões estratégicas especialmente por volta de {peak_year}.",
            "equipe": f"Trabalharam juntos em {org} a partir de {first_year}, dividindo cronogramas de lançamento, revisões técnicas e conversas frequentes no grupo {sphere or org}.",
            "colega": f"A convivência começou em {first_year} em torno de {sphere or org}, combinando projetos editoriais, revisões de texto e conversas sobre livros e tecnologia.",
            "academico": f"Conheceram-se em {first_year} nas atividades de pesquisa ({sphere or org}), colaborando em seminários, experimentos e submissões de artigos com pico em {peak_year}.",
            "amigo": f"Amizade registrada desde {first_year}{f', ligada ao círculo de {sphere}' if sphere else ''}, atravessando mudanças de fase, encontros de fim de semana e viagens.",
            "negocios": f"Parceria profissional iniciada em {first_year} ligada a projetos com {org}, com alinhamentos objetivos por e-mail e mensagens rápidas.",
            "prestador": f"Contato recorrente desde {first_year} para acompanhamento profissional ({org}), sempre em tom cordial e direto nos agendamentos e entregas.",
        }.get(arch, f"Conversas registradas desde {first_year}{f', ligadas a {sphere}' if sphere else ''}, alternando e-mails e mensagens diretas ao longo dos anos.")

        middle = {
            "familia": f"Entre {first_year} e {last_year}, aparecem almoços de domingo, organização de feriados em família, fotos de viagens e ajuda mútua nas pequenas decisões da rotina.",
            "romance": f"Ao longo de {first_year}–{last_year}, as mensagens misturam o cuidado cotidiano, roteiros de férias, leituras comentadas e a convivência com o grupo da família.",
            "socio": f"Mesmo depois do ciclo mais intenso de operação em {peak_year}, a relação evoluiu para conversas francas sobre novos projetos, leituras e encontros pessoais.",
            "equipe": f"O período mais movimentado foi por volta de {peak_year}, quando vocês alinhavam entregas semanais, migrações de sistema e retrospectivas da equipe.",
            "colega": f"Por volta de {peak_year}, trocaram dezenas de provas, sugestões de leitura e notas de reunião, mantendo um diálogo leve e colaborativo.",
            "academico": f"Nos anos em torno de {peak_year}, dividiram revisões bibliográficas, tabelas de resultados e convites para oficinas e bancas.",
            "amigo": f"Nos anos de maior frequência (como {peak_year}), vocês dividiram dicas de livros, partidas de domingo, cafés improvisados e notícias da vida pessoal.",
            "negocios": f"As trocas concentraram-se em propostas, revisões de escopo e entregas bem-sucedidas, sobretudo em {peak_year}.",
            "prestador": f"Em {peak_year} houve uma sequência mais próxima de consultas, documentos e acompanhamentos concluídos sem pendências.",
        }.get(arch, f"O volume maior de trocas apareceu por volta de {peak_year}, combinando recados práticos e conversas de atualização.")

        if close_state == "proximos":
            closing = f"A relação segue muito próxima e ativa em {last_year}, com conversas frequentes e resposta rápida dos dois lados."
        elif close_state == "presentes":
            closing = f"Vocês mantêm contato regular e caloroso até {last_year}, retomando o fio da conversa com naturalidade a cada poucas semanas."
        else:
            closing = f"Depois do ciclo intenso até {peak_year}, o ritmo desacelerou; os últimos registros são de {last_year}, deixando espaço para uma retomada amigável."
        return f"{opening}\n\n{middle}\n\n{closing}"

    opening = {
        "familia": f"You have been in steady touch since {first_year}, moving from long early emails to warm, almost daily exchanges on WhatsApp and Signal.",
        "romance": f"Your shared correspondence begins in {first_year} and settles into a daily rhythm around {peak_year}, spanning trips, home projects, and everyday life.",
        "socio": f"You began working side by side in {first_year} building {org}, trading intense notes on product strategy, hiring, and operations especially around {peak_year}.",
        "equipe": f"You worked together at {org} starting in {first_year}, coordinating releases, technical reviews, and team threads in {sphere or org}.",
        "colega": f"Your connection goes back to {first_year} around {sphere or org}, blending editorial projects, draft reviews, and conversations about books and ideas.",
        "academico": f"You met in {first_year} through research seminars ({sphere or org}), collaborating on experiments, reading lists, and joint papers peaking in {peak_year}.",
        "amigo": f"A friendship on record since {first_year}{f', rooted in {sphere}' if sphere else ''}, carrying across city moves, weekend games, and unhurried catch-ups.",
        "negocios": f"A professional collaboration dating back to {first_year} around {org}, marked by clear project proposals and follow-ups.",
        "prestador": f"Trusted professional contact since {first_year} ({org}), with straightforward scheduling, documents, and advice.",
    }.get(arch, f"Correspondence on record since {first_year}{f' around {sphere}' if sphere else ''}, spanning email threads and direct messages.")

    middle = {
        "familia": f"Across {first_year}–{last_year}, Sunday lunches, holiday cottage plans, family group news, and everyday mutual support run through the whole archive.",
        "romance": f"Between {first_year} and {last_year}, your threads weave together travel plans, book notes, home renovations, and shared time with family and close friends.",
        "socio": f"After the busiest operational stretch around {peak_year}, the day-to-day sprint threads gave way to candid catch-ups and advice on new ventures.",
        "equipe": f"Contact peaked around {peak_year} during major product launches, architecture reviews, and late-evening deployment rehearsals.",
        "colega": f"Around {peak_year} you traded chapter proofs, workshop invitations, and thoughtful feedback with an easy collaborative cadence.",
        "academico": f"During the active stretch around {peak_year}, you shared methodology notes, evaluation plots, and symposium submissions.",
        "amigo": f"Through peak years like {peak_year}, you swapped book recommendations, court bookings, coffee dates, and long life updates.",
        "negocios": f"Exchanges centred on project scopes, deliverables, and timely reviews, most actively in {peak_year}.",
        "prestador": f"Activity clustered around {peak_year} with a series of smooth consultations and completed work.",
    }.get(arch, f"Your busiest exchanges happened around {peak_year}, mixing practical coordination with friendly catch-ups.")

    if close_state == "proximos":
        closing = f"The relationship remains very close and active in {last_year}, with regular back-and-forth across channels."
    elif close_state == "presentes":
        closing = f"You stay in warm, regular contact through {last_year}, picking conversations right back up every few weeks."
    else:
        closing = f"Since the busy chapter around {peak_year}, exchanges have grown quieter, with the latest messages in {last_year}."
    return f"{opening}\n\n{middle}\n\n{closing}"


def generate_showcase(out: Path, n_people: int = SHOWCASE_PEOPLE, seed: int = 7,
                      quiet: bool = False, lang: str = "pt", on_progress=None) -> dict:
    """Build the showcase synthetic archive at `out` in `lang` ('pt' or 'en')."""
    from . import circles, closeness, db, demo as base_demo, identity, lists, memoria, paths
    from . import people as people_mod, relations, roles_estimate, settings, text_index

    def report(done: int, total: int, detail: str) -> None:
        if on_progress is not None:
            on_progress(done, total, detail)

    if lang not in ("pt", "en"):
        lang = "pt"

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{out}{suffix}").unlink(missing_ok=True)

    paths.DB = db.DB = out
    settings.save({
        "language": lang,
        "interface_language": lang,
        "default_region": base_demo.REGION[lang],
        "data_languages": [lang],
    })

    report(0, 6, "people")
    rnd = random.Random(seed ^ 0x5A0C45E)
    scale = max(0.65, min(1.5, n_people / SHOWCASE_PEOPLE))

    def sz(base_n: int, lo: int = 6, hi: int = 58) -> int:
        return max(lo, min(hi, round(base_n * scale)))

    # Unique full-name generator so no accidental duplicate candidates pollute Review.
    firsts = FIRST_POOL[lang]
    lasts = LAST_POOL[lang]
    family_surname = "Prado" if lang == "pt" else "Morgan"
    used_names: set[str] = set()
    used_first_in_family: set[str] = set()

    def fresh_name(is_family: bool = False) -> tuple[str, str, str]:
        for _ in range(5000):
            f = rnd.choice(firsts)
            if is_family and rnd.random() < 0.72 and f not in used_first_in_family:
                l = family_surname
            else:
                l = rnd.choice(lasts)
                if l == family_surname:
                    continue
            if lang == "pt" and not is_family and rnd.random() < 0.22:
                mid = rnd.choice(lasts)
                if mid not in (l, family_surname):
                    l = f"{mid} {l}"
            full = f"{f} {l}"
            key = identity.norm_name(full)
            if key not in used_names:
                used_names.add(key)
                if l == family_surname:
                    used_first_in_family.add(f)
                return full, f, l
        raise RuntimeError("exhausted name pool")

    # Spheres definition: (key, pt_title, en_title, source, y0, y1, count, arch_choices, org_tuple)
    spheres_spec = [
        ("familia", "Família Prado", "Morgan Family", "whatsapp", 2012, 2026, sz(11, 8, 16),
         ["familia"], None),
        ("escola", "Colégio São Bento 92", "Oakridge High 92", "whatsapp", 2014, 2026, sz(16, 10, 26),
         ["amigo", "amigo", "conhecido"], None),
        ("eng96", "Turma Engenharia 96", "Engineering Class of 96", "whatsapp", 2013, 2026, sz(26, 16, 40),
         ["amigo", "amigo", "colega"], None),
        ("lab", "Laboratório de Redes", "Networks Lab", "telegram", 2014, 2024, sz(17, 11, 28),
         ["academico"], ("universidade-exemplo.example" if lang == "pt" else "example-university.example",
                         "Universidade Exemplo" if lang == "pt" else "Example University")),
        ("aurora", "Aurora — Produto e Engenharia", "Aurora — Product & Engineering", "whatsapp", 2009, 2019, sz(28, 18, 42),
         ["socio", "equipe", "equipe", "equipe", "equipe"],
         ("aurora.example", "Aurora Sistemas" if lang == "pt" else "Aurora Systems")),
        ("horizonte", "Editora Horizonte — Redação", "Horizon Press — Editorial", "signal", 2018, 2026, sz(19, 12, 30),
         ["colega", "colega", "equipe", "negocios"],
         ("horizonte.example" if lang == "pt" else "horizonpress.example",
          "Editora Horizonte" if lang == "pt" else "Horizon Press")),
        ("volei", "Vôlei de domingo", "Sunday volleyball", "whatsapp", 2017, 2026, sz(15, 9, 24),
         ["amigo", "amigo", "conhecido"], None),
        ("clube", "Clube de leitura", "Book club", "signal", 2019, 2026, sz(9, 6, 15),
         ["amigo"], None),
        ("condominio", "Condomínio Jardim", "Garden Building", "whatsapp", 2019, 2026, sz(27, 16, 42),
         ["conhecido", "conhecido", "prestador"], None),
        ("comunidade", "Comunidade Código Aberto", "Open Source Community", "whatsapp", 2016, 2026, sz(27, 17, 42),
         ["amigo", "colega", "academico", "conhecido"], None),
        ("dados", "Oficina de Dados Abertos", "Open Data Workshop", "telegram", 2019, 2026, sz(19, 12, 30),
         ["academico", "colega", "amigo"], None),
        ("farol", "Seminário do Farol", "Lighthouse Fellows", "whatsapp", 2015, 2023, sz(8, 6, 14),
         ["academico", "colega"], None),
    ]

    people: list[dict] = []
    sphere_members: dict[str, list[dict]] = {k: [] for k, *_ in spheres_spec}

    def add_person(arch: str, sphere_key: str | None = None, sphere_label: str = "",
                   org_domain: str | None = None, org_name: str = "") -> dict:
        idx = len(people)
        full, first, last = fresh_name(is_family=(arch == "familia"))
        if arch == "familia":
            y0 = rnd.randint(1998, 2005)
            periods = [(y0, 2026, rnd.uniform(28, 72))]
        elif arch == "romance":
            if not any(x["arch"] == "romance" for x in people):
                y0, periods = 2014, [(2014, 2026, 220.0)]
            else:
                y0, periods = 2002, [(2002, 2007, 120.0), (2008, 2012, 5.0)]
        elif arch == "socio":
            y0 = 2008
            periods = [(2008, 2017, rnd.uniform(55, 95)), (2018, 2026, rnd.uniform(10, 26))]
        elif arch == "equipe":
            y0 = rnd.randint(2009, 2018)
            end = min(2026, y0 + rnd.randint(3, 8))
            periods = [(y0, end, rnd.uniform(18, 48))] + ([(end + 1, 2026, rnd.uniform(2, 8))] if end < 2026 and rnd.random() < 0.45 else [])
        elif arch == "colega":
            y0 = rnd.randint(2016, 2022)
            periods = [(y0, 2026, rnd.uniform(14, 44))]
        elif arch == "academico":
            y0 = rnd.randint(2001, 2016)
            end = min(2026, y0 + rnd.randint(4, 10))
            periods = [(y0, end, rnd.uniform(10, 34))] + ([(min(2025, end + 1), 2026, rnd.uniform(3, 12))] if rnd.random() < 0.4 else [])
        elif arch == "amigo":
            y0 = rnd.randint(1998, 2016)
            if rnd.random() < 0.62:
                periods = [(y0, 2026, rnd.uniform(12, 46))]
            else:
                end = rnd.randint(max(y0 + 3, 2009), 2021)
                periods = [(y0, end, rnd.uniform(22, 55)), (end + 1, 2026, rnd.uniform(0.8, 3.0))]
        elif arch == "negocios":
            y0 = rnd.randint(2015, 2023)
            periods = [(y0, 2026, rnd.uniform(5, 18))]
        elif arch == "prestador":
            y0 = rnd.randint(2010, 2023)
            periods = [(y0, min(2026, y0 + rnd.randint(2, 9)), rnd.uniform(4, 14))]
        else:
            y0 = rnd.randint(2000, 2024)
            periods = [(y0, min(2026, y0 + rnd.randint(1, 5)), rnd.uniform(1.5, 7.0))]

        local = f"{base_demo.slug(first)}.{base_demo.slug(last).replace('.', '')}"
        email = f"{local}@{rnd.choice(MAIL_DOMAINS[lang])}"
        work_email = f"{local}@{org_domain}" if org_domain else None
        old_email = (f"{base_demo.slug(first)}{rnd.randint(10, 99)}@{rnd.choice(base_demo.OLD_DOMAINS)}"
                     if y0 <= 2005 and rnd.random() < 0.35 else None)
        cc = "55" if lang == "pt" else "44"
        has_phone = arch != "conhecido" or sphere_key is not None or rnd.random() < 0.55
        phone = f"+{cc}{rnd.randint(11, 89)}9{10000000 + idx * 7919 % 89999999:08d}" if has_phone else None
        apps = set()
        if phone:
            apps.add("whatsapp")
            if sphere_key in ("clube", "horizonte", "familia") or (arch in ("familia", "romance", "amigo", "colega") and rnd.random() < 0.45):
                apps.add("signal")
            if sphere_key in ("lab", "dados") or rnd.random() < 0.25:
                apps.add("telegram")
        titles_table = base_demo.TITLES if lang == "pt" else base_demo.EN["titles"]
        extra_titles = {
            "colega": ["Editora", "Editor", "Redatora", "Coordenador editorial", "Pesquisadora"] if lang == "pt"
            else ["Senior editor", "Managing editor", "Commissioning editor", "Editorial lead", "Writer"],
            "negocios": ["Diretora comercial", "Consultor", "Produtora", "Sócio"] if lang == "pt"
            else ["Account director", "Partner", "Producer", "Principal consultant"],
        }
        title_pool = titles_table.get(arch) or extra_titles.get(arch) or [""]
        city, country = rnd.choice(CITIES[lang])
        p = {
            "i": idx,
            "arch": arch,
            "lang": lang,
            "name": full,
            "first": first,
            "last": last,
            "periods": periods,
            "email": email,
            "work_email": work_email,
            "old_email": old_email,
            "emails": [e for e in (old_email, work_email, email) if e],
            "phone": phone,
            "apps": apps,
            "linkedin": (f"{base_demo.slug(full).replace('.', '-')}-{100 + idx}"
                         if arch in ("socio", "equipe", "colega", "academico", "negocios", "amigo") and rnd.random() < 0.65
                         else None),
            "facebook": f"{base_demo.slug(full)}.{100 + idx}" if rnd.random() < 0.35 else None,
            "twitter": f"{base_demo.slug(first)}{base_demo.slug(last).split('.')[0]}{idx % 90 + 10}"[:15]
            if rnd.random() < 0.2 else None,
            "city": city,
            "country": country,
            "title": rnd.choice(title_pool),
            "org": org_name,
            "birthday": f"{rnd.randint(1952, 1996)}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}",
            "in_agenda": arch in ("familia", "romance", "amigo", "socio", "colega", "prestador") or rnd.random() < 0.45,
            "sphere": sphere_key,
            "sphere_label": sphere_label,
        }
        people.append(p)
        if sphere_key:
            sphere_members[sphere_key].append(p)
        return p

    # Partner (in family group too) + former partner (not in family group).
    partner = add_person("romance", "familia", "Família Prado" if lang == "pt" else "Morgan Family")
    _ex_partner = add_person("romance", None, "")

    # Populate every sphere with dedicated members.
    for key, pt_title, en_title, _src, _y0, _y1, count, archs, org_info in spheres_spec:
        label = pt_title if lang == "pt" else en_title
        dom, oname = org_info if org_info else (None, "")
        already = len(sphere_members[key])
        for k in range(max(0, count - already)):
            arch = "socio" if key == "aurora" and k < 4 else rnd.choice(archs)
            add_person(arch, key, label, org_domain=dom, org_name=oname)

    # Deliberate sub-circle bridges (5 shared between eng96 & lab -> University world;
    # 6 shared between comunidade & dados -> Open Source / Data world).
    n_bridge_uni = min(5, len(sphere_members["eng96"]) // 4, len(sphere_members["lab"]) // 3)
    if len(sphere_members["eng96"]) >= 16 and len(sphere_members["lab"]) >= 11:
        n_bridge_uni = 5
    for p in sphere_members["eng96"][:n_bridge_uni]:
        p["apps"].add("telegram")
        sphere_members["lab"].append(p)

    n_bridge_comm = 6 if (len(sphere_members["comunidade"]) >= 18 and len(sphere_members["dados"]) >= 12) else 5
    for p in sphere_members["comunidade"][:n_bridge_comm]:
        p["apps"].add("telegram")
        sphere_members["dados"].append(p)

    # Staff linked to the smaller companies (2-4 people each, so Companies shows linked people
    # without creating extra >=5-person circles).
    for cname, _desk, cdom, tag, n_extra in COMPANIES[lang]:
        if tag in ("extra_prestador", "extra_negocios") and n_extra > 0:
            arch = "prestador" if tag == "extra_prestador" else "negocios"
            for _ in range(n_extra):
                add_person(arch, None, "", org_domain=cdom, org_name=cname)
        elif tag == "dados" and n_extra > 0:
            for p in sphere_members["dados"][n_bridge_comm:n_bridge_comm + n_extra]:
                p["org"] = cname
                p["work_email"] = f"{base_demo.slug(p['first'])}.{base_demo.slug(p['last']).replace('.', '')}@{cdom}"
                p["emails"] = [e for e in (p["old_email"], p["work_email"], p["email"]) if e]

    # Independent contacts to reach target population + 15 distinct companies (`arch == "org"`).
    n_orgs = len(COMPANIES[lang])
    while len(people) + n_orgs < max(n_people, len(people) + n_orgs):
        arch = rnd.choices(["amigo", "conhecido", "prestador", "academico", "negocios"], [22, 42, 16, 10, 10])[0]
        add_person(arch, None, "")

    for idx_c, (cname, desk, cdom, _tag, _ne) in enumerate(COMPANIES[lang]):
        idx = len(people)
        email = f"{desk}@{cdom}"
        people.append({
            "i": idx,
            "arch": "org",
            "lang": lang,
            "name": cname,
            "first": desk.capitalize(),
            "last": cname,
            "periods": [(rnd.randint(2009, 2018), 2026, rnd.uniform(6, 15))],
            "email": email,
            "work_email": None,
            "old_email": None,
            "emails": [email],
            "phone": None,
            "apps": set(),
            "linkedin": None,
            "facebook": None,
            "twitter": None,
            "city": CITIES[lang][idx_c % len(CITIES[lang])][0],
            "country": CITIES[lang][idx_c % len(CITIES[lang])][1],
            "title": "",
            "org": cname,
            "birthday": "1990-01-01",
            "in_agenda": False,
            "sphere": None,
            "sphere_label": "",
        })

    # --- Write raw tables ---
    report(1, 6, "messages")
    con = db.connect()
    con.executescript(db.RAW_SCHEMA)
    con.executescript(db.RAW_INDEXES)
    con.executescript(db.CARD_SCHEMA)
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.executemany(
        "INSERT INTO label_kinds VALUES (?, ?, 0)",
        [("Sent", "sent"), ("Inbox", "inbox"), ("Spam", "spam"), ("Drafts", "draft"),
         ("Livros" if lang == "pt" else "Books", None)],
    )
    owner_name, owner_emails = base_demo.OWNERS[lang]
    con.executemany("INSERT INTO me(email, source, n_sent, confirmed) VALUES (?, 'seed', 0, 1)",
                    [(e,) for e in owner_emails])

    addr: dict[str, int] = {}

    def address(em: str) -> int:
        if em not in addr:
            addr[em] = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)",
                                   (em, em.split("@")[1])).lastrowid
        return addr[em]

    for p in people:
        if "signal" in p["apps"]:
            p["signal"] = str(uuid.UUID(int=rnd.getrandbits(128)))
        if "telegram" in p["apps"]:
            p["telegram"] = str(rnd.randint(10**8, 10**9))

    messages, maddr, labels, chat_rows = [], [], [], []
    threads_1on1: dict[tuple[str, int], tuple[int, int]] = {}

    def one_to_one(source: str, p: dict) -> tuple[int, int]:
        key = (source, p["i"])
        if key not in threads_1on1:
            kind, value = {
                "whatsapp": ("phone", p["phone"]),
                "signal": ("signal", p.get("signal")),
                "telegram": ("telegram", p.get("telegram")),
                "linkedin": ("linkedin", p["linkedin"]),
            }[source]
            cur = con.execute(
                "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, NULL, 0)",
                (source, f"{source}-{p['i']}"),
            )
            member = db.identity_id(con, kind, value)
            con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, member))
            threads_1on1[key] = (cur.lastrowid, member)
        return threads_1on1[key]

    dialogues = DIALOGUES[lang]
    email_Pool = EMAIL_THREADS[lang]
    org_subjects = (
        [" Extrato mensal disponível".strip(), "Confirmação de agendamento", "Nota fiscal eletrônica",
         "Atualização do seu cadastro", "Resumo da sua solicitação"]
        if lang == "pt"
        else ["Monthly statement ready", "Appointment confirmation", "Invoice receipt",
              "Account update notice", "Summary of your request"]
    )
    org_bodies = (
        ["Informamos que o comprovante referente a este mês já está disponível para consulta.",
         "Seu atendimento foi registrado conforme combinado. Caso precise remarcar, responda a este e-mail.",
         "Encaminhamos em anexo o resumo atualizado do serviço contratado."]
        if lang == "pt"
        else ["Your statement for this month is ready for your records.",
              "Your appointment has been confirmed as scheduled. Reply to this email if you need to reschedule.",
              "Please find attached the updated summary for your account."]
    )

    msg_id = 0
    for p in people:
        for y0, y1, rate in p["periods"]:
            for year in range(y0, min(y1, base_demo.NOW.year) + 1):
                n_days = sum(1 for _ in range(int(rate * 1.45)) if rnd.random() < 1 / 3)
                for d_idx in range(n_days):
                    ts = base_demo.ts_of(year, rnd)
                    channel = base_demo.channel_for(p, year, rnd)
                    if channel == "email":
                        if p["old_email"] and year < 2008 and rnd.random() < 0.8:
                            em = p["old_email"]
                        elif p["work_email"] and year <= p["periods"][0][1] and rnd.random() < 0.72:
                            em = p["work_email"]
                        else:
                            em = p["email"]
                        thrid = hashlib.sha1(f"sc-{p['i']}-{ts}-{d_idx}".encode()).hexdigest()[:12]
                        if p["arch"] == "org":
                            n_turns = 1 if rnd.random() < 0.88 else 2
                            subj_base = org_subjects[(p["i"] + d_idx) % len(org_subjects)]
                            turns = [org_bodies[(p["i"] + d_idx + k) % len(org_bodies)] for k in range(n_turns)]
                            first_mine = False
                        else:
                            subj_base, tmpl_turns = email_Pool[(p["i"] * 7 + year + d_idx) % len(email_Pool)]
                            n_turns = min(len(tmpl_turns), rnd.choice([2, 2, 3]))
                            turns = tmpl_turns[:n_turns]
                            first_mine = rnd.random() < 0.5
                        me_addr = owner_emails[1] if year < 2010 else owner_emails[0]
                        for k, body in enumerate(turns):
                            mine = first_mine ^ (k % 2 == 1)
                            msg_id += 1
                            subj = ("Re: " if k else "") + subj_base
                            sender, rcpt = (me_addr, em) if mine else (em, me_addr)
                            messages.append((msg_id, f"g{msg_id}", thrid, f"<{msg_id}@demo.example>",
                                             ts + k * 4200, subj, body, body))
                            sname = owner_name if mine else p["name"]
                            rname = p["name"] if mine else owner_name
                            maddr.append((msg_id, address(sender), "from", sname))
                            maddr.append((msg_id, address(rcpt), "to", rname))
                            labels.append((msg_id, "Sent" if mine else "Inbox"))
                    else:
                        tid, member = one_to_one(channel, p)
                        dlg = dialogues[(p["i"] * 5 + year + d_idx) % len(dialogues)]
                        first_mine = rnd.random() < 0.5
                        n_lines = len(dlg) if p["arch"] in ("familia", "romance", "amigo", "colega") else min(2, len(dlg))
                        for k in range(n_lines):
                            mine = first_mine ^ (k % 2 == 1)
                            chat_rows.append((tid, ts + k * rnd.randint(35, 140), None if mine else member,
                                              int(mine), "text", dlg[k], 0, 0))

    # Add 4 explicit owed-reply threads (15-55 days ago, last message from contact) so Ask's owed-replies example shines.
    non_org_close = [p for p in people if p["arch"] in ("amigo", "colega", "academico", "socio") and p["phone"]]
    now_ts = int(base_demo.NOW.timestamp())
    for ow_idx, p in enumerate(non_org_close[:4]):
        tid, member = one_to_one("whatsapp", p)
        ow_ts = now_ts - (34 + ow_idx * 6) * 86400
        question_line = (
            "Consegue me confirmar depois se aquela data de novembro funciona pra você?"
            if lang == "pt"
            else "Could you let me know when you have a moment if those November dates work for you?"
        )
        chat_rows.append((tid, ow_ts, member, 0, "text", question_line, 0, 0))

    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        messages,
    )
    con.execute("UPDATE messages SET body_kind = 'plain', n_att = 0, size = LENGTH(body) + 400, internal_ts = ts")
    con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, ?)", maddr)
    con.executemany("INSERT INTO message_labels VALUES (?, ?)", labels)
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        chat_rows,
    )

    # Contact cards (clean, no random middle-name noise on general population so Review stays crisp).
    vcf_name = "contatos.vcf" if lang == "pt" else "contacts.vcf"
    for p in people:
        if p["arch"] == "org":
            continue
        phone = [("phone", p["phone"], "cell", p["phone"])] if p["phone"] else []
        if p["in_agenda"]:
            db.add_card(
                con, "agenda", vcf_name,
                [("email", e, "", e) for e in p["emails"]] + phone,
                name=p["name"], given=p["first"], family=p["last"],
                org=p["org"] or None, title=p["title"] or None,
                birthday=p["birthday"] if rnd.random() < 0.55 else None,
                city=p["city"], country=p["country"], categories="[]",
            )
        if "whatsapp" in p["apps"]:
            db.add_card(con, "whatsapp", "ChatStorage.sqlite", phone,
                        name=p["name"] if p["in_agenda"] else "", nickname=p["first"])
        if p.get("signal"):
            db.add_card(con, "signal", "signal", [("signal", p["signal"], "", "")] + phone, name=p["name"])
        if p.get("telegram"):
            db.add_card(con, "telegram", "chats", [("telegram", p["telegram"], "", "")] + phone, name=p["name"])
        if p["linkedin"]:
            db.add_card(
                con, "linkedin", "Connections.csv",
                [("linkedin", p["linkedin"], "", ""), ("email", p["email"], "linkedin", p["email"])],
                name=p["name"], org=p["org"] or None, title=p["title"] or None,
            )
        for net in ("facebook", "twitter"):
            if p[net]:
                db.add_card(con, net, net, [(net, p[net], "", "")], name=p["name"])

    # --- Write group chats & mailing lists for the 10 circles (and 2 sub-circle worlds) ---
    def add_group_chat(title: str, source: str, members: list[dict], y0: int, y1: int, n_msgs: int) -> int:
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, ?, 1)",
            (source, f"g-{base_demo.slug(title)}", title),
        )
        gid = cur.lastrowid
        m_ids = []
        for p in members:
            if source == "signal" and p.get("signal"):
                kind, val = "signal", p["signal"]
            elif source == "telegram" and p.get("telegram"):
                kind, val = "telegram", p["telegram"]
            elif p.get("phone"):
                kind, val = "phone", p["phone"]
            else:
                continue
            m_ids.append(db.identity_id(con, kind, val))
        uniq_ids = sorted(set(m_ids))
        con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(gid, i) for i in uniq_ids])
        g_rows = []
        for idx_m in range(n_msgs):
            dlg = dialogues[(gid + idx_m) % len(dialogues)]
            line = dlg[idx_m % len(dlg)]
            mine = (idx_m % 4 == 0)  # ~25% owner involvement so human group title always wins circle auto_name
            sender = None if mine else uniq_ids[idx_m % len(uniq_ids)]
            g_rows.append((gid, base_demo.ts_of(rnd.randint(y0, y1), rnd), sender, int(mine),
                           "text", line, 0, rnd.randint(0, 3)))
        con.executemany(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            g_rows,
        )
        return len(g_rows)

    group_chat_total = 0
    for key, pt_title, en_title, source, y0, y1, _cnt, _archs, _org in spheres_spec:
        title = pt_title if lang == "pt" else en_title
        members = sphere_members[key]
        if len(members) >= 4:
            group_chat_total += add_group_chat(title, source, members, y0, y1, 480 if len(members) < 15 else 820)

    # Secondary sub-groups inside the same circle (high overlap >= 0.7 -> enriching circle sources)
    if len(sphere_members["familia"]) >= 8:
        sub_fam = [p for p in sphere_members["familia"] if p.get("signal")][:8]
        if len(sub_fam) >= 5:
            group_chat_total += add_group_chat(
                "Viagem da família" if lang == "pt" else "Family holiday",
                "signal", sub_fam, 2021, 2026, 260,
            )
    if len(sphere_members["aurora"]) >= 7:
        socios = [p for p in sphere_members["aurora"] if p["arch"] == "socio"] + sphere_members["aurora"][:4]
        seen_s = []
        for p in socios:
            if p["i"] not in {x["i"] for x in seen_s}:
                seen_s.append(p)
        group_chat_total += add_group_chat(
            "Aurora — Sócios" if lang == "pt" else "Aurora — Partners",
            "whatsapp", seen_s[:7], 2010, 2018, 340,
        )

    # Two scoped mailing lists (strictly inside eng96 and comunidade so they never glue separate worlds!)
    def add_scoped_list(list_email: str, list_title: str, members: list[dict], y0: int, y1: int) -> None:
        nonlocal msg_id
        list_aid = address(list_email)
        me_aid = address(owner_emails[0])
        hdr = f"{list_title} <{list_email.replace('@', '.')}>"
        subj_base, turns = email_Pool[1]
        for idx_l, p in enumerate(members):
            msg_id += 1
            ts = base_demo.ts_of(rnd.randint(y0, y1), rnd)
            body = turns[idx_l % len(turns)]
            con.execute(
                "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, list_id,"
                " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 460)",
                (msg_id, f"g{msg_id}", f"lst-{base_demo.slug(list_title)}", f"<{msg_id}@listas.example>",
                 ts, ts, subj_base, hdr, body, body),
            )
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                        (msg_id, address(p["email"]), p["name"]))
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)",
                        (msg_id, list_aid, list_title))
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'cc', ?)",
                        (msg_id, me_aid, owner_name))
            con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (msg_id,))

    # Secondary human-named sub-groups inside the two multi-subcircle worlds so every sub-circle
    # also takes a human group title rather than an email list address.
    if len(sphere_members["eng96"]) >= 12:
        group_chat_total += add_group_chat(
            "Engenharia 96 — Encontros" if lang == "pt" else "Engineering 96 — Reunions",
            "whatsapp", sphere_members["eng96"][4:], 2016, 2026, 520,
        )
    if len(sphere_members["comunidade"]) >= 12:
        group_chat_total += add_group_chat(
            "Código Aberto — Encontros" if lang == "pt" else "Open Source — Meetups",
            "whatsapp", sphere_members["comunidade"][5:], 2018, 2026, 560,
        )

    # Deliberate, clear duplicate candidates (~10-14 pairs) for Review:
    # 6 contacts get a separate unlinked LinkedIn card (middle name, no email on the card)
    # and 4 contacts get a second WhatsApp-only phone in their sphere group with first-name nickname.
    li_cands = [p for p in people if p["arch"] in ("equipe", "colega", "academico", "amigo") and not p["linkedin"]][:6]
    mid_names = ["Almeida", "Monteiro", "Tavares", "Campos", "Duarte", "Nogueira"] if lang == "pt" \
        else ["James", "Louise", "anne".capitalize(), " Claire".strip(), "Arthur", "Grace"]
    for c_idx, p in enumerate(li_cands):
        shown = f"{p['first']} {mid_names[c_idx % len(mid_names)]} {p['last']}"
        handle = f"{base_demo.slug(shown).replace('.', '-')}-cand-{c_idx}"
        db.add_card(
            con, "linkedin", "Connections.csv",
            [("linkedin", handle, "", "")],
            name=shown, org=p["org"] or None, title=p["title"] or None,
        )

    wa_cands = [p for p in sphere_members["comunidade"][6:10] if p["phone"]]
    grp_comm_row = con.execute(
        "SELECT id FROM chat_threads WHERE is_group = 1 AND title = ?",
        ("Comunidade Código Aberto" if lang == "pt" else "Open Source Community",),
    ).fetchone()
    for w_idx, p in enumerate(wa_cands):
        cc = "5511998870" if lang == "pt" else "4477009870"
        alt_phone = f"+{cc}{10 + w_idx:02d}"
        alt_iid = db.identity_id(con, "phone", alt_phone)
        db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", alt_phone, "cell", alt_phone)],
                    name="", nickname=p["name"])
        if grp_comm_row:
            con.execute("INSERT OR IGNORE INTO chat_members VALUES (?, ?)", (grp_comm_row[0], alt_iid))
        cur_dm = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, NULL, 0)",
            (f"wa-cand-{w_idx}",),
        )
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur_dm.lastrowid, alt_iid))
        dlg = dialogues[w_idx % len(dialogues)]
        con.executemany(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
            [(cur_dm.lastrowid, now_ts - (20 - k) * 86400, None if k % 2 else alt_iid, k % 2, dlg[k % len(dlg)])
             for k in range(4)],
        )

    # Social events + ICQ + Rewind
    events = []
    for p in people:
        if p["facebook"]:
            iid = db.identity_id(con, "facebook", p["facebook"])
            events.append(("facebook", "friend", base_demo.ts_of(rnd.randint(2009, 2015), rnd), iid, "mutual", 0, None))
            for _ in range(rnd.randint(1, 12)):
                events.append(("facebook", rnd.choice(["like", "comment", "tag"]),
                               base_demo.ts_of(rnd.randint(2010, 2018), rnd), iid, rnd.choice(["in", "out"]), 0, None))
        if p["twitter"]:
            iid = db.identity_id(con, "twitter", p["twitter"])
            events.append(("twitter", "follow", base_demo.ts_of(rnd.randint(2011, 2017), rnd), iid, "out", 0, None))
    con.executemany(
        "INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        events,
    )
    for source in ("facebook", "twitter", "whatsapp", "signal", "telegram", "linkedin", "agenda"):
        db.set_meta(con, f"imported_at:{source}", now_ts - 86400 * rnd.randint(2, 25))
    db.set_meta(con, "ingested_at", now_ts - 86400 * 15)

    icq_count = base_demo.write_icq(con, people, seed)
    rewind_count = base_demo.write_rewind(con, people, seed)
    con.commit()

    # --- Derive identity & build people ---
    report(2, 6, "building_people")
    identity._derive(con)
    con.close()
    with contextlib.redirect_stdout(io.StringIO()):
        people_mod.build_people()

    # Fresh arrivals for What's New (`#/news`) using varied dialogues instead of 1-line stubs
    con = db.connect()
    live_ts = max(now_ts, int(time.time()))
    con.execute("DELETE FROM identity_seen")
    con.execute("INSERT INTO identity_seen(identity_id, first_seen) SELECT id, NULL FROM identities")
    db.set_meta(con, db.SEEN_INIT_KEY, live_ts - 14 * 86400)
    arrivals = _write_showcase_news(con, live_ts, lang)
    con.commit()
    identity._derive(con)
    con.close()
    with contextlib.redirect_stdout(io.StringIO()):
        people_mod.build_people()

    con = db.connect()
    for (kind, value), arrived_ts in arrivals.items():
        iid = db.identity_id(con, kind, value)
        con.execute("INSERT OR REPLACE INTO identity_seen(identity_id, first_seen) VALUES (?, ?)", (iid, arrived_ts))
    con.commit()

    # --- Roles, organisations, closeness, circles, relations ---
    report(3, 6, "roles_and_circles")
    index = base_demo.person_of(con, people)
    _write_showcase_understanding(con, people, index, rnd, lang)

    # Optional tables: interactions, deliverability, topics, resolve, campaigns, photos
    report(4, 6, "stories_and_topics")
    old_home = base_demo.HOME
    try:
        base_demo.HOME = lang
        filled = _write_showcase_layers(con, people, index, rnd, lang)
    finally:
        base_demo.HOME = old_home

    with contextlib.redirect_stdout(io.StringIO()):
        circles.build(con, thread_weight=circles.OWNER_THREAD_WEIGHT, name_with_model=False)
        roles_estimate.build(con, quiet=True)
        relations.build(con, quiet=True)
        from . import gender

        gender.build(con, quiet=True)

    # Owner lists (in the archive's language) so `#/lists` is populated out of the box.
    list_specs = (
        [("Vôlei e viagens", ["vôlei", "viagem"]), ("Leituras e edição", ["livro", "capítulo"])]
        if lang == "pt"
        else [("Volleyball and travel", ["volleyball", "cottage"]), ("Books and publishing", ["chapter", "novel"])]
    )
    for idx_lst, (lname, lwords) in enumerate(list_specs):
        made = lists.create(con, lname, lwords)
        for item in lists.suggestions(con, made["id"])["items"][:5]:
            lists.set_member(con, made["id"], item["pid"], True)
        if idx_lst == 0:
            known = con.execute(
                "SELECT p.name, MIN(i.value) FROM people p JOIN person_identities pi ON pi.person_id = p.id"
                " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
                " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name LIKE '% %' GROUP BY p.id ORDER BY p.id LIMIT 5"
            ).fetchall()
            csv_lines = ["Name,Email"] + [f"{nm},{em}" for nm, em in known[:2]]
            for n_k, (nm, _) in enumerate(known[2:]):
                ws = [w for w in identity.norm_name(nm).split() if len(w) > 2]
                loc = (".".join(ws[:2]), "".join(ws[:2]), ws[0][0] + ws[-1])[n_k % 3]
                csv_lines.append(f"{nm},{loc}@newsletter.example")
            csv_lines.append(
                "Helena Convidada,helena.convidada@boletim.example"
                if lang == "pt"
                else " Eleanor Guest,eleanor.guest@bulletin.example".strip()
            )
            lists.import_addresses(con, made["id"], "\n".join(csv_lines))

    text_index.sync(con)
    con.commit()

    # Build FTS5 word search index (`memoria.db`) — no vectors, no Ollama!
    report(5, 6, "search_index")
    memoria.index(con=con, quiet=True)

    stats = {
        "people": con.execute("SELECT COUNT(*) FROM people WHERE is_me = 0").fetchone()[0],
        "ranked": con.execute("SELECT COUNT(*) FROM closeness").fetchone()[0],
        "emails": len(messages),
        "chat": len(chat_rows) + group_chat_total + icq_count + rewind_count,
        "optional": filled,
    }
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    report(6, 6, "done")
    return stats


def _write_showcase_understanding(con, people: list[dict], index: dict, rnd: random.Random, lang: str) -> None:
    """Populate `person_org`, `person_tags`, and `profile_overrides` so >=75% of the top 150
    present people have clear roles, and ONLY genuine companies are marked as organisations."""
    from . import classify, closeness, gender, identity, tags

    now_ts = int(time.time())
    con.executescript(
        "CREATE TABLE IF NOT EXISTS person_org (anchor INTEGER PRIMARY KEY, p REAL NOT NULL,"
        " model TEXT NOT NULL, created_at INTEGER)"
    )
    for p in people:
        if p["i"] in index:
            prob = 0.96 if p["arch"] == "org" else round(rnd.uniform(0.01, 0.14), 3)
            con.execute(
                "INSERT OR REPLACE INTO person_org VALUES (?, ?, 'gemma4:26b-a4b-it-q8_0', ?)",
                (index[p["i"]][2], prob, now_ts),
            )
    con.commit()
    with contextlib.redirect_stdout(io.StringIO()):
        closeness.build(con)

    ranked = [
        r[0] for r in con.execute(
            "SELECT person_id FROM closeness ORDER BY MAX(today, peak * 0.6) DESC, today DESC LIMIT 320"
        )
    ]
    by_pid = {index[p["i"]][0]: p for p in people if p["i"] in index}
    tags._schema(con)
    all_tags = ("familia", "socio", "romance", "academico", "prestador", "equipe", "colega", "negocios")
    arch_probs = {
        "familia": {"familia": 0.94},
        "romance": {"romance": 0.92},
        "socio": {"socio": 0.90, "equipe": 0.32},
        "equipe": {"equipe": 0.84},
        "colega": {"colega": 0.85},
        "academico": {"academico": 0.87},
        "prestador": {"prestador": 0.84},
        "negocios": {"negocios": 0.83},
    }
    tag_rows = []
    for rank_idx, pid in enumerate(ranked):
        p = by_pid.get(pid)
        if not p or p["arch"] == "org":
            continue
        # Leave ~15% of people beyond rank 35 untagged so "sem papel" filter still has realistic examples.
        if rank_idx >= 35 and rank_idx % 7 == 0 and p["arch"] not in ("familia", "romance", "socio"):
            continue
        anchor = index[p["i"]][2]
        last_y = max(y for _, y, r in p["periods"] if r >= 3) if any(r >= 3 for *_, r in p["periods"]) else 2020
        base_map = arch_probs.get(p["arch"], {})
        if not base_map:
            continue
        for tg in all_tags:
            prob = base_map.get(tg, 0.03)
            prob = min(0.99, max(0.01, prob + rnd.uniform(-0.07, 0.07)))
            if rank_idx >= 50 and tg in base_map and rank_idx % 19 == 0:
                prob = round(rnd.uniform(0.44, 0.58), 3)  # a few uncertain roles for Review > Roles
            current = None if prob < 0.5 else (0.9 if tg == "familia" or last_y >= 2024 else 0.14)
            tag_rows.append((anchor, tg, round(prob, 3), current, "qwen3.8:latest", "demo", now_ts))
    con.executemany("INSERT OR REPLACE INTO person_tags VALUES (?, ?, ?, ?, ?, ?, ?)", tag_rows)

    classify.ensure_schema(con)
    notes_by_arch = (
        {
            "familia": (
                {"familia": "atual"},
                {
                    "f": [
                        "Irmã mais nova; mora em Lisboa desde 2019.",
                        "Prima; crescemos juntos e nos falamos toda semana.",
                        "Tia querida; organiza os almoços de domingo.",
                        "",
                    ],
                    "m": [
                        "Irmão mais novo; mora em Lisboa desde 2019.",
                        "Primo; crescemos juntos e nos falamos toda semana.",
                        "Tio querido; organiza os almoços de domingo.",
                        "",
                    ],
                },
            ),
            "romance": ({"romance": "atual"}, {"f": ["Companheira desde 2014."], "m": ["Companheiro desde 2014."]}),
            "socio": (
                {"socio": "passado", "amigo": "atual"},
                {
                    "f": ["Fundamos a Aurora juntos em 2008; seguimos grandes amigos."],
                    "m": ["Fundamos a Aurora juntos em 2008; seguimos grandes amigos."],
                },
            ),
            "amigo": (
                {"amigo": "atual"},
                {
                    "f": [
                        "Amiga desde os tempos da faculdade.",
                        "Companheira do grupo de vôlei e viagens.",
                        "Amiga do clube de leitura.",
                        "",
                    ],
                    "m": [
                        "Amigo desde os tempos da faculdade.",
                        "Companheiro do grupo de vôlei e viagens.",
                        "Amigo do clube de leitura.",
                        "",
                    ],
                },
            ),
        }
        if lang == "pt"
        else {
            "familia": (
                {"familia": "atual"},
                {
                    "f": [
                        "Younger sister; living in Edinburgh since 2019.",
                        "Cousin; we grew up together and speak every week.",
                        "Aunt; hosts the family Sunday lunches.",
                        "",
                    ],
                    "m": [
                        "Younger brother; living in Edinburgh since 2019.",
                        "Cousin; we grew up together and speak every week.",
                        "Uncle; hosts the family Sunday lunches.",
                        "",
                    ],
                },
            ),
            "romance": ({"romance": "atual"}, {"f": ["Partner since 2014."], "m": ["Partner since 2014."]}),
            "socio": (
                {"socio": "passado", "amigo": "atual"},
                {
                    "f": ["Co-founded Aurora together in 2008; still close friends."],
                    "m": ["Co-founded Aurora together in 2008; still close friends."],
                },
            ),
            "amigo": (
                {"amigo": "atual"},
                {
                    "f": [
                        "Close friend since university.",
                        "Sunday volleyball regular and travel friend.",
                        "Friend from the book club.",
                        "",
                    ],
                    "m": [
                        "Close friend since university.",
                        "Sunday volleyball regular and travel friend.",
                        "Friend from the book club.",
                        "",
                    ],
                },
            ),
        }
    )
    cc_tier = (("BR" if lang == "pt" else "GB",),)
    for rank_idx, pid in enumerate(ranked[:180]):
        p = by_pid.get(pid)
        if not p or p["arch"] not in notes_by_arch:
            continue
        # Ensure nearly all close friends & family in top 150 have a confirmed role!
        if p["arch"] == "amigo" and rank_idx >= 40 and rank_idx % 5 == 0:
            continue
        roles, notes_by_g = notes_by_arch[p["arch"]]
        _, nev = gender.lookup_name(identity.norm_name(p["first"]), cc_tier)
        pg = nev.gender if nev else "f"
        notes = notes_by_g[pg]
        if p["arch"] == "romance" and p["periods"][0][0] < 2010:
            roles = {"romance": "passado", "amigo": "atual"}
            note = "Namoro antigo dos anos 2000." if lang == "pt" else "Former partner from the early 2000s."
        elif p["arch"] == "socio" and rank_idx % 2 == 0:
            roles = {"socio": "atual"}
            note = (
                ("Sócia nos projetos novos desde 2020." if pg == "f" else "Sócio nos projetos novos desde 2020.")
                if lang == "pt"
                else "Business partner on new ventures since 2020."
            )
        else:
            note = notes[rank_idx % len(notes)] or None
        con.execute(
            "INSERT OR REPLACE INTO profile_overrides(anchor, relation, roles, note) VALUES (?, ?, ?, ?)",
            (index[p["i"]][2], next(iter(roles)), json.dumps(roles), note),
        )
    con.commit()
    with contextlib.redirect_stdout(io.StringIO()):
        closeness.build(con)


def _write_showcase_layers(con, people: list[dict], index: dict, rnd: random.Random, lang: str) -> list[str]:
    """Write interactions, email_status, topics (in `lang`), resolve candidates (capped <=25),
    campaigns, rich stories for top >=55 people (both by today and overall presence), and photos."""
    from . import campaigns, closeness, db, deliverability, embed, interactions, photos, resolve, story, topics

    filled = []
    now = int(base_ts := time.time())
    interactions.build(con, quiet=True)
    filled.append("interactions")

    # Deliverability
    con.executescript(deliverability.SCHEMA)
    d_rows = []
    for p in people:
        for k, em in enumerate(p["emails"]):
            last_in = con.execute(
                "SELECT MAX(m.ts) FROM addresses a JOIN message_addresses x ON x.address_id = a.id AND x.role = 'from'"
                " JOIN messages m ON m.id = x.message_id WHERE a.email = ?",
                (em,),
            ).fetchone()[0]
            if any(d in em for d in ("antigoprovedor.example", "discada.example", "provedor90.example")):
                st, rl = ("dead", "no_domain") if rnd.random() < 0.6 else ("dead", "bounce")
            elif last_in and last_in > now - 3 * 365 * 86400:
                st, rl = "active", "inbound"
            elif k < len(p["emails"]) - 1:
                st, rl = "stale", "superseded"
            elif last_in:
                st, rl = "valid", "ok"
            else:
                st, rl = "unknown", "no_history"
            d_rows.append((em, st, rl, deliverability.RULES.get(rl, rl), last_in, None, None, now))
    con.executemany("INSERT OR REPLACE INTO email_status VALUES (?, ?, ?, ?, ?, ?, ?, ?)", d_rows)
    filled.append("email_status")

    # Topics — strictly in `lang`, with `topic_labels` populated too so zero other-language warnings appear!
    topics.ensure_schema(con)
    blank = bytes(embed.DIM * 4)
    db.set_meta(con, "topics_fit_space", embed.SPACE)
    t_list = SHOWCASE_TOPICS[lang]
    for k, (label, _archs) in enumerate(t_list, start=1):
        shash = f"demo-{lang}-{k}"
        con.execute(
            "INSERT OR REPLACE INTO topic_clusters(id, label, size, centroid, sample_hash, is_noise, p_subject,"
            " model, label_lang) VALUES (?, ?, ?, ?, ?, 0, 0.92, 'demo', ?)",
            (k, label, rnd.randint(180, 2400), blank, shash, lang),
        )
        con.execute(
            "INSERT OR REPLACE INTO topic_labels(sample_hash, label, is_noise, p_subject, model, label_lang)"
            " VALUES (?, ?, 0, 0.92, 'demo', ?)",
            (shash, label, lang),
        )
    pt_rows = []
    for p in people:
        if p["i"] not in index or p["arch"] == "org":
            continue
        fits = [k for k, (_lbl, archs) in enumerate(t_list, start=1) if p["arch"] in archs]
        if not fits:
            fits = [1, 4, 8]
        picked = rnd.sample(fits, min(len(fits), rnd.randint(1, 3)))
        weights = sorted((rnd.random() + 0.2 for _ in picked), reverse=True)
        tot = sum(weights) or 1.0
        pt_rows += [(index[p["i"]][1], k, round(w / tot, 3)) for k, w in zip(picked, weights)]
    con.executemany("INSERT OR REPLACE INTO person_topics VALUES (?, ?, ?)", pt_rows)
    db.set_meta(con, "topics_built_at", now)
    db.set_meta(con, "topics_label_lang", lang)
    filled.append("topics")

    # Resolve candidates — keep top 14 clearest pending pairs so Review queue is crisp (<= 25)!
    resolve.generate(con)
    pending_ids = [
        r[0] for r in con.execute(
            "SELECT id FROM match_candidates WHERE status = 'pending' ORDER BY prior DESC, id ASC"
        )
    ]
    if len(pending_ids) > 14:
        con.executemany("DELETE FROM match_candidates WHERE id = ?", [(cid,) for cid in pending_ids[14:]])
    from . import demo as base_demo

    _write_showcase_merges(con, lang)
    filled.append("match_candidates")

    # Campaigns
    base_demo.write_campaigns(con, campaigns, people, index, rnd)
    filled.append("campaigns")

    # Stories — guaranteed for the top 50 by `today` AND top 55 by overall presence!
    try:
        con.executescript(story.SCHEMA)
        cols = [r[1] for r in con.execute("PRAGMA table_info(person_story)")]
        by_pid = {index[p["i"]][0]: p for p in people if p["i"] in index}
        top_today = [
            r for r in con.execute(
                "SELECT p.id, p.uid, c.today, c.peak, c.first_day, c.last_day, c.peak_from"
                " FROM closeness c JOIN people p ON p.id = c.person_id"
                " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
                " ORDER BY c.today DESC, c.peak DESC LIMIT 55"
            )
        ]
        top_overall = [
            r for r in con.execute(
                "SELECT p.id, p.uid, c.today, c.peak, c.first_day, c.last_day, c.peak_from"
                " FROM closeness c JOIN people p ON p.id = c.person_id"
                " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
                " ORDER BY MAX(c.today, c.peak * 0.6) DESC, c.today DESC LIMIT 60"
            )
        ]
        seen_uids: set[str] = set()
        s_rows = []
        for pid, uid, c_today, c_peak, first_day, last_day, peak_from in [*top_today, *top_overall]:
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            p = by_pid.get(pid) or {"arch": "amigo", "org": "", "sphere_label": ""}
            fy = int((first_day or "2012")[:4])
            ly = int((last_day or "2026")[:4])
            py = int((peak_from or str((fy + ly) // 2))[:4])
            c_band = closeness.circle(c_today, c_peak)
            txt = _story_text(lang, p, fy, py, ly, c_band)
            vals = {
                "uid": uid,
                "text": txt,
                "model": "gemma4:26b-a4b-it-q8_0",
                "input_hash": "demo",
                "updated_at": int(base_ts),
                "created_at": int(base_ts),
                "language": lang,
                "lang": lang,
                "flags": "[]",
            }
            s_rows.append(tuple(vals.get(c) for c in cols))
        con.executemany(f"INSERT OR REPLACE INTO person_story VALUES ({', '.join('?' * len(cols))})", s_rows)
        filled.append("person_story")
    except sqlite3.Error:
        pass

    base_demo._write_demo_photos(con, photos, now)
    filled.append("photos")
    con.commit()
    return filled


def _write_showcase_news(con, live_ts: int, lang: str) -> dict[tuple[str, str], int]:
    """Fresh recent deliveries for `#/news` using varied back-and-forth dialogues."""
    from . import db, demo as base_demo

    owner_name, owner_emails = base_demo.OWNERS[lang]
    me_email = owner_emails[0]
    addr_cache: dict[str, int] = dict(con.execute("SELECT email, id FROM addresses"))

    def addr_id(em: str) -> int:
        if em not in addr_cache:
            cur = con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)",
                              (em, em.split("@")[1]))
            addr_cache[em] = cur.lastrowid or con.execute(
                "SELECT id FROM addresses WHERE email = ?", (em,),
            ).fetchone()[0]
        return addr_cache[em]

    me_aid = addr_id(me_email)
    next_mid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]) + 1
    dialogues = DIALOGUES[lang]
    email_pool = EMAIL_THREADS[lang]

    def add_mail_exchange(em: str, name: str, base_t: int, pool_idx: int, thr_tag: str) -> None:
        nonlocal next_mid
        aid = addr_id(em)
        subj_base, turns = email_pool[pool_idx % len(email_pool)]
        for k, body in enumerate(turns):
            mine = (k % 2 == 1)
            mid = next_mid
            next_mid += 1
            ts = base_t + k * 3600
            subj = ("Re: " if k else "") + subj_base
            con.execute(
                "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject,"
                " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 420)",
                (mid, f"g{mid}", thr_tag, f"<{mid}@demo.example>", ts, ts, subj, body, body),
            )
            if mine:
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, me_aid, owner_name))
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, aid, name))
                con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))
            else:
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, aid, name))
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, me_aid, owner_name))
                con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))

    arrivals: dict[tuple[str, str], int] = {}
    p1_name, p1_first, p1_phone = (
        ("Clara Monteiro", "Clara", "+5511998760301") if lang == "pt"
        else ("Clara Bennett", "Clara", "+447700900301")
    )
    p1_ts = live_ts - 2 * 86400
    p1_iid = db.identity_id(con, "phone", p1_phone)
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", p1_phone, "cell", p1_phone)],
                name=p1_name, nickname=p1_first)
    t1 = con.execute(
        "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'wa-news-clara', NULL, 0)"
    ).lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (t1, p1_iid))
    dlg1 = dialogues[2]
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
        [(t1, p1_ts + k * 900, None if k % 2 else p1_iid, k % 2, dlg1[k % len(dlg1)]) for k in range(len(dlg1))],
    )
    arrivals[("phone", p1_phone)] = p1_ts

    p2_name, p2_email = (
        ("Tomás Silveira", "tomas.silveira@caixa.example") if lang == "pt"
        else ("Thomas Fletcher", "thomas.fletcher@mail.example")
    )
    p2_ts = live_ts - 3 * 86400
    add_mail_exchange(p2_email, p2_name, p2_ts, 5, "th-news-tomas")
    arrivals[("email", p2_email)] = p2_ts

    p3_name, p3_slug, p3_email, p3_org, p3_title = (
        ("Marina Vasconcelos", "marina-vasconcelos-demo", "marina.vasconcelos@dados-abertos.example",
         "Instituto de Dados Abertos", "Pesquisadora")
        if lang == "pt"
        else ("Marina Crawford", "marina-crawford-demo", "marina.crawford@opendata-demo.example",
              "Open Data Institute Demo", "Researcher")
    )
    p3_ts = live_ts - 2 * 86400 + 3600
    db.add_card(
        con, "linkedin", "Connections.csv",
        [("linkedin", p3_slug, "", ""), ("email", p3_email, "linkedin", p3_email)],
        name=p3_name, org=p3_org, title=p3_title,
    )
    arrivals[("linkedin", p3_slug)] = p3_ts
    arrivals[("email", p3_email)] = p3_ts

    top_existing = con.execute(
        "SELECT p.id, p.name,"
        " (SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        "  WHERE pi.person_id = p.id AND i.kind = 'email' ORDER BY i.id LIMIT 1) AS email,"
        " (SELECT t.id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
        "  JOIN person_identities pi ON pi.identity_id = cm.identity_id"
        "  WHERE pi.person_id = p.id AND t.is_group = 0 AND t.source IN ('whatsapp', 'signal')"
        "  ORDER BY t.source != 'whatsapp', t.id LIMIT 1) AS tid"
        " FROM people p JOIN closeness c ON c.person_id = p.id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
        " ORDER BY MAX(c.today, c.peak * 0.6) DESC, p.id LIMIT 4"
    ).fetchall()
    for idx, (pid, pname, pmail, tid) in enumerate(top_existing[:3]):
        base_t = live_ts - (idx + 1) * 43200
        if tid is not None:
            partner_iid = con.execute("SELECT identity_id FROM chat_members WHERE thread_id = ? LIMIT 1", (tid,)).fetchone()[0]
            dlg = dialogues[(idx + 1) % len(dialogues)]
            con.executemany(
                "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
                [(tid, base_t - 7200 + k * 420, None if k % 2 else partner_iid, k % 2, dlg[k])
                 for k in range(len(dlg))],
            )
        if pmail and idx == 0:
            thr_tag = f"th-news-close-{pid}"
            add_mail_exchange(pmail, pname, base_t, 2, thr_tag)
            if len(top_existing) > 1 and top_existing[1][2]:
                other_name, other_mail = top_existing[1][1], top_existing[1][2]
                other_aid = addr_id(other_mail)
                subj_base, _ = email_pool[2 % len(email_pool)]
                side_turns = (
                    [
                        "Você também consegue confirmar se esse fim de semana na serra funciona para vocês?",
                        "Funciona sim! Vamos de carro na sexta à noite.",
                    ]
                    if lang == "pt"
                    else [
                        "Could you also confirm whether that long weekend in the countryside works for you?",
                        "It works for us! We'll drive up on Friday evening.",
                    ]
                )
                for s_k, s_body in enumerate(side_turns):
                    s_mine = s_k == 0
                    mid = next_mid
                    next_mid += 1
                    s_ts = base_t + 900 + s_k * 1800
                    s_subj = ("Re: " if s_k else "") + subj_base
                    con.execute(
                        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject,"
                        " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 420)",
                        (mid, f"g{mid}", thr_tag, f"<{mid}@demo.example>", s_ts, s_ts, s_subj, s_body, s_body),
                    )
                    if s_mine:
                        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, me_aid, owner_name))
                        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, other_aid, other_name))
                        con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))
                    else:
                        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, other_aid, other_name))
                        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, me_aid, owner_name))
                        con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))

    for src_key in ("whatsapp", "linkedin", "agenda"):
        db.set_meta(con, f"imported_at:{src_key}", live_ts - 3600)
    return arrivals


def _write_showcase_merges(con, lang: str) -> None:
    """Two realistic merged-review items on `#/review/merged`, leaving the #1 closest person's
    header completely clean of mistaken company desk addresses."""
    from . import db

    now_ts = int(time.time())
    candidates = con.execute(
        "SELECT p.id, p.uid, p.name FROM people p JOIN closeness c ON c.person_id = p.id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.in_agenda = 1"
        " ORDER BY c.today DESC LIMIT 12 OFFSET 6"
    ).fetchall()
    if len(candidates) < 2:
        return

    pid, uid, pname = candidates[0]
    side_a_ids = sorted(r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (pid,)))
    if side_a_ids:
        new_phone = "+5511998760101" if lang == "pt" else "+447700900101"
        ib = db.identity_id(con, "phone", new_phone)
        ia = side_a_ids[0]
        con.execute("INSERT OR IGNORE INTO person_identities VALUES (?, ?)", (pid, ib))
        cid = db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", new_phone, "cell", new_phone)],
                          name="", nickname=pname)
        con.execute("INSERT OR IGNORE INTO person_cards VALUES (?, ?)", (pid, cid))
        seq_no = (con.execute("SELECT COALESCE(MAX(seq), 0) FROM person_merges WHERE person_id = ?", (pid,)).fetchone()[0]) + 1
        a_lo, b_hi = (ia, ib) if ia < ib else (ib, ia)
        con.execute(
            "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
            " VALUES (?, ?, 'judge', ?, ?, ?, ?)",
            (pid, seq_no, a_lo, b_hi,
             json.dumps(side_a_ids if ia < ib else [ib]),
             json.dumps([ib] if ia < ib else side_a_ids)),
        )
        feat = {
            "relation": "same", "names": "agree",
            "rarity": {"expected": 0.012, "carriers": 2, "class": "rare"},
            "name_source": ["profile", "saved"],
            "sources": [["agenda", "email", "whatsapp"], ["whatsapp"]] if ia < ib else [["whatsapp"], ["agenda", "email", "whatsapp"]],
            "same_app": {"whatsapp": "sequence"},
            "mutual": 3, "mutual_expected": 0.25, "shared_groups": 1, "evidence": "name",
            "points": {"base": -2.0, "same_name": 2.0, "rare_name": 2.0, "sequence": 0.3, "mutual_some": 1.0, "same_group": -0.5},
        }
        con.execute(
            "INSERT OR REPLACE INTO match_candidates"
            "(uid_a, uid_b, ident_a, ident_b, features, prior, p_judge, model, input_hash, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, 0.94, 0.93, 'qwen3.8:latest', 'demo', 'auto', ?)",
            (uid, uid, a_lo, b_hi, json.dumps(feat), now_ts),
        )
        con.execute("UPDATE people SET n_phones = n_phones + 1, n_cards = n_cards + 1, merged_by = 'judge' WHERE id = ?", (pid,))
        con.execute("INSERT OR REPLACE INTO identity_seen(identity_id, first_seen) VALUES (?, NULL)", (ib,))

    opid = candidates[1][0]
    oside_a = sorted(r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (opid,)))
    if oside_a:
        desk_mail = "recepcao@clinica-modelo.example" if lang == "pt" else "frontdesk@model-clinic.example"
        desk_iid = db.identity_id(con, "email", desk_mail)
        con.execute("INSERT OR REPLACE INTO identity_seen(identity_id, first_seen) VALUES (?, NULL)", (desk_iid,))
        con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)",
                    (desk_mail, desk_mail.split("@")[1]))
        con.execute("INSERT OR IGNORE INTO person_identities VALUES (?, ?)", (opid, desk_iid))
        oseq = (con.execute("SELECT COALESCE(MAX(seq), 0) FROM person_merges WHERE person_id = ?", (opid,)).fetchone()[0]) + 1
        oa, ob = (oside_a[0], desk_iid) if oside_a[0] < desk_iid else (desk_iid, oside_a[0])
        con.execute(
            "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
            " VALUES (?, ?, 'name', ?, ?, ?, ?)",
            (opid, oseq, oa, ob,
             json.dumps(oside_a if oside_a[0] < desk_iid else [desk_iid]),
             json.dumps([desk_iid] if oside_a[0] < desk_iid else oside_a)),
        )
