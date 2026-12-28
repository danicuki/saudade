"""Instagram export importer (`sources_instagram.py`), across Layouts A (JSON folders),
B (legacy 2018-2020 root JSON), and C (Meta HTML folders), using strictly synthetic data."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from contacts import (
    closeness,
    db,
    dossier,
    interactions,
    paths,
    people,
    rewind,
    settings,
    sources,
    sources_instagram as ig,
)
from contacts.web import basic, context as web_context, data as web_data, messages_api

ROOT = Path(__file__).resolve().parents[1]

OWNER_USER = "dono.exemplo"
OWNER_NAME = "Dono Exemplo"
OWNER_EMAIL = "dono@exemplo.example"

TABLES = ("cards", "card_identities", "chat_threads", "chat_members", "chat_messages", "social_events")


def _mojibake(text: str) -> str:
    """Simulate Meta's JSON exporter bug: UTF-8 bytes decoded as Latin-1."""
    return text.encode("utf-8").decode("latin-1")


def _counts(con) -> list[int]:
    return [con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] for tbl in TABLES]


def _age(path: Path, days: float) -> Path:
    when = time.time() - days * 86400
    os.utime(path, (when, when))
    return path


# --- synthetic archive builders --------------------------------------------------------


def layout_a_files(*, prefix: str = "", include_profile: bool = True, include_chats: bool = True) -> dict[str, str]:
    p = f"{prefix.strip('/')}/" if prefix else ""
    files: dict[str, str] = {}
    if include_profile:
        files[f"{p}personal_information/personal_information/personal_information.json"] = json.dumps({
            "profile_user": [{
                "title": "User Information",
                "string_map_data": {
                    "Username": {"href": "", "value": OWNER_USER, "timestamp": 0},
                    "Name": {"href": "", "value": _mojibake(OWNER_NAME), "timestamp": 0},
                    "Email": {"href": "", "value": OWNER_EMAIL, "timestamp": 0},
                },
            }],
        })

    # Followers across _1 and _2, following (newer `title` + `/_u/` shape without `value`),
    # close friends, follow requests, blocked profiles, and removed suggestions.
    files[f"{p}connections/followers_and_following/followers_1.json"] = json.dumps([
        {
            "title": "",
            "string_list_data": [{
                "href": "https://www.instagram.com/ana.exemplo",
                "value": "ana.exemplo",
                "timestamp": 1_610_000_000,
            }],
        },
        {
            "title": "",
            "string_list_data": [{
                "href": "https://www.instagram.com/joao_modelo",
                "value": "joao_modelo",
                "timestamp": 1_620_000_000,
            }],
        },
    ])
    files[f"{p}connections/followers_and_following/followers_2.json"] = json.dumps([
        {
            "title": "",
            "string_list_data": [{
                "href": "https://www.instagram.com/seguidor.extra",
                "value": "seguidor.extra",
                "timestamp": 1_630_000_000,
            }],
        },
    ])
    files[f"{p}connections/followers_and_following/following.json"] = json.dumps({
        "relationships_following": [
            {
                "title": "ana.exemplo",
                "string_list_data": [{
                    "href": "https://www.instagram.com/_u/ana.exemplo",
                    "timestamp": 1_615_000_000,
                }],
            },
            {
                "title": "beto.ficticio",
                "string_list_data": [{
                    "href": "https://www.instagram.com/_u/beto.ficticio",
                    "timestamp": 1_625_000_000,
                }],
            },
        ],
    })
    files[f"{p}connections/followers_and_following/close_friends.json"] = json.dumps({
        "relationships_close_friends": [{
            "title": "",
            "string_list_data": [{
                "href": "https://www.instagram.com/ana.exemplo",
                "value": "ana.exemplo",
                "timestamp": 1_616_000_000,
            }],
        }],
    })
    files[f"{p}connections/followers_and_following/blocked_profiles.json"] = json.dumps({
        "relationships_blocked_users": [{
            "title": "conta.bloqueada",
            "string_list_data": [{
                "href": "https://www.instagram.com/_u/conta.bloqueada",
                "timestamp": 1_640_000_000,
            }],
        }],
    })
    files[f"{p}connections/followers_and_following/pending_follow_requests.json"] = json.dumps({
        "relationships_follow_requests_sent": [{
            "title": "",
            "string_list_data": [{
                "href": "https://www.instagram.com/pedido.enviado",
                "value": "pedido.enviado",
                "timestamp": 1_645_000_000,
            }],
        }],
    })
    files[f"{p}connections/followers_and_following/removed_suggestions.json"] = json.dumps({
        "relationships_dismissed_suggested_users": [{
            "title": "",
            "string_list_data": [{
                "href": "https://www.instagram.com/sugestao.ignorada",
                "value": "sugestao.ignorada",
                "timestamp": 1_646_000_000,
            }],
        }],
    })

    # Uploaded contacts: Portuguese, English, and unknown-language keys.
    files[f"{p}connections/contacts/synced_contacts.json"] = json.dumps({
        "contacts_contact_info": [
            {
                "string_map_data": {
                    "Nome": {"value": _mojibake("João")},
                    "Sobrenome": {"value": "Modelo"},
                    _mojibake("Informações de contato"): {"value": "joao@modelo.example"},
                },
            },
            {
                "string_map_data": {
                    "First Name": {"value": "Ana"},
                    "Last Name": {"value": "Exemplo"},
                    "Contact Information": {"value": "+55 11 90000-0101"},
                },
            },
            {
                "string_map_data": {
                    "Etunimi": {"value": "Eva"},
                    "Sukunimi": {"value": "Inventada"},
                    "Yhteystieto": {"value": "eva@inventada.example"},
                    "Tuontiaika": {"value": "", "timestamp": 1_600_000_000},
                },
            },
            {
                "string_map_data": {
                    "First Name": {"value": "SemContato"},
                    "Contact Information": {"value": "invalido"},
                },
            },
        ],
    })

    # Likes, comments, and story interactions (both for known friend `ana.exemplo` and unknown viral account).
    files[f"{p}your_instagram_activity/likes/liked_posts.json"] = json.dumps({
        "likes_media_likes": [
            {
                "title": "ana.exemplo",
                "string_list_data": [{"href": "https://www.instagram.com/p/abc/", "value": _mojibake("❤️"), "timestamp": 1_650_000_000}],
            },
            {
                "title": "pagina.viral.aleatoria",
                "string_list_data": [{"href": "https://www.instagram.com/p/xyz/", "value": _mojibake("❤️"), "timestamp": 1_650_000_100}],
            },
        ],
    })
    files[f"{p}your_instagram_activity/comments/post_comments_1.json"] = json.dumps([
        {
            "string_map_data": {
                "Comment": {"value": _mojibake("Parabéns pela conquista!")},
                "Media Owner": {"value": "ana.exemplo"},
                "Time": {"timestamp": 1_651_000_000},
            },
        },
    ])
    files[f"{p}your_instagram_activity/story_interactions/story_likes.json"] = json.dumps({
        "story_activities_story_likes": [
            {"title": "beto.ficticio", "string_list_data": [{"timestamp": 1_652_000_000}]},
        ],
    })

    if include_chats:
        # 1. One-to-one chat with Ana Exemplo across message_1.json and message_2.json, folder has @username.
        files[f"{p}your_instagram_activity/messages/inbox/ana.exemplo_1001/message_1.json"] = json.dumps({
            "participants": [{"name": "Ana Exemplo"}, {"name": _mojibake(OWNER_NAME)}],
            "title": "Ana Exemplo",
            "is_still_participant": True,
            "thread_path": "inbox/ana.exemplo_1001",
            "messages": [
                {
                    "sender_name": _mojibake(OWNER_NAME),
                    "timestamp_ms": 1_700_000_400_000,
                    "content": _mojibake("A chamada de vídeo terminou"),
                    "call_duration": 185,
                },
                {
                    "sender_name": _mojibake(OWNER_NAME),
                    "timestamp_ms": 1_700_000_390_000,
                    "content": _mojibake("Você iniciou uma chamada de vídeo"),
                },
                {
                    "sender_name": "Ana Exemplo",
                    "timestamp_ms": 1_700_000_300_000,
                    "content": _mojibake("Reagiu com ❤️ à sua mensagem"),
                },
                {
                    "sender_name": _mojibake(OWNER_NAME),
                    "timestamp_ms": 1_700_000_250_000,
                    "content": _mojibake("Você curtiu uma mensagem"),
                },
                {
                    "sender_name": "Ana Exemplo",
                    "timestamp_ms": 1_700_000_220_000,
                    "content": "Liked a message",
                },
                {
                    "sender_name": "Ana Exemplo",
                    "timestamp_ms": 1_700_000_200_000,
                    "content": _mojibake("Que ótimo falar com você! 😀"),
                    "reactions": [{"reaction": _mojibake("❤️"), "actor": _mojibake(OWNER_NAME)}],
                },
            ],
        })
        files[f"{p}your_instagram_activity/messages/inbox/ana.exemplo_1001/message_2.json"] = json.dumps({
            "participants": [{"name": "Ana Exemplo"}, {"name": _mojibake(OWNER_NAME)}],
            "title": "Ana Exemplo",
            "is_still_participant": True,
            "thread_path": "inbox/ana.exemplo_1001",
            "messages": [
                {
                    "sender_name": _mojibake(OWNER_NAME),
                    "timestamp_ms": 1_700_000_100_000,
                    "content": _mojibake("Oi Ana, tudo bem?"),
                },
            ],
        })

        # 2. Message request chat with blocked user (participant display name equals known @username).
        files[f"{p}your_instagram_activity/messages/message_requests/contabloqueada_1002/message_1.json"] = json.dumps({
            "participants": [{"name": "conta.bloqueada"}, {"name": _mojibake(OWNER_NAME)}],
            "title": "conta.bloqueada",
            "thread_path": "message_requests/contabloqueada_1002",
            "messages": [
                {
                    "sender_name": "conta.bloqueada",
                    "timestamp_ms": 1_639_000_000_000,
                    "content": "Oi!",
                },
            ],
        })

        # 3. Group chat mixing known @username (`joao_modelo` as display name) and display-name-only member
        #    (`Carla Fictícia`, with mojibake) + group system line + deleted account thread.
        files[f"{p}your_instagram_activity/messages/inbox/turmadopandeiro_2001/message_1.json"] = json.dumps({
            "participants": [
                {"name": "joao_modelo"},
                {"name": _mojibake("Carla Fictícia")},
                {"name": _mojibake(OWNER_NAME)},
            ],
            "title": _mojibake("Turma do Pandeiro"),
            "thread_path": "inbox/turmadopandeiro_2001",
            "messages": [
                {
                    "sender_name": _mojibake("Carla Fictícia"),
                    "timestamp_ms": 1_700_010_300_000,
                    "content": _mojibake("Carla Fictícia saiu do grupo."),
                },
                {
                    "sender_name": _mojibake("Carla Fictícia"),
                    "timestamp_ms": 1_700_010_200_000,
                    "content": _mojibake("Nos vemos no sábado!"),
                },
                {
                    "sender_name": "joao_modelo",
                    "timestamp_ms": 1_700_010_100_000,
                    "content": _mojibake("Levo o pandeiro novo"),
                },
            ],
        })

        # 4. Deleted account thread (no identifiable person besides owner -> skipped).
        files[f"{p}your_instagram_activity/messages/inbox/instagramuser_3001/message_1.json"] = json.dumps({
            "participants": [{"name": "Instagram User"}, {"name": _mojibake(OWNER_NAME)}],
            "title": "Instagram User",
            "thread_path": "inbox/instagramuser_3001",
            "messages": [
                {"sender_name": "Instagram User", "timestamp_ms": 1_690_000_000_000, "content": "oi"},
            ],
        })
    return files


