"""The user's preferences: the one module that reads and writes data/config.json.

Personal rules are not written into the code. Whether an ex-partner may be suggested in a
campaign, whether a blocked account counts as "do not contact", which apps the user no
longer uses, how often someone may be written to: each is a generic setting here, with a
default that suits most people, a check, and a plain explanation in Portuguese that the
Preferences screen (`#/preferences`) shows. The user changes them on that screen or by
editing the file; anything else in the file (the "me" seeds, API keys under "online") is
kept as it is.

Reading never fails: a missing file means every default, and a value of the wrong type
or out of range is ignored (its default is used) and listed by `problems()`. Writing
(`save`) checks every value first and replaces the file atomically, readable by the
owner only (0600). A file that is not valid JSON (a comma lost while editing by hand) is
copied to `config.unreadable-<when>.json` before it is replaced. Work that asks for
settings in loops runs inside `held()`: requests, background jobs and commands do.

Where the file is: `paths.CONFIG` (data/config.json; the CONTACTS_CONFIG environment
variable points it elsewhere, as tests and the demo do). When CONTACTS_CONFIG is unset
and CONTACTS_DB (or db.DB) points to another database, preferences go to a sibling file
next to that database (like memoria.path()), so a demo or scratch base never reads or
overwrites data/config.json. The path is looked up on every call, so a test or the demo
can move it.

Most settings take effect immediately on the next screen, suggestion or lookup (read
via `settings.get` on every use); `Setting.apply` names the recomputation step needed
when a change affects stored derived tables (None: already live with no recomputation).
"""

from __future__ import annotations

import contextlib
import json
import locale
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import paths
from .i18n import DEFAULT, N_, t, using

CHANNELS = ("email", "whatsapp", "signal", "telegram", "linkedin", "sms")
APPS = ("whatsapp", "signal", "telegram", "facebook", "linkedin", "twitter", "instagram")
PHOTO_SOURCES = ("agenda", "whatsapp", "linkedin", "twitter", "pasta")
LANGUAGES = ("pt", "en", "es", "it", "fr", "de")
# The interface (screens, notices, the terminal, what the local model writes for the owner) and
# the languages the archive is read in (docs/I18N.md). "auto" follows `language`.
INTERFACE_LANGUAGES = ("auto", "pt", "en", "it", "es")
DATA_LANGUAGES = ("pt", "en", "it", "es")
VOICE_MODELS = ("auto", "large-v3-turbo", "large-v3", "medium", "small", "base", "tiny")
DEFAULT_STORY_MODEL = "gemma4:26b-a4b-it-q8_0"
LABEL = {"email": N_("e-mail"), "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram", "linkedin": "LinkedIn",
         "sms": "SMS/iMessage", "facebook": "Facebook/Messenger", "twitter": "Twitter/X", "instagram": "Instagram",
         "agenda": N_("Agenda"), "pasta": N_("pastas de fotos"),
         "pt": N_("português"), "en": N_("inglês"), "es": N_("espanhol"), "it": N_("italiano"), "fr": N_("francês"),
         "de": N_("alemão"), "auto": N_("automática")}

# Human-readable labels for Setting.apply (shown on the Preferences screen;
# never display raw terminal commands in the UI).
APPLY_LABEL = {
    "contacts identify": N_("reidentificar seus endereços e reconstruir pessoas"),
    "contacts atualizar": N_("atualizar fontes, pessoas e regras"),
    "contacts orgs": N_("reaplicar regras de empresas e nomes"),
    "contacts circulos": N_("recalcular círculos e laços"),
    "contacts matches": N_("recalcular a fila de duplicatas com suas decisões"),
    "contacts emails --dns": N_("verificar validade dos e-mails"),
    "contacts enrich --provider gravatar": N_("consultar perfis no Gravatar"),
    "contacts enrich --provider github": N_("consultar perfis no GitHub"),
    "contacts enrich --provider website": N_("consultar sites pessoais"),
}


@dataclass(frozen=True)
class Setting:
    key: str                    # path in config.json; a dot goes one level down ("online.dns")
    kind: str                   # bool | int | text | choice | multi (a subset of choices) | list (free words)
    default: object
    group: str                  # section on the Preferences screen
    label: str                  # short, in Portuguese
    help: str                   # what it does, in Portuguese, for anyone
    apply: str | None = None    # the command that applies a change; None = used from the next action on
    choices: tuple = ()
    low: int | None = None
    high: int | None = None
    pattern: str | None = None  # text: a regular expression the value must match
    example: str = ""           # list: an example entry for the screen
    extra: dict = field(default_factory=dict)


