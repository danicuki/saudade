"""Unit tests for `contacts.whatsapp_export`: iOS and Android line formats, day/month
disambiguation, multiline messages, system notices, media/sticker/deleted markers,
`~ Nickname`, phone-as-name, and owner resolution. All names and numbers are invented."""

from __future__ import annotations

import zipfile
from datetime import datetime

import pytest

from contacts import settings, whatsapp_export as wa


def _utc(y: int, mo: int, d: int, h: int, mi: int, s: int = 0) -> int:
    return int(datetime(y, mo, d, h, mi, s).timestamp())


def test_ios_line_formats_bom_and_bidi_marks():
    # Standard iOS with comma, without comma, 12-hour with U+202F and U+00A0, dots, BOM, U+200E/U+200F
    text = (
        "\ufeff\u200e[31/12/2023, 23:59:59] Ana Exemplo: Feliz ano novo!\n"
        "[01/01/2024 00:01:05] Beto Modelo: Igualmente!\n"
        "\u200f[01/01/24, 12:05:30\u202fAM] Ana Exemplo: Com espaço estreito\n"
        "[01/01/24, 11:59:59\u00a0PM] Beto Modelo: Quase meia-noite\n"
        "[02.01.24, 08:15:00] Ana Exemplo: Com pontos na data\n"
    )
    chat = wa.parse(text, name="WhatsApp Chat - Ana Exemplo.zip")
    assert chat["format"] == "ios"
    assert chat["title"] == "Ana Exemplo"
    assert chat["day_first"] is True
    assert chat["senders"] == ["Ana Exemplo", "Beto Modelo"]
    assert chat["messages"] == [
        (_utc(2023, 12, 31, 23, 59, 59), "Ana Exemplo", "text", "Feliz ano novo!"),
        (_utc(2024, 1, 1, 0, 1, 5), "Beto Modelo", "text", "Igualmente!"),
        (_utc(2024, 1, 1, 0, 5, 30), "Ana Exemplo", "text", "Com espaço estreito"),
        (_utc(2024, 1, 1, 23, 59, 59), "Beto Modelo", "text", "Quase meia-noite"),
        (_utc(2024, 1, 2, 8, 15, 0), "Ana Exemplo", "text", "Com pontos na data"),
    ]


def test_android_line_formats_including_spanish_ampm():
    text = (
        "31/12/2023 23:59 - Ana Exemplo: Sem vírgula\n"
        "31/12/2023, 23:59 - Beto Modelo: Com vírgula\n"
        "01.01.24, 09:05 - Ana Exemplo: Com pontos\n"
        "01/01/24, 12:30 p. m. - Beto Modelo: Tarde en español\n"
        "02/01/24, 12:15\u202fa.\u00a0m. - Ana Exemplo: Madrugada en español\n"
    )
    chat = wa.parse(text, name="Conversa do WhatsApp com Ana Exemplo.txt")
    assert chat["format"] == "android"
    assert chat["title"] == "Ana Exemplo"
    assert chat["day_first"] is True
    assert chat["messages"] == [
        (_utc(2023, 12, 31, 23, 59), "Ana Exemplo", "text", "Sem vírgula"),
        (_utc(2023, 12, 31, 23, 59), "Beto Modelo", "text", "Com vírgula"),
        (_utc(2024, 1, 1, 9, 5), "Ana Exemplo", "text", "Com pontos"),
        (_utc(2024, 1, 1, 12, 30), "Beto Modelo", "text", "Tarde en español"),
        (_utc(2024, 1, 2, 0, 15), "Ana Exemplo", "text", "Madrugada en español"),
    ]


def test_us_12_hour_month_first_format():
    text = (
        "[12/31/23, 11:59:59 PM] Ana Exemplo: Happy new year\n"
        "01/15/24, 8:05 AM - Beto Modelo: Morning!\n"
    )
    chat = wa.parse(text, name="WhatsApp Chat with Ana Exemplo.txt")
    assert chat["day_first"] is False
    assert chat["title"] == "Ana Exemplo"
    assert chat["messages"] == [
        (_utc(2023, 12, 31, 23, 59, 59), "Ana Exemplo", "text", "Happy new year"),
        (_utc(2024, 1, 15, 8, 5, 0), "Beto Modelo", "text", "Morning!"),
    ]