def layout_b_files() -> dict[str, str]:
    return {
        "profile.json": json.dumps({
            "username": OWNER_USER,
            "name": OWNER_NAME,
            "email": OWNER_EMAIL,
            "date_joined": "2014-06-01T10:00:00",
        }),
        "connections.json": json.dumps({
            "followers": {
                "ana.exemplo": "2019-03-05T14:22:10+00:00",
                "lucas_antigo": "2018-11-01T09:00:00+00:00",
            },
            "following": {
                "ana.exemplo": "2019-03-05T14:25:00+00:00",
            },
            "close_friends": {
                "ana.exemplo": "2019-04-10T12:00:00+00:00",
            },
            "blocked_users": {
                "spam.antigo": "2020-01-15T08:30:00+00:00",
            },
            "follow_requests_sent": {
                "pedido.antigo": "2020-02-01T18:00:00+00:00",
            },
            "hashtags_following": {
                "fotografia": "2019-01-01T00:00:00+00:00",
            },
        }),
        "messages.json": json.dumps([
            {
                "participants": [OWNER_USER, "ana.exemplo"],
                "conversation": [
                    {
                        "sender": OWNER_USER,
                        "created_at": "2019-03-06T15:00:00+00:00",
                        "video_call_action": {"action": "video_call_ended", "duration": 90},
                    },
                    {
                        "sender": "ana.exemplo",
                        "created_at": "2019-03-05T14:30:00+00:00",
                        "text": "Tudo ótimo por aqui!",
                    },
                    {
                        "sender": OWNER_USER,
                        "created_at": "2019-03-05T14:22:10+00:00",
                        "text": "Oi Ana, quanto tempo!",
                    },
                ],
            },
            {
                "participants": [OWNER_USER, "ana.exemplo", "lucas_antigo"],
                "conversation": [
                    {
                        "sender": "lucas_antigo",
                        "created_at": "2019-05-01T20:00:00+00:00",
                        "text": "Bora marcar um café!",
                    },
                ],
            },
        ]),
        "contacts.json": json.dumps([
            {"first_name": "Ana", "last_name": "Exemplo", "contact": "ana@amigo.example"},
        ]),
        "comments.json": json.dumps({
            "media_comments": [
                ["2019-06-10T11:00:00+00:00", "Foto incrível!", "ana.exemplo"],
            ],
        }),
        "likes.json": json.dumps({
            "media_likes": [
                ["2019-06-10T10:59:00+00:00", "ana.exemplo"],
                ["2019-06-11T10:00:00+00:00", "conta.desconhecida"],
            ],
        }),
    }