GROUPS = (
    ("voce", N_("Você"), N_("Quem você é para o sistema: seus endereços, sua língua e seu país.")),
    ("fora", N_("Quem fica de fora das sugestões"),
     N_("Regras de cuidado: quem o sistema nunca sugere numa campanha "
        "nem consulta online. Ligadas por padrão; desligue só se quiser decidir caso a caso.")),
    ("fotos", N_("Fotos"),
     N_("Fotos locais das pessoas no lugar das iniciais, e a ordem de preferência entre as fontes.")),
    ("canais", N_("Canais"), N_("Por onde as campanhas podem sugerir escrever, e os aplicativos que você não usa mais.")),
    ("ritmo", N_("Ritmo das campanhas"), N_("Para não cansar ninguém: descanso entre mensagens e limites.")),
    ("robos", N_("Robôs e automação"), N_("O que foi escrito por um programa em seu nome não conta como conversa.")),
    ("nomes", N_("Empresas, listas e nomes"),
     N_("Regras sem modelo que separam empresas, listas e pessoas. "
        "As palavras que você acrescenta somam às do sistema.")),
    ("circulos", N_("Proximidade e círculos"),
     N_("Como a nota pesa conversa dos dois lados, dias sem resposta e tamanho de mensagem, "
        "e onde ficam as linhas entre perto, presente e passado (escala de 0 a 100).")),
    ("revisar", N_("Revisão de duplicatas"), N_("O que entra na fila de duplicatas e como o sistema usa suas decisões.")),
    ("ia", N_("Inteligência local"),
     N_("Onde rodam os modelos do Ollama usados pelas histórias, temas, papéis, empresas, rascunhos e perguntas.")),
    ("historias", N_("Histórias"),
     N_("Quantas relações ganham história escrita, quais modelos locais leem e escrevem, e quando atualizar.")),
    ("voz", N_("Mensagens de voz"),
     N_("Qual modelo local transcreve os áudios e se os áudios novos são transcritos ao atualizar.")),
    ("online", N_("Consultas online"),
     N_("Nada sai da máquina sem você ligar aqui, provedor por provedor. "
        "Cada consulta fica registrada antes de sair.")),
)