def test_day_vs_month_first_disambiguation_order_and_region_tiebreak(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTACTS_CONFIG", str(tmp_path / "cfg.json"))
    settings.reset_cache()

    # 1. Ambiguous numbers <= 12 resolved by chronological order:
    # 02/01/2024 -> 01/02/2024 is decreasing in DD/MM (Jan 2 -> Feb 1? No: Jan 2 < Feb 1 -> increasing in DD/MM,
    # whereas in MM/DD it would be Feb 1 -> Jan 2, decreasing!)
    dmy_increasing = (
        "02/01/2024, 10:00 - Ana Exemplo: Dois de janeiro\n"
        "01/02/2024, 10:00 - Beto Modelo: Primeiro de fevereiro\n"
    )
    c1 = wa.parse(dmy_increasing, default_region="US")  # chronological order beats region default
    assert c1["day_first"] is True
    assert c1["messages"][0][0] == _utc(2024, 1, 2, 10, 0)
    assert c1["messages"][1][0] == _utc(2024, 2, 1, 10, 0)

    # Opposite: 01/05/2024 -> 01/12/2024 -> 02/01/2024 is increasing ONLY in MM/DD (Jan 5 -> Jan 12 -> Feb 1;
    # in DD/MM it would be May 1 -> Dec 1 -> Jan 2, which drops!)
    mdy_increasing = (
        "01/05/2024, 10:00 - Ana Exemplo: Jan 5\n"
        "01/12/2024, 10:00 - Beto Modelo: Jan 12\n"
        "02/01/2024, 10:00 - Ana Exemplo: Feb 1\n"
    )
    c2 = wa.parse(mdy_increasing, default_region="BR")
    assert c2["day_first"] is False
    assert [m[0] for m in c2["messages"]] == [
        _utc(2024, 1, 5, 10, 0),
        _utc(2024, 1, 12, 10, 0),
        _utc(2024, 2, 1, 10, 0),
    ]

    # 2. Complete tie (single date 03/04/2024): falls back to settings.get("default_region")
    tied = "03/04/2024, 09:00 - Ana Exemplo: Bom dia\n"
    settings.save({"default_region": "BR"})
    assert wa.parse(tied)["messages"][0][0] == _utc(2024, 4, 3, 9, 0)
    settings.save({"default_region": "US"})
    assert wa.parse(tied)["messages"][0][0] == _utc(2024, 3, 4, 9, 0)
    settings.reset_cache()


def test_multiline_messages_and_system_notices_dropped():
    text = (
        "\u200e[10/03/2024, 09:00:00] \u200eAs mensagens e as ligações são protegidas com a criptografia de ponta a ponta.\n"
        "Linha extra do aviso do sistema que não pode grudar em nada.\n"
        "[10/03/2024, 09:01:00] Ana Exemplo: Primeira linha\n"
        "Segunda linha da mesma mensagem\n"
        "Terceira linha com 10:30 no meio\n"
        '[10/03/2024, 09:02:00] Beto Modelo criou o grupo "Projeto: Fase 2"\n'
        "Outra linha de aviso de grupo\n"
        "[10/03/2024, 09:03:00] Beto Modelo adicionou Clara Inventada\n"
        "[10/03/2024, 09:04:00] Saiba mais em https://whatsapp.example/ajuda\n"
        "[10/03/2024, 09:05:00] Beto Modelo: Resposta normal\n"
    )
    chat = wa.parse(text)
    assert len(chat["messages"]) == 2
    assert chat["messages"][0][1:] == (
        "Ana Exemplo",
        "text",
        "Primeira linha\nSegunda linha da mesma mensagem\nTerceira linha com 10:30 no meio",
    )
    assert chat["messages"][1][1:] == ("Beto Modelo", "text", "Resposta normal")
    assert chat["senders"] == ["Ana Exemplo", "Beto Modelo"]


def test_media_sticker_deleted_and_unknown_markers():
    lines = [
        "[15/03/2024, 10:00:00] Ana Exemplo: <Mídia oculta>",
        "[15/03/2024, 10:01:00] Ana Exemplo: <Media omitted>",
        "[15/03/2024, 10:02:00] Ana Exemplo: <Multimedia omitido>",
        "[15/03/2024, 10:03:00] Ana Exemplo: \u200eimagem ocultada",
        "[15/03/2024, 10:04:00] Ana Exemplo: image omitted",
        "[15/03/2024, 10:05:00] Ana Exemplo: vídeo omitido",
        "[15/03/2024, 10:06:00] Ana Exemplo: áudio ocultado",
        "[15/03/2024, 10:07:00] Ana Exemplo: documento omitido",
        "[15/03/2024, 10:08:00] Ana Exemplo: GIF omitido",
        "[15/03/2024, 10:09:00] Ana Exemplo: \u200e<anexado: 00000001-PHOTO-2024-03-15-10-09-00.jpg>",
        "[15/03/2024, 10:10:00] Ana Exemplo: <attached: 00000002-AUDIO-2024-03-15-10-10-00.opus>",
        "[15/03/2024, 10:11:00] Ana Exemplo: IMG-20240315-WA0001.jpg (arquivo anexado)",
        "[15/03/2024, 10:12:00] Ana Exemplo: immagine omessa",
        "[15/03/2024, 10:13:00] Ana Exemplo: \u200efigurinha omitida",
        "[15/03/2024, 10:14:00] Ana Exemplo: sticker omitted",
        "[15/03/2024, 10:15:00] Ana Exemplo: Mensagem apagada",
        "[15/03/2024, 10:16:00] Ana Exemplo: This message was deleted",
        "[15/03/2024, 10:17:00] Beto Modelo: Você apagou esta mensagem",
        "[15/03/2024, 10:18:00] Beto Modelo: Este mensaje fue eliminado.",
        "[15/03/2024, 10:19:00] Beto Modelo: <marcador inventado desconhecido>",
    ]
    chat = wa.parse("\n".join(lines))
    kinds_texts = [(m[2], m[3]) for m in chat["messages"]]
    assert kinds_texts[:6] == [("media", None)] * 6
    assert kinds_texts[6] == ("voice", None)  # áudio ocultado
    assert kinds_texts[7:10] == [("media", None)] * 3
    assert kinds_texts[10] == ("voice", None)  # <attached: 00000002-AUDIO-...opus>
    assert chat["voice_attachments"] == {10: "00000002-AUDIO-2024-03-15-10-10-00.opus"}
    assert kinds_texts[11:13] == [("media", None)] * 2
    assert kinds_texts[13:15] == [("sticker", None)] * 2
    assert kinds_texts[15:19] == [("deleted", None)] * 4
    assert kinds_texts[19] == ("text", "<marcador inventado desconhecido>")


def test_tilde_nicknames_and_phone_as_sender_name():
    text = (
        "[20/04/2024, 14:00:00] ~\u202fApelido Grupo: Oi pessoal!\n"
        "[20/04/2024, 14:01:00] ~ Outro Membro: Tudo certo\n"
        "[20/04/2024, 14:02:00] +55 11 90000-0001: Sou um telefone\n"
        "[20/04/2024, 14:03:00] Ana Exemplo: Nome salvo na agenda\n"
    )
    chat = wa.parse(text, name="WhatsApp Chat - Turma Inventada.zip")
    assert chat["title"] == "Turma Inventada"
    assert chat["senders"] == [
        "~ Apelido Grupo",
        "~ Outro Membro",
        "+55 11 90000-0001",
        "Ana Exemplo",
    ]
    assert wa.split_tilde("~\u202fApelido Grupo") == ("Apelido Grupo", True)
    assert wa.split_tilde("~ Apelido Grupo") == ("Apelido Grupo", True)
    assert wa.split_tilde("Ana Exemplo") == ("Ana Exemplo", False)
    assert wa.is_phone_sender("+55 11 90000-0001", "BR") == "+5511900000001"
    assert wa.is_phone_sender("Ana Exemplo", "BR") is None
    assert wa.is_phone_sender("Apartamento 12345678", "BR") is None
    assert wa.is_phone_sender("~ +55 11 90000-0001", "BR") is None


def test_zip_parsing_and_owner_resolution(tmp_path):
    z1 = tmp_path / "WhatsApp Chat - Ana Exemplo.zip"
    with zipfile.ZipFile(z1, "w") as z:
        z.writestr("__MACOSX/._chat.txt", b"junk")
        z.writestr("_chat.txt", "[20/04/2024, 10:00:00] Dono Exemplo: Oi Ana\n[20/04/2024, 10:01:00] Ana Exemplo: Oi!\n")
        z.writestr("00000001-PHOTO-2024-04-20-10-01-00.jpg", b"\xff\xd8\xff")

    c1 = wa.parse(z1)
    assert c1["title"] == "Ana Exemplo"
    assert len(c1["messages"]) == 2

    # Two-person chat whose title matches one of the two -> the other is the owner
    owner, cands = wa.resolve_owner([c1], configured_names=[])
    assert owner == {"dono exemplo"} and cands == []

    # Single untitled chat -> ambiguous, asks user without guessing
    c_untitled = wa.parse("[20/04/2024, 10:00:00] Dono Exemplo: Oi\n[20/04/2024, 10:01:00] Ana Exemplo: Oi\n")
    owner_u, cands_u = wa.resolve_owner([c_untitled], configured_names=[])
    assert owner_u is None and cands_u == ["Dono Exemplo", "Ana Exemplo"]

    # Two untitled chats sharing one common sender -> common sender is the owner
    c_untitled2 = wa.parse("[21/04/2024, 10:00:00] Beto Modelo: Olá\n[21/04/2024, 10:01:00] Dono Exemplo: Fala!\n")
    owner_two, _ = wa.resolve_owner([c_untitled, c_untitled2], configured_names=[])
    assert owner_two == {"dono exemplo"}

    # Configured whatsapp_my_names always takes precedence
    owner_cfg, _ = wa.resolve_owner([c_untitled], configured_names=["Ana Exemplo"])
    assert owner_cfg == {"ana exemplo"}