def _html_page(body: str, title: str = "Instagram") -> str:
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>x</title></head>'
        f'<body><header><h1>{title}</h1></header><main>{body}</main></body></html>'
    )


def _html_msg(sender: str, when: str, text: str = "", caption: str = "") -> str:
    extra = f"<div>{caption}</div>" if caption else ""
    return (
        f'<section class="_a6-g"><h2 class="_2ph_ _a6-h _a6-i">{sender}</h2>'
        f'<div class="_2ph_ _a6-p"><div><div></div><div>{text}</div><div></div><div></div>{extra}</div></div>'
        f'<footer class="_3-94 _a6-o"><div class="_a72d">{when}</div></footer></section>'
    )


def layout_c_files() -> dict[str, str]:
    d1 = "mar 05, 2022 3:04:05 da tarde/noite"
    d2 = "mar 05, 2022 3:10:00 da tarde/noite"
    return {
        "logged_information/location/timezone.html": _html_page(
            '<section class="_a6-g"><div class="_a6-p"><table>'
            '<tr><td class="_a6_q">Fuso horário</td><td class="_a6_r">UTC</td></tr>'
            "</table></div></section>"
        ),
        "personal_information/personal_information/personal_information.html": _html_page(
            '<table>'
            f'<tr><td class="_a6_q">Nome de usuário</td><td class="_a6_r">{OWNER_USER}</td></tr>'
            f'<tr><td class="_a6_q">Nome</td><td class="_a6_r">{OWNER_NAME}</td></tr>'
            f'<tr><td class="_a6_q">E-mail</td><td class="_a6_r">{OWNER_EMAIL}</td></tr>'
            "</table>"
        ),
        "connections/followers_and_following/followers_1.html": _html_page(
            '<section class="_a6-g"><div><a href="https://www.instagram.com/ana.exemplo">ana.exemplo</a></div>'
            f'<footer><div class="_a72d">{d1}</div></footer></section>'
        ),
        "connections/followers_and_following/following.html": _html_page(
            '<section class="_a6-g"><h2>ana.exemplo</h2>'
            '<div><a href="https://www.instagram.com/_u/ana.exemplo">https://www.instagram.com/_u/ana.exemplo</a></div>'
            f'<footer><div class="_a72d">{d1}</div></footer></section>'
        ),
        "connections/followers_and_following/blocked_profiles.html": _html_page(
            '<section class="_a6-g"><h2>bloqueado.html</h2>'
            f'<footer><div class="_a72d">{d2}</div></footer></section>'
        ),
        "connections/contacts/synced_contacts.html": _html_page(
            '<section class="_a6-g"><table>'
            '<tr><td class="_a6_q">Nome</td><td class="_a6_r">Ana</td></tr>'
            '<tr><td class="_a6_q">Sobrenome</td><td class="_a6_r">Exemplo</td></tr>'
            '<tr><td class="_a6_q">Informações de contato</td><td class="_a6_r">ana.html@amigo.example</td></tr>'
            "</table></section>"
        ),
        "your_instagram_activity/likes/liked_posts.html": _html_page(
            f'<section class="_a6-g"><h2>ana.exemplo</h2><footer><div class="_a72d">{d2}</div></footer></section>'
        ),
        "your_instagram_activity/comments/post_comments_1.html": _html_page(
            '<section class="_a6-g"><table>'
            '<tr><td class="_a6_q">Comentário</td><td class="_a6_r">Boa!</td></tr>'
            '<tr><td class="_a6_q">Dono da mídia</td><td class="_a6_r">ana.exemplo</td></tr>'
            f'</table><footer><div class="_a72d">{d2}</div></footer></section>'
        ),
        "your_instagram_activity/messages/inbox/ana.exemplo_9001/message_1.html": _html_page(
            _html_msg("Ana Exemplo", d2, "Curtiu uma mensagem")
            + _html_msg(OWNER_NAME, d2, "Você ligou para Ana Exemplo.", caption="Duração: 2 minutos")
            + _html_msg("Ana Exemplo", d2, "Oi pelo HTML!")
            + _html_msg(OWNER_NAME, d1, "Olá Ana!"),
            title="Ana Exemplo",
        ),
    }


# The markup Meta writes in an HTML download today: every record is a <div> (not a <section>)
# with these classes, a date is a plain line that closes the record (no <footer>), and a
# labelled row is often one cell holding the label and, inside it, the value.
_BOX = "pam _3-95 _2ph- _a6-g uiBoxWhite noborder"
_SENDER = "_3-95 _2pim _a6-h _a6-i"


def _box_page(body: str, title: str = "Instagram") -> str:
    return (
        '<html><head><meta charset="utf-8"><title>x</title></head><body class="_5vb_ _2yq _a7o5">'
        f'<div class="_li"><div class="_as_0"><header class="_as-_ _a70a"><div class="_a70d"><h1>{title}</h1></div>'
        f'</header><main class="_a706">{body}</main></div></div></body></html>'
    )


def _box(inner: str) -> str:
    return f'<div class="{_BOX}">{inner}</div>'


def _box_msg(sender: str, when: str, text: str = "", share: str = "", extra: str = "") -> str:
    return _box(
        f'<h2 class="{_SENDER}">{sender}</h2>'
        f'<div class="_3-95 _a6-p"><div><div></div><div>{text}</div><div>{share}</div><div></div>{extra}</div></div>'
        f'<div class="_3-94 _a6-o">{when}</div>'
    )


def _one_cell(label: str, value: str) -> str:
    return f'<tr><td class="_2pin _a6_q">{label}<div><div>{value}</div></div></td></tr>'


def _two_cells(label: str, value: str) -> str:
    return f'<tr><td class="_a6_q">{label}</td><td class="_2piu _a6_r">{value}</td></tr>'


def _liked_post(username: str, name: str, when: str) -> str:
    """A liked post: the record holds smaller records, down to its owner's card."""
    owner = _box('<div class="_a6-p"><table>'
                 + _two_cells("URL", f"https://www.instagram.com/{username}")
                 + _two_cells("Name", name) + _two_cells("Username", username) + "</table></div>")
    card = _box(f'<h2 class="{_SENDER}">Owner</h2><div class="_a6-p">'
                + _box(f'<div class="_a6-p"><table><tr><td class="_a6_q"><div>{owner}</div></td></tr></table></div>')
                + "</div>")
    post = _box('<div class="_a6-p"><table>'
                '<tr><td class="_a6_q">URL<div><a href="https://www.instagram.com/p/Abc123xyz/">'
                "https://www.instagram.com/p/Abc123xyz/</a></div></td></tr>"
                f'<tr><td class="_a6_q"><div>{card}</div></td></tr></table></div>')
    return _box(f'<div class="_3-95 _a6-p">{post}</div><div class="_3-94 _a6-o">{when}</div>')