SETTINGS: tuple[Setting, ...] = (
    # --- you
    Setting("me", "list", [], "voce", N_("Seus endereços de e-mail"),
            N_("Os endereços que são seus. O sistema parte deles para achar os outros (Enviados, mesmo nome)."),
            apply="contacts identify", pattern=r"[^@\s]+@[^@\s]+\.[^@\s]+", example=N_("voce@exemplo.com")),
    Setting("whatsapp_my_names", "list", [], "voce", N_("Seus nomes no WhatsApp"),
            N_("Como o seu próprio nome aparece nas conversas do WhatsApp exportadas do celular, quando o sistema não consegue descobrir sozinho."),
            apply="contacts atualizar", example=N_("Ana Exemplo")),
    Setting("default_region", "text", "BR", "voce", N_("País dos seus telefones"),
            N_("Código de duas letras (BR, PT, US, IT...). Números sem código de país são lidos como deste país."),
            apply="contacts atualizar", pattern=r"[A-Z]{2}"),
    Setting("language", "choice", "pt", "voce", N_("Sua língua"),
            N_("A língua em que você escreve. Rascunhos vão na língua em que vocês conversam; "
               "na dúvida, nesta. Outra língua só vence quando aparece com clareza."), choices=LANGUAGES),
    Setting("shared_language", "choice", "en", "voce", N_("Língua para quem não fala a sua"),
            N_("Quem conversa com você em outra língua recebe a versão de uma peça nesta, quando ela existe."),
            choices=LANGUAGES),
    Setting("interface_language", "choice", "auto", "voce", N_("Língua da interface"),
            N_("A língua das telas, dos avisos, do terminal e dos textos que o modelo local escreve para você. "
               "\"Automática\" segue \"Sua língua\"."), choices=INTERFACE_LANGUAGES),
    Setting("data_languages", "multi", list(DATA_LANGUAGES), "voce", N_("Línguas do seu arquivo"),
            N_("As línguas em que o sistema lê as suas mensagens (parentesco, datas, rodapés, citações). "
               "Um arquivo costuma misturar várias: deixe marcadas todas as que aparecem no seu."),
            apply="contacts atualizar", choices=DATA_LANGUAGES),
    Setting("web_hosts", "list", [], "voce", N_("Outros endereços desta interface"),
            N_("Nomes pelos quais você abre a interface de outro aparelho seu numa rede só sua (por exemplo, "
               "a Tailscale), com a porta se não for a padrão. Vazio: ela só responde nesta máquina. "
               "A chave de acesso continua valendo."),
            pattern=r"[a-z0-9.-]+(:[0-9]{1,5})?", example=N_("minha-maquina.exemplo.ts.net")),
    # --- left out
    Setting("blocked_as_do_not_contact", "bool", True, "fora", N_("Bloqueados e silenciados contam como \"não contatar\""),
            N_("Quem você bloqueou ou silenciou em algum aplicativo (Twitter/X, Signal, WhatsApp) nunca é sugerido, "
               "não entra em grupo sugerido, não é exportado para a newsletter e não é consultado online.")),
    Setting("exclude_past_romance", "bool", True, "fora", N_("Deixar ex-parceiros fora das sugestões"),
            N_("Relacionamentos passados (os que você marcou, os prováveis e os que o modelo acha que talvez sejam) "
               "ficam fora das campanhas, dos grupos e das consultas online. Você ainda pode incluir alguém à mão.")),
    Setting("rewind_show_kept_out", "bool", False, "fora", N_("Mostrar na Retrospectiva quem você deixou de fora"),
            N_("Desligado: quem está em \"não contatar\" e, conforme as duas opções acima, bloqueados e ex-parceiros "
               "contam nos números da Retrospectiva, mas não aparecem pelo nome. Ligado: aparecem na história de cada "
               "ano, e mesmo assim nunca em \"Fizeram falta\" nem em \"Nesta época do ano\".")),
    Setting("exclude_never_replied", "bool", True, "fora", N_("Deixar de fora quem nunca respondeu"),
            N_("Quem recebeu mensagens suas e nunca escreveu de volta não é sugerido, a menos que você tenha dito "
               "quem é ou quão perto está.")),
    # --- photos
    Setting("show_photos", "bool", True, "fotos", N_("Mostrar fotos das pessoas"),
            N_("Mostra a foto local de cada pessoa no lugar das iniciais. Desligado, todas as telas voltam a mostrar "
               "só as iniciais.")),
    Setting("photo_sources", "order", list(PHOTO_SOURCES), "fotos", N_("Ordem das fontes de fotos"),
            N_("Quando alguém tem foto em mais de uma fonte local, a primeira desta ordem vence (e, dentro da mesma "
               "fonte, a mais recente). Desmarque uma fonte para não mostrar as fotos dela."),
            choices=PHOTO_SOURCES),
    # --- channels
    Setting("campaign_channels", "multi", list(CHANNELS), "canais", N_("Canais que as campanhas podem usar"),
            N_("SMS/iMessage só é sugerido para quem está perto e não tem outro canal."), choices=CHANNELS),
    Setting("apps_left", "multi", [], "canais", N_("Aplicativos que você não usa mais"),
            N_("O histórico deles continua valendo para a proximidade e as histórias, mas eles não aparecem como "
               "forma de chegar na pessoa, nem como canal de campanha, nem com grupos sugeridos."), choices=APPS),
    Setting("preferred_email_domains", "list", [], "canais", N_("Provedores de e-mail preferidos"),
            N_("Quando a pessoa tem um endereço de um destes provedores (\"gmail.com\"), é ele que aparece em "
               "\"Como chegar\", na frente dos outros. Um e-mail que você confirmou continua na frente, e um que "
               "não funciona mais não sobe."),
            pattern=r"[a-z0-9-]+(\.[a-z0-9-]+)+", example="gmail.com"),
    # --- pace
    Setting("campaign_fatigue_days", "int", 30, "ritmo", N_("Dias de descanso entre duas mensagens"),
            N_("Quem recebeu algo seu há menos dias que isto não é sugerido de novo (família e quem está muito "
               "perto hoje são exceção)."), low=0, high=365),
    Setting("campaign_max_unanswered", "int", 2, "ritmo", N_("Envios sem resposta antes de parar"),
            N_("Fora dos mais próximos, quem deixou este número de mensagens de campanha sem resposta não recebe mais."),
            low=1, high=10),
    Setting("max_groups", "int", 3, "ritmo", N_("Grupos sugeridos por campanha"),
            N_("No máximo quantos grupos de conversa cada campanha sugere (0 desliga os grupos)."), low=0, high=10),
    Setting("group_fatigue_days", "int", 60, "ritmo", N_("Dias de descanso de um grupo"),
            N_("Um grupo que recebeu uma campanha não recebe outra antes disto."), low=0, high=365),
    # --- automation
    Setting("twitter_bot_detection", "bool", True, "robos", N_("Descontar robôs no Twitter/X"),
            N_("Acha tweets e mensagens diretas que um aplicativo escreveu em seu nome (modelos repetidos para "
               "muita gente, rajadas de menções, serviços de automação) e não os conta como conversa sua."),
            apply="contacts atualizar"),
    Setting("twitter_bot_sources", "list", [], "robos", N_("Aplicativos do Twitter/X que eram robôs"),
            N_("Nomes de aplicativos do Twitter/X que sempre contam como robô."),
            apply="contacts atualizar", example=N_("MeuRoboDeSeguidores")),
    Setting("twitter_human_sources", "list", [], "robos", N_("Aplicativos do Twitter/X que eram você"),
            N_("Nomes de aplicativos que nunca contam como robô (para corrigir um alarme falso)."),
            apply="contacts atualizar", example=N_("Meu Cliente")),
    # --- names
    Setting("org_name_rules", "bool", True, "nomes", N_("Reconhecer empresas pelo nome e pelo endereço"),
            N_("Um nome com palavra de negócio (\"Clínica\", \"Ltda\", \"Loja\") ou um endereço de balcão "
               "(contato@, vendas@) faz o contato contar como empresa, sem perguntar ao modelo."),
            apply="contacts orgs"),
    Setting("org_name_words", "list", [], "nomes", N_("Mais palavras de empresa"),
            N_("Palavras que, no nome de um contato, dizem que é empresa."), apply="contacts orgs",
            example=N_("cooperativa")),
    Setting("org_desk_addresses", "list", [], "nomes", N_("Mais endereços de balcão"),
            N_("O começo de um endereço (antes do @) que é de atendimento, não de uma pessoa."),
            apply="contacts orgs", example=N_("portaria")),
    Setting("person_name_guard", "bool", True, "nomes", N_("Proteger nomes de pessoa"),
            N_("Um nome e sobrenome comuns, sem palavra de empresa, continuam pessoa mesmo que o modelo tenha lido "
               "a correspondência (toda de trabalho) como de empresa."), apply="contacts orgs"),
    Setting("person_name_guard_min", "int", 8, "nomes", N_("Quantas pessoas com o primeiro nome para ser comum"),
            N_("Um primeiro nome é comum quando pelo menos este número de contatos o tem."),
            apply="contacts orgs", low=2, high=1000),
    Setting("estimate_gender", "bool", True, "nomes",
            N_("Estimar o gênero das pessoas pelo nome e pelas mensagens"),
            N_("Usa uma tabela pública de prenomes e pistas gramaticais nas conversas, saudações e fichas para mostrar "
               "mulher ou homem no perfil e filtrar na lista de pessoas. Desligado, o filtro e a linha do perfil somem; "
               "as correções feitas à mão continuam guardadas.")),
    Setting("people_list_everyone", "bool", False, "nomes",
            N_("Na lista de pessoas, mostrar também quem nunca trocou mensagem direta com você"),
            N_("Por padrão, a lista de pessoas abre só com quem já trocou e-mail ou mensagem individual com você "
               "(em qualquer sentido) ou sobre quem você registrou alguma informação. Os outros contatos — só em "
               "grupos, listas de e-mail ou agenda e redes — continuam guardados na base e aparecem na busca, nos "
               "filtros de camada ou com um clique. Ligue para abrir a lista sempre com todo mundo.")),
    Setting("mailing_list_domains", "list", [], "nomes", N_("Domínios de listas de e-mail"),
            N_("Domínios que só mandam listas e grupos (somam aos conhecidos, como googlegroups.com)."),
            apply="contacts identify", pattern=r"[a-z0-9.-]+\.[a-z]{2,}", example=N_("listas.exemplo.org")),
    Setting("community_list_people", "bool", True, "nomes",
            N_("Trazer quem só aparece nas listas de e-mail de uma comunidade que você também tem nos grupos de conversa"),
            N_("Quando uma lista ou conversa grande de e-mail tem bastante gente em comum com um grupo de conversa seu, "
               "traz os membros com nome de pessoa que nunca trocaram mensagem individual com você, para poder juntá-los "
               "aos perfis do grupo."),
            apply="contacts atualizar"),
    Setting("relay_domains", "list", [], "nomes", N_("Domínios de intermediários"),
            N_("Serviços que repassam mensagens por um endereço descartável (eventos, anúncios, aluguel): esses "
               "endereços não viram pessoas. Somam aos conhecidos, como luma-mail.com e reply.airbnb.com."),
            apply="contacts identify", pattern=r"[a-z0-9.-]+\.[a-z]{2,}", example=N_("mensagens.exemplo.com")),
    Setting("family_surnames", "list", [], "nomes", N_("Sobrenomes da sua família"),
            N_("Além do seu sobrenome, os de outros ramos da família (da mãe, de quem é casado com você). Quem tem "
               "um deles fica em dúvida como família, para você confirmar, e um palpite de família só aparece com "
               "um desses sinais."),
            apply="contacts atualizar", pattern=r"[^\s,;][^,;]{0,60}", example=N_("Silva")),
    Setting("academic_domains", "list", [], "nomes", N_("Começos de domínio de universidades"),
            N_("O sistema já reconhece domínios .edu, .ac e com \"univ\". Acrescente o começo do domínio de outras "
               "(\"minhafacul.\" para minhafacul.br): quem escreve de uma universidade não vira colega de trabalho."),
            apply="contacts atualizar", pattern=r"[a-z0-9][a-z0-9.-]*", example=N_("minhafacul.")),
    # --- closeness and circles
    Setting("closeness_close", "int", 20, "circulos", N_("\"Próximos\" a partir de"),
            N_("Proximidade de hoje a partir da qual alguém está entre os mais próximos."),
            low=1, high=100),
    Setting("closeness_present", "int", 8, "circulos", N_("\"Presentes\" a partir de"),
            N_("Proximidade de hoje a partir da qual alguém está presente (tem de ser menor que a de próximos)."),
            low=1, high=100),
    Setting("closeness_past_peak", "int", 12, "circulos", N_("\"Já foram próximos\" a partir de"),
            N_("Quem hoje está abaixo de \"presentes\" mas chegou a este ponto no auge conta como passado."),
            low=1, high=100),
    Setting("closeness_half_life_months", "int", 12, "circulos", N_("Meses até um contato pesar a metade"),
            N_("Na proximidade de hoje, cada dia de conversa perde metade do peso a cada tantos meses. "
               "Menos meses: o passado pesa menos."),
            apply="contacts circulos", low=3, high=60),
    Setting("closeness_silence_after_months", "int", 12, "circulos", N_("Meses de silêncio tolerados"),
            N_("Depois de tantos meses sem nenhum contato, a proximidade de hoje começa a cair além do normal: "
               "quem foi muito presente anos atrás sai de \"hoje\" e fica no auge."),
            apply="contacts circulos", low=1, high=120),
    Setting("closeness_silence_half_months", "int", 6, "circulos", N_("Queda no silêncio, em meses"),
            N_("Passado o silêncio tolerado, a proximidade de hoje cai à metade a cada tantos meses."),
            apply="contacts circulos", low=1, high=60),
    Setting("closeness_one_way_out_pct", "int", 70, "circulos",
            N_("Peso do dia em que só você escreveu, sem resposta (%)"),
            N_("Quando só você escreve num dia e a pessoa não escreve nos dias próximos, esse dia vale esta porcentagem de um dia com conversa dos dois lados."),
            apply="contacts circulos", low=0, high=100),
    Setting("closeness_one_way_in_pct", "int", 25, "circulos",
            N_("Peso do dia em que só a pessoa escreveu, sem resposta (%)"),
            N_("Quando só a pessoa escreve num dia e você não responde nos dias próximos, esse dia vale esta porcentagem (evita que avisos frequentes subam no topo)."),
            apply="contacts circulos", low=0, high=100),
    Setting("closeness_reply_days", "int", 7, "circulos",
            N_("Dias para contar como conversa respondida"),
            N_("Um dia em que só um lado escreveu ainda vale inteiro se o outro lado escreveu até tantos dias antes ou depois."),
            apply="contacts circulos", low=0, high=60),
    Setting("closeness_message_cap_words", "int", 100, "circulos",
            N_("Limite de palavras contadas por mensagem"),
            N_("Acima deste tamanho, uma mensagem longa pesa o mesmo que uma mensagem média, para que um único texto enorme não distorça a nota."),
            apply="contacts circulos", low=20, high=1000),
    Setting("circle_min_members", "int", 8, "circulos", N_("Tamanho mínimo de um círculo"),
            N_("Círculos com menos pessoas que isto ficam de fora."), apply="contacts circulos", low=2, high=500),
    # --- duplicate review
    Setting("review_include_distant", "bool", False, "revisar",
            N_("Incluir na revisão pares sem nenhuma proximidade"),
            N_("Por padrão, pares entre duas pessoas com proximidade zero (nunca conversaram com você) ficam fora da fila de duplicatas. Ligue se quiser revisar esses pares também.")),
    Setting("review_calib_auto_merge", "bool", False, "revisar",
            N_("Juntar sozinho quando a calibração tiver alta certeza"),
            N_("Quando ligado, pares acima do limiar calibrado nas suas decisões entram direto em \"O sistema juntou\", com motivo e opção de desfazer. Desligado por padrão até você conferir."),
            apply="contacts matches"),
    Setting("review_calib_low_precision", "int", 95, "revisar",
            N_("Precisão mínima para esconder como \"provavelmente diferentes\" (%)"),
            N_("Pares abaixo do ponto em que a validação cruzada acerta pelo menos esta porcentagem de pessoas diferentes saem da fila automaticamente."),
            apply="contacts matches", low=80, high=99),
    Setting("review_calib_high_precision", "int", 98, "revisar",
            N_("Precisão mínima para o sistema juntar sozinho (%)"),
            N_("Pares acima do ponto em que a validação cruzada acerta pelo menos esta porcentagem de mesma pessoa podem ser juntados sozinhos quando a opção acima estiver ligada."),
            apply="contacts matches", low=85, high=100),
    # --- local AI
    Setting("ollama_host", "text", "", "ia", N_("Endereço do Ollama"),
            N_("Endereço do Ollama de outra máquina sua, numa rede privada (por exemplo http://meu-servidor:11434). "
               "Vazio: o Ollama deste computador. O conteúdo das mensagens passa pela rede até essa máquina."),
            example=N_("http://meu-servidor:11434")),
    # --- stories
    Setting("story_people", "int", 300, "historias", N_("Pessoas do topo com história"),
            N_("Quantas pessoas mais presentes (hoje ou no auge) ganham história escrita. Quem já tem história continua sendo atualizado."),
            low=1, high=5000),
    Setting("story_reader_model", "text", DEFAULT_STORY_MODEL, "historias", N_("Modelo leitor das histórias"),
            N_("Modelo local no Ollama que lê os blocos de mensagens para tirar notas datadas e confere cada frase escrita."),
            pattern=r"\S+"),
    Setting("story_writer_model", "text", DEFAULT_STORY_MODEL, "historias", N_("Modelo escritor das histórias"),
            N_("Modelo local no Ollama que redige a história da relação a partir das notas e fichas."),
            pattern=r"\S+"),
    Setting("story_auto", "bool", False, "historias", N_("Manter as histórias em dia ao fim da atualização rápida"),
            N_("Quando ligado, o fim da atualização sem GPU refaz as histórias que ficaram atrasadas e escreve as que faltam, se o Ollama estiver respondendo; se não estiver, segue sem erro.")),
    Setting("sheets_min_messages", "int", 20, "historias", N_("Mensagens num ano para ganhar ficha"),
            N_("Quem trocou pelo menos este número de mensagens individuais num mesmo ano ganha notas datadas para o Perguntar, começando pelas pessoas mais próximas."),
            low=1, high=1000),
    Setting("sheets_budget_minutes", "int", 20, "historias", N_("Minutos por atualização para ler fichas"),
            N_("Quanto tempo cada atualização completa pode gastar lendo blocos novos e fichas anuais para o Perguntar. O que faltar fica para a próxima atualização."),
            low=1, high=720),
    Setting("model_requests_at_once", "int", 1, "historias", N_("Pedidos ao modelo ao mesmo tempo"),
            N_("Quantos blocos de conversa ler ao mesmo tempo nas fichas do Perguntar. Aumente só se o seu Ollama responde a vários pedidos juntos (OLLAMA_NUM_PARALLEL acima de 1); cada um ocupa mais memória."),
            low=1, high=4),
    # --- voice
    Setting("voice_model", "choice", "auto", "voz", N_("Modelo local de transcrição de voz"),
            N_("Qual modelo Whisper instalado neste computador usar para transcrever mensagens de voz. "
               "\"Melhor instalado\" escolhe o melhor modelo já presente no disco."),
            choices=VOICE_MODELS),
    Setting("voice_auto", "bool", False, "voz", N_("Transcrever mensagens de voz novas a cada atualização"),
            N_("Quando ligado, o fim da atualização transcreve os áudios novos neste computador antes de atualizar "
               "o índice do Perguntar. Se faltar motor ou modelo, ou se a transcrição falhar, a atualização segue sem erro.")),
    # --- online
    Setting("online.dns", "bool", False, "online", N_("DNS dos domínios de e-mail"),
            N_("Pergunta ao DNS se os domínios dos e-mails ainda recebem mensagem (só o domínio, em lotes) "
               "ao verificar e-mails."), apply="contacts emails --dns"),
    Setting("online.gravatar", "bool", False, "online", "Gravatar",
            N_("Procura foto e perfil público pelo hash do e-mail."), apply="contacts enrich --provider gravatar"),
    Setting("online.github", "bool", False, "online", "GitHub",
            N_("Procura o perfil público no GitHub pelo e-mail ou pelo nome de usuário."),
            apply="contacts enrich --provider github"),
    Setting("online.website", "bool", False, "online", N_("Site pessoal"),
            N_("Visita o site que a própria pessoa divulga na assinatura, respeitando o robots.txt."),
            apply="contacts enrich --provider website"),
)
BY_KEY = {s.key: s for s in SETTINGS}