BOX_D1 = "Mar 05, 2022 3:04 pm"
BOX_D2 = "Mar 05, 2022 3:10 pm"
BOX_D3 = "Dec 31, 2023 12:05 am"


def layout_c_box_files() -> dict[str, str]:
    link = '<div><div><a target="_blank" href="https://www.instagram.com/{u}">{u}</a></div><div>{d}</div></div>'
    return {
        "start_here.html": _box_page(""),
        "personal_information/personal_information/personal_information.html": _box_page(_box(
            '<h2 class="_3-95 _2pim _a6-h _a6-i">User information</h2><div class="_a6-p"><table>'
            '<tr><td class="_2pin _a6_q">Profile photo<div><div><a href="media/other/1.jpg">'
            '<img class="_a6_o _3-96" src="media/other/1.jpg"></a></div></div></td></tr>'
            + _one_cell("Email address", OWNER_EMAIL) + _one_cell("Phone number confirmed", "True")
            + _one_cell("Username", OWNER_USER) + _one_cell("Name", OWNER_NAME) + _one_cell("Private account", "False")
            + "</table></div>"
        )),
        "personal_information/personal_information/instagram_profile_information.html": _box_page(_box(
            '<div class="_a6-p"><table>' + _one_cell("Contact syncing", "False") + _one_cell("Last login", BOX_D1)
            + _one_cell("First story time", BOX_D1) + "</table></div>"
        )),
        "connections/followers_and_following/followers_1.html": _box_page(
            _box('<div class="_a6-p">' + link.format(u="ana.exemplo", d=BOX_D1) + "</div>")
            + _box('<div class="_a6-p">' + link.format(u="caio.inventado", d=BOX_D2) + "</div>")
        ),
        "connections/followers_and_following/following.html": _box_page(
            _box(f'<h2 class="{_SENDER}">ana.exemplo</h2><div class="_a6-p"><div><div>'
                 '<a target="_blank" href="https://www.instagram.com/_u/ana.exemplo">https://www.instagram.com/_u/ana.exemplo</a>'
                 f"</div><div>{BOX_D1}</div></div></div>")
        ),
        "connections/followers_and_following/blocked_profiles.html": _box_page(
            _box(f'<h2 class="{_SENDER}">bloqueado.caixa</h2><div class="_a6-p"><div><div>{BOX_D2}</div></div></div>')
        ),
        "your_instagram_activity/likes/liked_posts.html": _box_page(
            _liked_post("ana.exemplo", "Ana Exemplo", BOX_D2) + _liked_post("pagina.viral.caixa", "Página Viral", BOX_D3)
        ),
        "your_instagram_activity/story_interactions/story_likes.html": _box_page(
            _box(f'<h2 class="{_SENDER}">ana.exemplo</h2><div class="_a6-p"><div><div>{BOX_D3}</div></div></div>')
        ),
        "your_instagram_activity/comments/post_comments_1.html": _box_page(_box(
            '<div class="_a6-p"><div><div><div><a href="media/posts/2.jpg"><img class="_a6_o _3-96" src="media/posts/2.jpg">'
            "</a></div></div></div><table>" + _one_cell("Comment", "Que foto boa!") + _one_cell("Media Owner", "ana.exemplo")
            + f'<tr><td class="_2pin _a6_q">Time</td><td class="_2pin _2piu _a6_r">{BOX_D2}</td></tr></table></div>'
        )),
        "your_instagram_activity/messages/inbox/anaexemplo_9001/message_1.html": _box_page(
            _box_msg("Ana Exemplo", BOX_D3, "Liked a message")
            + _box_msg("Ana Exemplo", BOX_D3, "", share='<a href="https://www.instagram.com/reel/Zz9/">https://www.instagram.com/reel/Zz9/</a>')
            + _box_msg(OWNER_NAME, BOX_D2, "", extra='<div><audio src="your_instagram_activity/messages/inbox/anaexemplo_9001/audio/a1.mp4" controls="1"></audio></div>')
            + _box_msg("Ana Exemplo", BOX_D2, "Oi pela caixa nova!",
                       extra='<ul class="_a6-q"><li><span>&#10084;' + OWNER_NAME + f"</span><span> ({BOX_D2})</span></li></ul>")
            + _box_msg(OWNER_NAME, BOX_D1, "Olá Ana, quanto tempo!"),
            title="Ana Exemplo",
        ),
        "your_instagram_activity/messages/inbox/turmadovolei_9002/message_1.html": _box_page(
            _box(f'<h2 class="_a6-h">Participants: {OWNER_NAME}, Ana Exemplo, Caio Inventado</h2>')
            + _box('<h2 class="_a6-h">Group invitation link: https://ig.me/j/Inventado/</h2>')
            + _box_msg("Caio Inventado", BOX_D3, "Levo a rede")
            + _box_msg("Ana Exemplo", BOX_D2, "Quadra reservada"),
            title="Turma do Vôlei",
        ),
        "your_instagram_activity/messages/message_requests/desconhecidainventada_9003/message_1.html": _box_page(
            _box('<h2 class="_a6-h">Mailbox thread pending</h2>')
            + _box_msg("Desconhecida Inventada", BOX_D3, "Oi, podemos conversar?"),
            title="Desconhecida Inventada",
        ),
        "your_instagram_activity/messages/chats.html": _box_page(
            _box('<h2 class="_a6-h"><a href="your_instagram_activity/messages/inbox/anaexemplo_9001/message_1.html">Ana Exemplo</a></h2>')
        ),
    }