_lock = threading.RLock()
_cache: dict = {"key": None, "data": {}, "values": None, "unreadable": False}
_held = threading.local()     # what this thread saw last, while inside held()
_changes = 0                  # how many times this program wrote the file or forgot it
HELD_SECONDS = 1.0


_PATH_CACHE: dict[tuple, Path] = {}


def path() -> Path:
    """The preferences file in use (cached per input: `get` calls this in loops):
    - an explicit `paths.CONFIG` (monkeypatched by tests, or set at start via CONTACTS_CONFIG / --demo);
    - else `CONTACTS_CONFIG` from the environment, when set;
    - else, if the active database (`db.DB` or `CONTACTS_DB`) is not the default
      `data/contacts.db`, a sibling file next to that database (matching `memoria.path()`),
      so another database never touches `data/config.json`."""
    from . import db

    key = (str(paths.CONFIG), str(paths.DATA), os.environ.get("CONTACTS_CONFIG"),
           os.environ.get("CONTACTS_DB"), str(db.DB))
    if (hit := _PATH_CACHE.get(key)) is not None:
        return hit
    _PATH_CACHE[key] = found = _path()
    return found


def _path() -> Path:
    default_cfg = paths.DATA / "config.json"
    cfg = Path(paths.CONFIG)
    if cfg.resolve() != default_cfg.resolve():
        return cfg
    if override := os.environ.get("CONTACTS_CONFIG"):
        return Path(override)
    from . import db

    default_db = paths.DATA / "contacts.db"
    active_db = Path(db.DB)
    if str(active_db) != ":memory:" and active_db.resolve() == default_db.resolve():
        if env_db := os.environ.get("CONTACTS_DB"):
            active_db = Path(env_db)
    if str(active_db) != ":memory:" and active_db.resolve() != default_db.resolve():
        return paths.config_for(active_db)
    return cfg


@contextlib.contextmanager
def held():
    """Inside, this thread looks at the file when it starts and then at most once a second:
    `get` is called tens of thousands of times in loops, and each look asks the disk. What
    this program saves, and another base opened inside, show at once; a change made by
    another program shows within that second, and always in the next request or job."""
    depth = getattr(_held, "depth", 0)
    if not depth:
        _held.seen = None
    _held.depth = depth + 1
    try:
        yield
    finally:
        _held.depth = depth
        if not depth:
            _held.seen = None


def _decode(blob: bytes) -> str:
    """The text of the file: UTF-8, with the mark Notepad puts first or without it; else in
    the system's own encoding, as older versions wrote it on Windows."""
    try:
        return blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        return blob.decode(locale.getpreferredencoding(False))


def read_file(file: Path) -> dict | None:
    """The preferences written in this file; None when there is none or it cannot be read."""
    try:
        data = json.loads(_decode(file.read_bytes()))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def raw() -> dict:
    """The whole file as a dict ({} when missing or unreadable), cached until it changes."""
    with _lock:
        file = path()
        try:
            info = file.stat()
        except OSError:
            if _cache["key"] != (str(file), None):
                _cache.update(key=(str(file), None), data={}, values=None, unreadable=False)
            return _cache["data"]
        key = (str(file), info.st_ino, info.st_mtime_ns, info.st_size)
        if _cache["key"] != key:
            data = read_file(file)
            _cache.update(key=key, data=data or {}, values=None, unreadable=data is None)
        return _cache["data"]