def write_zip(path: Path, files: dict[str, str | bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return path


@pytest.fixture
def con(monkeypatch):
    monkeypatch.setattr(sources, "_config", lambda: {})
    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    yield c
    c.close()


# --- tests: Layout A, B, C -------------------------------------------------------------


def test_layout_a_import_accents_calls_system_lines_social_and_unknown_contact_keys(con, tmp_path):
    zpath = write_zip(tmp_path / "ig-a.zip", layout_a_files(prefix="instagram-dono-2026-01-01"))
    r = ig.import_instagram(con, zpath)
    assert r is not None
    assert r["layouts"] == ["json_folders"]
    assert r["direct"] == 2  # Ana Exemplo + conta.bloqueada (Instagram User thread skipped)
    assert r["groups"] == 1  # Turma do Pandeiro
    assert r["skipped_threads"] == 1
    assert r["calls"] == 1
    assert r["system_notices"] == 5  # 3 reaction/like lines + 1 call start + 1 group leave
    assert r["mine"] == 2  # "Oi Ana, tudo bem?" + 1 video call
    assert r["received"] == 4  # Ana's reply + conta.bloqueada's "Oi!" + 2 group messages
    assert r["followers"] == 3 and r["following"] == 2 and r["mutual"] == 1
    assert r["close_friends"] == 1 and r["blocked"] == 1
    assert r["uploaded"] == 3 and r["uploaded_email"] == 2 and r["uploaded_phone"] == 1

    # Mojibake repaired in messages, group title, and cards
    texts = [
        txt for (txt,) in con.execute(
            "SELECT text FROM chat_messages WHERE source_id IS NULL OR 1=1 ORDER BY ts"
        )
        if txt is not None
    ] if False else [
        txt for (txt,) in con.execute("SELECT text FROM chat_messages WHERE text IS NOT NULL ORDER BY ts")
    ]
    assert "Que ótimo falar com você! 😀" in texts
    assert "Nos vemos no sábado!" in texts
    assert "Levo o pandeiro novo" in texts
    assert not any("curtiu uma mensagem" in t.lower() or "liked a message" in t.lower() or "reagiu" in t.lower() for t in texts)

    group_title = con.execute("SELECT title FROM chat_threads WHERE source = 'instagram' AND is_group = 1").fetchone()[0]
    assert group_title == "Turma do Pandeiro"

    # Ana linked to @ana.exemplo via 1-to-1 folder `ana.exemplo_1001` AND given her display name "Ana Exemplo"
    ana_card = con.execute(
        "SELECT c.name, c.nickname FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
        " JOIN identities i ON i.id = ci.identity_id WHERE i.kind = 'instagram' AND i.value = 'ana.exemplo'"
    ).fetchone()
    assert ana_card == ("Ana Exemplo", "ana.exemplo")

    # Carla Fictícia (only in group DM, not a known @username) enters by display name `name:carla ficticia`
    carla_card = con.execute(
        "SELECT c.name, c.nickname, i.value FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
        " JOIN identities i ON i.id = ci.identity_id WHERE c.origin = 'instagram' AND c.name = 'Carla Fictícia'"
    ).fetchone()
    assert carla_card == ("Carla Fictícia", "", "name:carla ficticia")

    # Viral stranger from liked_posts.json alone did NOT become a card/person, while Ana's like & comment did
    assert con.execute("SELECT 1 FROM identities WHERE kind = 'instagram' AND value = 'pagina.viral.aleatoria'").fetchone() is None
    ana_events = dict(con.execute(
        "SELECT e.kind, COUNT(*) FROM social_events e JOIN identities i ON i.id = e.identity_id"
        " WHERE e.source = 'instagram' AND i.value = 'ana.exemplo' GROUP BY e.kind"
    ).fetchall())
    assert ana_events == {"follower": 1, "follow": 1, "close_friend": 1, "like": 1, "comment": 1}

    # Unknown-language uploaded contact ("Etunimi"/"Sukunimi"/"Yhteystieto") parsed by shape & position
    eva = con.execute(
        "SELECT c.name, c.given, c.family, i.kind, i.value FROM cards c"
        " JOIN card_identities ci ON ci.card_id = c.id JOIN identities i ON i.id = ci.identity_id"
        " WHERE c.source = 'synced_contacts' AND i.value = 'eva@inventada.example'"
    ).fetchone()
    assert eva == ("Eva Inventada", "Eva", "Inventada", "email", "eva@inventada.example")


def test_layout_b_legacy_root_json(con, tmp_path):
    zpath = write_zip(tmp_path / "ig-2019.zip", layout_b_files())
    r = ig.import_instagram(con, zpath)
    assert r is not None
    assert r["layouts"] == ["json_legacy"]
    assert r["direct"] == 1 and r["groups"] == 1
    assert r["mine"] == 2 and r["received"] == 2 and r["calls"] == 1
    assert r["followers"] == 2 and r["following"] == 1 and r["mutual"] == 1
    assert r["close_friends"] == 1 and r["blocked"] == 1
    assert r["uploaded"] == 1 and r["uploaded_email"] == 1
    # Hashtags in connections.json and stranger in likes.json never create person cards
    ident_vals = {v for (v,) in con.execute("SELECT value FROM identities WHERE kind = 'instagram'")}
    assert "fotografia" not in ident_vals and "conta.desconhecida" not in ident_vals
    assert {"ana.exemplo", "lucas_antigo", "spam.antigo", "pedido.antigo"} <= ident_vals


def test_layout_c_html_export(con, tmp_path):
    zpath = write_zip(tmp_path / "ig-html.zip", layout_c_files())
    r = ig.import_instagram(con, zpath)
    assert r is not None
    assert r["layouts"] == ["html_folders"]
    assert r["direct"] == 1 and r["groups"] == 0
    assert r["mine"] == 2 and r["received"] == 1 and r["calls"] == 1
    assert r["system_notices"] == 1
    assert r["followers"] == 1 and r["following"] == 1 and r["blocked"] == 1
    assert r["uploaded"] == 1 and r["uploaded_email"] == 1


def _utc(y, mo, d, h, mi) -> int:
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp())


def test_html_export_in_the_div_markup_meta_writes_today(con, tmp_path):
    """Records are <div class="… _a6-g …">, dates are a closing line without a <footer>, and
    labelled rows are one cell (label, with the value inside it)."""
    zpath = write_zip(tmp_path / "ig-box.zip", layout_c_box_files())
    with ig.Export([zpath]) as export:
        assert ig.parse_owner_profile(export) == {"username": OWNER_USER, "name": OWNER_NAME, "email": OWNER_EMAIL}
    r = ig.import_instagram(con, zpath)
    assert r is not None and r["layouts"] == ["html_folders"]
    assert r["direct"] == 2 and r["groups"] == 1          # Ana, the message request, the volleyball group
    assert r["mine"] == 2 and r["received"] == 5 and r["system_notices"] == 1
    assert r["followers"] == 2 and r["following"] == 1 and r["mutual"] == 1 and r["blocked"] == 1

    # every message has its date, read from the line that closes the record
    rows = con.execute(
        "SELECT m.ts, m.from_me, m.kind, m.text FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
        " WHERE t.source = 'instagram' AND t.is_group = 0 AND t.ext_id LIKE 'inbox/%' ORDER BY m.ts, m.id"
    ).fetchall()
    assert rows == [
        (_utc(2022, 3, 5, 15, 4), 1, "text", "Olá Ana, quanto tempo!"),
        (_utc(2022, 3, 5, 15, 10), 0, "text", "Oi pela caixa nova!"),
        (_utc(2022, 3, 5, 15, 10), 1, "media", None),
        (_utc(2023, 12, 31, 0, 5), 0, "media", "https://www.instagram.com/reel/Zz9/"),
    ]
    assert con.execute("SELECT COUNT(*) FROM chat_messages WHERE ts IS NULL").fetchone()[0] == 0
    group = con.execute("SELECT title, (SELECT COUNT(*) FROM chat_members cm WHERE cm.thread_id = t.id)"
                        " FROM chat_threads t WHERE source = 'instagram' AND is_group = 1").fetchone()
    assert group == ("Turma do Vôlei", 2)

    # lists, likes and comments: the right account, each with its date
    events = con.execute(
        "SELECT i.value, e.kind, e.ts FROM social_events e JOIN identities i ON i.id = e.identity_id"
        " WHERE e.source = 'instagram' ORDER BY i.value, e.kind, e.ts"
    ).fetchall()
    assert events == [
        ("ana.exemplo", "comment", _utc(2022, 3, 5, 15, 10)),
        ("ana.exemplo", "follow", _utc(2022, 3, 5, 15, 4)),
        ("ana.exemplo", "follower", _utc(2022, 3, 5, 15, 4)),
        ("ana.exemplo", "like", _utc(2022, 3, 5, 15, 10)),
        ("ana.exemplo", "like", _utc(2023, 12, 31, 0, 5)),
        ("bloqueado.caixa", "block", _utc(2022, 3, 5, 15, 10)),
        ("caio.inventado", "follower", _utc(2022, 3, 5, 15, 10)),
    ]
    # a liked post names its owner in a row: the heading "Owner" and the post's link are not accounts
    for wrong in ("owner", "p", "abc123xyz", "pagina.viral.caixa"):
        assert con.execute("SELECT 1 FROM identities WHERE kind = 'instagram' AND value = ?", (wrong,)).fetchone() is None

    # the measurement names no label of these pages as unknown
    m = ig.measure_archive(zpath)
    assert m["unknown_keys"] == [] and not m["owner_unresolved"]
    assert m["conversations"]["direct"] == 2 and m["conversations"]["groups"] == 1 and m["conversations"]["mine"] == 2


def test_owner_fallback_without_profile_file(con, tmp_path):
    # Without personal_information.json, owner is present in all 3 threads -> deduced unambiguously.
    files = layout_a_files(include_profile=False)
    zpath = write_zip(tmp_path / "no-profile.zip", files)
    r = ig.import_instagram(con, zpath)
    assert r is not None
    assert r["direct"] == 2 and r["groups"] == 1 and r["mine"] == 2


def test_reimport_idempotent_multi_zip_missing_part_and_corrupt_atomicity(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sources, "_config", lambda: {})
    src_dir = tmp_path / "sources"
    monkeypatch.setattr(ig, "SOURCES", src_dir)
    db_path = tmp_path / "contacts.db"
    con = sqlite3.connect(db_path)
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    try:
        whole = write_zip(tmp_path / "whole.zip", layout_a_files())
        r1 = ig.import_instagram(con, whole)
        snap = _counts(con)
        assert all(snap)

        # 1. Re-importing does not duplicate anything
        r2 = ig.import_instagram(con, whole)
        assert _counts(con) == snap and r2["mine"] == r1["mine"]

        # 2. Multi-zip split download read as one; older download (>7 days) and duplicate copy ignored
        ig_dir = src_dir / "instagram"
        ig_dir.mkdir(parents=True)
        all_files = layout_a_files()
        part_msgs = {k: v for k, v in all_files.items() if "/messages/" in k}
        part_rest = {k: v for k, v in all_files.items() if k not in part_msgs}
        old_files = dict(all_files)
        old_files["your_instagram_activity/messages/inbox/antigo.amigo_999/message_1.json"] = json.dumps({
            "participants": [{"name": "antigo.amigo"}, {"name": OWNER_NAME}],
            "title": "antigo.amigo",
            "messages": [{"sender_name": "antigo.amigo", "timestamp_ms": 1_600_000_000_000, "content": "velho"}],
        })
        _age(write_zip(ig_dir / "instagram-2024.zip", old_files), 30)
        _age(write_zip(ig_dir / "instagram-2026-part1.zip", part_msgs), 0.01)
        write_zip(ig_dir / "instagram-2026-part2.zip", part_rest)
        write_zip(ig_dir / "instagram-2026-part2 (1).zip", part_rest)  # duplicate download of part 2

        capsys.readouterr()
        r_split = ig.import_instagram(con)
        assert r_split is not None and _counts(con) == snap
        assert con.execute("SELECT COUNT(*) FROM chat_threads WHERE ext_id LIKE '%antigo.amigo%'").fetchone()[0] == 0

        # 3. New archive with zero conversations refuses to wipe existing conversations
        for zf in ig_dir.glob("*.zip"):
            zf.unlink()
        db.set_meta(con, "imported_at:instagram", 1_000_000_000)
        con.commit()
        write_zip(ig_dir / "only-followers.zip", layout_a_files(include_chats=False))
        capsys.readouterr()
        assert ig.import_instagram(con) is None
        assert "mantendo o que já foi importado" in capsys.readouterr().out
        assert _counts(con) == snap
        assert db.get_meta(con, "imported_at:instagram") == "1000000000"

        # 4. Truncated zip and invalid JSON keep previous rows untouched
        for zf in ig_dir.glob("*.zip"):
            zf.unlink()
        (ig_dir / "truncated.zip").write_bytes(b"PK\x03\x04incomplete-download")
        assert ig.import_instagram(con) is None
        assert _counts(con) == snap

        (ig_dir / "truncated.zip").unlink()
        bad_json_files = layout_a_files()
        bad_json_files["connections/followers_and_following/followers_1.json"] = '[{"title": '
        write_zip(ig_dir / "bad-json.zip", bad_json_files)
        capsys.readouterr()
        assert ig.import_instagram(con) is None
        assert "JSON inválido" in capsys.readouterr().out
        assert _counts(con) == snap

        # 5. Mid-transaction failure rolls back cleanly so committed database keeps previous rows
        real_add_card = db.add_card
        calls = []

        def boom(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real_add_card(*args, **kwargs)

        monkeypatch.setattr(db, "add_card", boom)
        with pytest.raises(KeyboardInterrupt):
            ig.import_instagram(con, whole)
        con.rollback()
        monkeypatch.setattr(db, "add_card", real_add_card)

        other = sqlite3.connect(db_path)
        try:
            assert _counts(other) == snap
        finally:
            other.close()
    finally:
        con.close()


# --- channel integration: blocked_as_do_not_contact, Dossier, Messages, Rewind, Home ---


def test_blocked_setting_and_channel_visibility_across_dossier_messages_rewind_and_home(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    src_dir = tmp_path / "sources"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", src_dir)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", src_dir)
    monkeypatch.setattr(db, "DB", db_file)
    monkeypatch.setattr(ig, "SOURCES", src_dir)
    monkeypatch.setattr(sources, "SOURCES", src_dir)
    settings.reset_cache()
    db.invalidate_init_cache()

    (src_dir / "contacts").mkdir(parents=True)
    bg_vcards = "".join(
        f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Figurante{idx} Sobrenome{idx}\r\n"
        f"EMAIL:fig{idx}@fundo.example\r\nEND:VCARD\r\n"
        for idx in range(25)
    )
    (src_dir / "contacts" / "contacts.vcf").write_text(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana Exemplo\r\n"
        "EMAIL:ana@amigo.example\r\nTEL;TYPE=CELL:+55 11 90000-0101\r\nEND:VCARD\r\n"
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Carla Fictícia\r\n"
        "EMAIL:carla@ficticia.example\r\nEND:VCARD\r\n"
        + bg_vcards,
        encoding="utf-8",
    )
    write_zip(src_dir / "instagram" / "ig.zip", layout_a_files())

    con = db.connect()
    try:
        sources.import_agenda(con)
        ig.import_instagram(con)
    finally:
        con.close()

    with io.StringIO() as buf, pytest.MonkeyPatch.context() as mp:
        mp.setattr(sys, "stdout", buf)
        people.build_people()

    con = db.connect()
    try:
        interactions.build(con)
        closeness.build(con)

        # 1. Ana Exemplo (agenda + Instagram @ana.exemplo + synced_contacts) merged into one person
        ana_row = con.execute("SELECT id, uid FROM people WHERE name = 'Ana Exemplo'").fetchone()
        assert ana_row is not None
        ana_pid, ana_uid = ana_row

        # Carla Fictícia (agenda + Instagram group DM display-name card) also merged by rare full name
        carla_pids = con.execute("SELECT id FROM people WHERE name = 'Carla Fictícia'").fetchall()
        assert len(carla_pids) == 1

        # 2. Dossier (`dossier.by_uid` and `basic.build`) & preview (`context.preview`)
        dos = dossier.by_uid(con, ana_uid)
        assert any(i["kind"] == "instagram" and i["value"] == "ana.exemplo" for i in dos["identities"])
        assert any(row.get("instagram", 0) > 0 for row in dos["timeline"])
        ig_reach = next((r for r in dos["reach"] if r["channel"] == "instagram"), None)
        assert ig_reach is not None
        assert ig_reach["value"] == "@ana.exemplo"
        assert ig_reach["link"] == "https://www.instagram.com/ana.exemplo/"
        assert {s["kind"] for s in dos["social"] if s["source"] == "instagram"} == {
            "follower", "follow", "close_friend", "like", "comment",
        }

        basic_dos = basic.build(con, ana_pid)
        assert any(row.get("instagram", 0) > 0 for row in basic_dos["timeline"])

        prev = web_context.preview(con, ana_pid)
        assert any(p["kind"] == "instagram" and p["url"] == "https://www.instagram.com/ana.exemplo/" for p in prev["profiles"])
        assert any(it["channel"] == "instagram" for it in prev["items"])

        # 3. `blocked_as_do_not_contact` obeyed automatically without new rules
        blk_pid, blk_uid = con.execute(
            "SELECT p.id, p.uid FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id WHERE i.kind = 'instagram' AND i.value = 'conta.bloqueada'"
        ).fetchone()
        assert settings.get("blocked_as_do_not_contact") is True
        assert blk_pid in web_data.kept_out(con, [blk_pid])
        assert "Instagram" in web_data.shut_reasons(con, [blk_pid])[blk_pid]
        assert dossier.by_uid(con, blk_uid)["reach"] == []

        settings.save({"blocked_as_do_not_contact": False})
        assert blk_pid not in web_data.kept_out(con, [blk_pid])
        settings.save({"blocked_as_do_not_contact": True})

        # 4. Messages API (`fonte="instagram"`, default excludes groups unless `grupos="incluir"`)
        thr_resp = messages_api.list_threads(con, fonte="instagram", grupos="incluir")
        assert thr_resp["total"] == 3  # Ana, conta.bloqueada, and group "Turma do Pandeiro"
        assert thr_resp["facets"]["instagram"] == 6
        ana_thr = next(t for t in thr_resp["threads"] if not t["is_group"] and "Ana Exemplo" in (t["title"] or (t["person"] or {}).get("name", "")))
        detail = messages_api.get_thread(con, ana_thr["id"])
        assert detail["source"] == "instagram"
        assert [m["kind"] for m in detail["messages"]] == ["text", "text", "call"]

        # 5. Rewind (`year` channels + `today` on 14 Nov, date of 1_700_000_200 -> 2023-11-14 UTC)
        msg_dt = datetime.fromtimestamp(1_700_000_200, timezone.utc)
        now_2026 = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
        yr = rewind.year(con, msg_dt.year, now=now_2026)
        assert any(c["channel"] == "instagram" and c["n"] >= 2 for c in yr["channels"])
        td = rewind.today(con, day=msg_dt.replace(year=2026).date(), tz=0, now=now_2026)
        yr_entry = next((e for e in td["years"] if e["year"] == msg_dt.year), None)
        assert yr_entry is not None
        assert any(p["channel"] == "instagram" and p["pid"] == ana_pid for p in yr_entry["people"])

        # 6. Home & Sources (`web_data.home` and `web_data.sources`)
        home_sources = {s["key"]: s for s in web_data.home(con)["sources"]}
        assert "instagram" in home_sources
        ig_src = home_sources["instagram"]
        assert ig_src["messages"] == 6 and ig_src["threads"] == 2 and ig_src["groups"] == 1
        assert ig_src["social_events"] >= 8
    finally:
        con.close()
        settings.reset_cache()
        db.invalidate_init_cache()


# --- measurement script (`tools/measure_instagram.py`) ---------------------------------


def test_measure_script_prints_only_counts_and_meta_keys_never_personal_values(tmp_path):
    files = layout_a_files()
    # Add an unknown Meta schema key in followers wrapper to verify it is reported by key name only
    files["connections/followers_and_following/close_friends.json"] = json.dumps({
        "relationships_brand_new_meta_key": [{
            "title": "segredo.pessoal.unico",
            "string_list_data": [{"timestamp": 1_650_000_000}],
        }],
    })
    # A label in a language the reader does not know comes back in every contact: that is how a
    # key name is told from a value, so the archive has a second contact written the same way.
    contacts = json.loads(files["connections/contacts/synced_contacts.json"])
    contacts["contacts_contact_info"].append({"string_map_data": {
        "Etunimi": {"value": "Ilo"}, "Sukunimi": {"value": "Imaginada"}, "Yhteystieto": {"value": "ilo@imaginada.example"},
    }})
    files["connections/contacts/synced_contacts.json"] = json.dumps(contacts)
    zpath = write_zip(tmp_path / "measure-me.zip", files)

    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "measure_instagram.py"), str(zpath)],
        capture_output=True,
        text=True,
        check=True,
    )
    out = proc.stdout
    assert "json_folders" in out
    assert "synced_contacts.Etunimi" in out
    assert "connections.relationships_brand_new_meta_key" in out

    # Strict privacy check: zero personal names, handles, emails, phones, or message words in output
    forbidden = (
        OWNER_USER, OWNER_NAME, OWNER_EMAIL,
        "ana.exemplo", "Ana Exemplo", "joao_modelo", "João", "Carla Fictícia",
        "beto.ficticio", "conta.bloqueada", "Eva Inventada", "eva@inventada.example",
        "90000", "Turma do Pandeiro", "pandeiro novo", "segredo.pessoal.unico",
    )
    for secret in forbidden:
        assert secret.lower() not in out.lower(), f"leaked {secret!r} in measurement output"