def _lookup(data: dict, key: str):
    node = data
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return KeyError
        node = node[part]
    return node


def validate(key: str, value):
    """`value` checked and normalized for setting `key`; ValueError (in the current language) when wrong."""
    s = BY_KEY.get(key)
    if s is None:
        raise ValueError(t("preferência desconhecida: {key}", key=key))
    label = t(s.label)
    if s.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(t("{label}: use sim ou não", label=label))
        return value
    if s.kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(t("{label}: use um número inteiro", label=label))
        try:
            number = int(str(value).strip()) if not isinstance(value, int) else value
        except ValueError:
            raise ValueError(t("{label}: use um número inteiro", label=label)) from None
        if (s.low is not None and number < s.low) or (s.high is not None and number > s.high):
            raise ValueError(t("{label}: entre {low} e {high}", label=label, low=s.low, high=s.high))
        return number
    if s.kind in ("text", "choice"):
        if not isinstance(value, str):
            raise ValueError(t("{label}: use um texto", label=label))
        text = value.strip()
        if s.key == "default_region":
            text = text.upper()
        if s.key == "ollama_host":
            if not text:
                return ""
            from . import ollama

            norm = ollama.normalize_host(text)
            if norm is None:
                raise ollama.HostError(t("Endereço do Ollama inválido: {address}.", address=text), code="invalid_host")
            ollama.check_private(norm)
            return "" if norm == ollama.LOCAL else norm
        if s.key in ("story_reader_model", "story_writer_model") and "cloud" in text.lower():
            raise ValueError(t("Modelo '{model}' roda fora desta máquina; recusado.", model=text))
        if s.kind == "choice" and text not in s.choices:
            raise ValueError(t("{label}: escolha entre {choices}", label=label, choices=", ".join(s.choices)))
        if s.pattern and not re.fullmatch(s.pattern, text):
            raise ValueError(t("{label}: valor inválido ({value})", label=label, value=text))
        return text
    if s.kind in ("multi", "order", "list"):
        if isinstance(value, str):
            value = [v for v in re.split(r"[,\n]", value)]
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(t("{label}: use uma lista", label=label))
        out: list[str] = []
        for item in (v.strip() for v in value):
            if not item:
                continue
            if s.kind in ("multi", "order") and item not in s.choices:
                raise ValueError(t("{label}: {item} não é uma opção", label=label, item=item))
            if s.key in ("me", "mailing_list_domains", "relay_domains", "org_name_words", "org_desk_addresses", "academic_domains"):
                item = item.lower()
            if s.pattern and not re.fullmatch(s.pattern, item):
                raise ValueError(t("{label}: valor inválido ({value})", label=label, value=item))
            if len(item) > 200:
                raise ValueError(t("{label}: valor longo demais", label=label))
            if item not in out:
                out.append(item)
        if s.kind == "multi":   # in the order of the choices, so the file reads the same way each time
            out = [c for c in s.choices if c in out]
        return out
    raise ValueError(t("tipo desconhecido: {kind}", kind=s.kind))


def _check_together(values: dict) -> None:
    if values["closeness_present"] >= values["closeness_close"]:
        raise ValueError(t("\"Presentes\" tem de começar abaixo de \"Próximos\""))


def _value(data: dict, s: Setting):
    found = _lookup(data, s.key)
    if found is KeyError:
        return s.default, None
    try:
        return validate(s.key, found), None
    except ValueError as exc:
        return s.default, str(exc)


def get(key: str):
    """The value of one setting: the file's when valid, else the default (a fresh copy of
    a list, so a caller may change it)."""
    value = values()[key]
    return list(value) if isinstance(value, list) else value


def values() -> dict:
    """{key: value} of every setting, worked out once per version of the file."""
    if not getattr(_held, "depth", 0):
        return _values_now()
    from . import db

    where = (_changes, paths.CONFIG, paths.DATA, db.DB)
    seen = _held.seen
    now = time.monotonic()
    if seen is None or now >= seen[0] or seen[1] != where:
        _held.seen = seen = (now + HELD_SECONDS, where, _values_now())
    return seen[2]


def version() -> tuple:
    """Another one as soon as this thread reads other preferences (or anything else in the file)."""
    with _lock:
        raw()
        file = (_changes, _cache["key"])
    return file, json.dumps(values(), sort_keys=True, default=str)