# --- a download with media only (conversations and lists came in another part, or not at all) ---

MEDIA_ONLY = {
    "media/posts/202301/foto_1.jpg": b"x",
    "media/posts/202301/foto_2.jpg": b"x",
    "media/reels/202302/video_1.mp4": b"x",
    "media/reels/202302/video_1.srt": "1",
    "media/stories/202303/story_1.jpg": b"x",
    "your_instagram_activity/messages/inbox/anaexemplo_111/photos/1.jpg": b"x",
    "your_instagram_activity/messages/inbox/anaexemplo_111/audio/audioclip-1.mp4": b"x",
    "your_instagram_activity/messages/inbox/turmadopandeiro_222/audio/audioclip-2.mp4": b"x",
    "your_instagram_activity/messages/inbox/turmadopandeiro_222/videos/1.mp4": b"x",
    "your_instagram_activity/events/no-data.txt": "No data",
    "connections/contacts/no-data.txt": "No data",
}
MEDIA_ONLY_COUNTS = {"media_files": 8, "conversation_folders": 2, "voice_files": 2}


def test_a_download_with_media_only_is_told_apart_and_counted():
    assert ig.media_only_summary(MEDIA_ONLY) == MEDIA_ONLY_COUNTS
    # The same files under one outer folder, as some downloads come.
    assert ig.media_only_summary([f"instagram-export/{name}" for name in MEDIA_ONLY]) == MEDIA_ONLY_COUNTS
    # Reels and stories alone are enough to know whose download it is.
    assert ig.media_only_summary(["media/reels/a.mp4", "media/stories/b.jpg"]) == {
        "media_files": 2, "conversation_folders": 0, "voice_files": 0}

    # One data file and it is an ordinary download, read by the importer.
    with_data = [*MEDIA_ONLY, "connections/followers_and_following/followers_1.json"]
    assert ig.media_only_summary(with_data) is None
    # Not Instagram's: a folder of photos, and Facebook's own media.
    assert ig.media_only_summary(["media/posts/a.jpg", "media/b.jpg", "fotos/c.jpg"]) is None
    assert ig.media_only_summary(["your_facebook_activity/messages/inbox/alguem_1/photos/1.jpg",
                                  "media/reels/a.mp4", "media/stories/b.jpg"]) is None
    assert ig.media_only_summary([]) is None