def _values_now() -> dict:
    with _lock:
        data = raw()
        if _cache["values"] is None:
            # in a fixed language: asking for the interface's own would ask for these values again
            with using(DEFAULT):
                _cache["values"] = {s.key: _value(data, s)[0] for s in SETTINGS}
        return _cache["values"]


def problems() -> list[tuple[str, str]]:
    """[(key, message)] for values in the file that were ignored (their defaults are used)."""
    with _lock:
        data = raw()
        out = [(s.key, message) for s in SETTINGS if (message := _value(data, s)[1])]
        current = _values_now()
    try:
        _check_together(current)
    except ValueError as exc:
        out.append(("closeness_present", str(exc)))
    return out


def describe() -> list[dict]:
    """Every setting with its value, for the Preferences screen."""
    with _lock:
        data = raw()
        out = []
        for s in SETTINGS:
            value, problem = _value(data, s)
            apply_key = APPLY_LABEL.get(s.apply) if s.apply else None
            choices = [
                {"value": c, "label": t(N_("Melhor instalado") if (s.key == "voice_model" and c == "auto") else LABEL.get(c, c))}
                for c in s.choices
            ]
            out.append({"key": s.key, "kind": s.kind, "group": s.group, "label": t(s.label), "help": t(s.help),
                        "apply": s.apply, "apply_label": t(apply_key) if apply_key else None,
                        "default": s.default, "value": value, "problem": problem,
                        "is_default": value == s.default, "example": t(s.example) if s.example else "",
                        "choices": choices,
                        "low": s.low, "high": s.high})
        return out


def save(updates: dict) -> dict:
    """Check `updates` ({key: value}) and write them into the file, keeping everything else.
    -> {"changed": [keys], "apply": [commands]}. ValueError when any value is wrong: then
    nothing is written."""
    if not isinstance(updates, dict):
        raise ValueError(t("esperava {preferência: valor}"))
    checked = {key: validate(key, value) for key, value in updates.items()}
    with _lock:
        current = _values_now()
        merged = {**current, **checked}
        _check_together(merged)
        changed = [key for key, value in checked.items() if value != current[key]]
        data = json.loads(json.dumps(raw()))   # a copy: the cache stays as read
        for key in changed:
            node = data
            *parents, last = key.split(".")
            for part in parents:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[last] = checked[key]
        if changed:
            write(data)
    apply = []
    for key in changed:
        if (command := BY_KEY[key].apply) and command not in apply:
            apply.append(command)
    return {"changed": changed, "apply": apply}


def write(data: dict) -> None:
    """Replace the file atomically, readable by the owner only."""
    with _lock:
        file = path()
        file.parent.mkdir(parents=True, exist_ok=True)
        raw()
        if _cache["unreadable"]:   # a typing mistake made by hand: his text is kept beside it
            kept = file.with_name(f"{file.stem}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}{file.suffix}")
            with os.fdopen(os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
                out.write(file.read_bytes())
        # a program that reads the file in a system encoding other than UTF-8 still reads ASCII
        ascii_only = locale.getpreferredencoding(False).lower().replace("-", "") != "utf8"
        tmp = file.with_name(f".{file.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp")
        try:
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
                out.write(json.dumps(data, ensure_ascii=ascii_only, indent=2) + "\n")
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, file)
        finally:
            if tmp.exists():
                tmp.unlink()
        reset_cache()


def reset_cache() -> None:
    global _changes
    with _lock:
        _changes += 1
        _cache.update(key=None, data={}, values=None, unreadable=False)