def test_a_media_only_part_changes_nothing_alone_and_adds_nothing_beside_the_data_part(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sources, "_config", lambda: {})
    src_dir = tmp_path / "sources"
    monkeypatch.setattr(ig, "SOURCES", src_dir)
    con = sqlite3.connect(tmp_path / "contacts.db")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA)
    try:
        ig.import_instagram(con, write_zip(tmp_path / "whole.zip", layout_a_files()))
        snap = _counts(con)
        assert all(snap)

        # Alone: nothing is erased, nothing is added, and the reason is said with the count.
        capsys.readouterr()
        media = write_zip(tmp_path / "media.zip", MEDIA_ONLY)
        assert ig.import_instagram(con, media) is None
        out = capsys.readouterr().out
        assert "só traz mídia (8 fotos, vídeos e áudios)" in out
        assert "anaexemplo" not in out and "turmadopandeiro" not in out
        assert _counts(con) == snap

        # Beside the data part of the same download: read together, same result as the data alone.
        ig_dir = src_dir / "instagram"
        ig_dir.mkdir(parents=True)
        write_zip(ig_dir / "download-part1.zip", layout_a_files())
        write_zip(ig_dir / "download-part2.zip", MEDIA_ONLY)
        assert ig.import_instagram(con) is not None
        assert _counts(con) == snap
        with ig.Export(ig.find_export(ig_dir)) as both:
            assert both.layouts == ["json_folders"] and both.media_only is None
    finally:
        con.close()


def test_measuring_a_media_only_download_says_so_with_counts_and_no_folder_names(tmp_path):
    zpath = write_zip(tmp_path / "so-midia.zip", MEDIA_ONLY)
    stats = ig.measure_archive(zpath)
    assert stats["layouts"] == [] and stats["media_only"] == MEDIA_ONLY_COUNTS
    assert stats["conversations"]["messages"] == 0

    out = subprocess.run([sys.executable, str(ROOT / "tools" / "measure_instagram.py"), str(zpath)],
                         capture_output=True, text=True, check=True).stdout
    assert "arquivo do Instagram só com mídia" in out and "nenhum reconhecido" not in out
    assert "8 arquivos de mídia" in out and "2 pastas de conversa com mídia" in out and "2 áudios de conversa" in out
    assert "anaexemplo" not in out and "turmadopandeiro" not in out and "audioclip" not in out


def test_unknown_key_names_that_look_like_values_are_counted_never_shown(tmp_path):
    files = layout_a_files()
    inbox = "your_instagram_activity/messages/inbox/"
    thread = next(name for name in files if name.startswith(inbox) and name.endswith("message_1.json"))
    chat = json.loads(files[thread])
    assert len(chat["messages"]) >= 2
    # A new field in two messages is a key name. A value used as a key shows up once, or has the
    # shape of an address or a number.
    chat["messages"][0]["campo_novo_da_meta"] = 1
    chat["messages"][1]["campo_novo_da_meta"] = 2
    chat["messages"][0]["nina.inventada"] = 1
    chat["messages"][0]["@otto.inventado"] = 1
    chat["messages"][1]["@otto.inventado"] = 2
    chat["messages"][0]["+55 11 90000-0199"] = 1
    chat["messages"][1]["+55 11 90000-0199"] = 2
    files[thread] = json.dumps(chat)
    # A list file whose shape changed into a map keyed by accounts: many names in one place.
    files["connections/followers_and_following/close_friends.json"] = json.dumps(
        {f"conta_inventada_{chr(97 + i)}": [] for i in range(15)})
    zpath = write_zip(tmp_path / "chaves.zip", files)

    stats = ig.measure_archive(zpath)
    assert "messages.campo_novo_da_meta" in stats["unknown_keys"]
    shown = " ".join(stats["unknown_keys"])
    for value in ("nina.inventada", "otto.inventado", "90000", "conta_inventada"):
        assert value not in shown
    assert stats["unknown_keys_hidden"] >= 3 + 15

    out = subprocess.run([sys.executable, str(ROOT / "tools" / "measure_instagram.py"), str(zpath)],
                         capture_output=True, text=True, check=True).stdout
    assert "messages.campo_novo_da_meta" in out and "escondidas" in out
    for value in ("nina.inventada", "otto.inventado", "90000-0199", "conta_inventada"):
        assert value not in out
