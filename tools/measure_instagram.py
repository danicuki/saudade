"""Read-only measurement of an Instagram export (.zip or folder of .zip files).

    uv run --no-sync python tools/measure_instagram.py [PATH ...] [--json]

Reads the export in memory without touching `data/` or any SQLite database and prints
aggregate counts only: detected archive layout(s), conversations, groups, messages
(sent, received, calls, media, deleted), people by signal type, ignored entries by
reason, and unknown Meta schema key names encountered (never personal names, usernames,
addresses, phone numbers, or message text). A key name is printed only when it looks like
a label and not like a value; the others are counted.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from contacts import sources_instagram as ig  # noqa: E402


def _collect_targets(raw_paths: list[Path]) -> list[Path]:
    if not raw_paths:
        return ig.find_export()
    out: list[Path] = []
    for p in raw_paths:
        if p.is_dir():
            found = ig.find_export(p)
            out.extend(found if found else sorted(p.glob("*.zip")))
        else:
            out.append(p)
    return out


def _print_human(stats: dict) -> None:
    if not stats.get("found"):
        print("Nenhum arquivo .zip encontrado.")
        return

    only_media = stats.get("media_only")
    layouts = ", ".join(stats["layouts"]) or ("arquivo do Instagram só com mídia" if only_media else "nenhum reconhecido")
    print(f"Desenho(s) detectado(s): {layouts}")
    if only_media:
        print(
            f"Só mídia: {only_media['media_files']:,} arquivos de mídia,"
            f" {only_media['conversation_folders']:,} pastas de conversa com mídia,"
            f" {only_media['voice_files']:,} áudios de conversa; nenhuma conversa e nenhuma lista de seguidores."
        )
    print(f"Zips lidos: {stats['zips_read']} (ignorados por repetição: {stats['zips_skipped']})")
    owner_status = (
        "perfil do arquivo"
        if stats["owner_profile_found"]
        else ("deduzido das conversas" if stats["owner_inferred"] else "não identificado")
    )
    print(f"Dono identificado: {owner_status}")

    conv = stats["conversations"]
    print(
        f"\nConversas: {conv['direct']:,} individuais, {conv['groups']:,} grupos"
        f"\nMensagens: {conv['messages']:,} total ({conv['mine']:,} minhas, {conv['received']:,} recebidas,"
        f" {conv['calls']:,} ligações, {conv['media']:,} mídia/figurinhas, {conv['deleted']:,} apagadas)"
    )

    pbs = stats["people_by_signal"]
    print(
        f"\nPessoas com ficha: {stats['people_total']:,}"
        f" ({stats['people_with_username']:,} com @usuário, {stats['people_name_only']:,} só por nome)"
    )
    for k, v in pbs.items():
        print(f"  {k:<24} {v:>8,}")

    print("\nSinais sociais graváveis (tipo/direção):")
    if stats["social_events"]:
        for k, v in stats["social_events"].items():
            print(f"  {k:<24} {v:>8,}")
    else:
        print("  (nenhum)")

    print("\nLinhas/itens ignorados por motivo:")
    nonzero_ign = {k: v for k, v in stats["ignored"].items() if v}
    if nonzero_ign:
        for k, v in sorted(nonzero_ign.items()):
            print(f"  {k:<34} {v:>8,}")
    else:
        print("  (nenhum)")

    print("\nChaves desconhecidas do esquema da Meta:")
    if stats["unknown_keys"]:
        for key_name in stats["unknown_keys"]:
            print(f"  {key_name}")
    else:
        print("  (nenhuma)")
    if stats.get("unknown_keys_hidden"):
        print(f"  ({stats['unknown_keys_hidden']:,} fora do padrão de um rótulo, escondidas)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mede um arquivo exportado do Instagram (só contagens e nomes de chaves da Meta)."
    )
    parser.add_argument("paths", nargs="*", type=Path, help="arquivo(s) .zip ou pasta (padrão: sources/instagram/)")
    parser.add_argument("--region", default="BR", help="país padrão para telefones sem DDI (padrão: BR)")
    parser.add_argument("--json", action="store_true", help="imprime o resumo em JSON")
    args = parser.parse_args(argv)

    targets = _collect_targets(args.paths)
    try:
        stats = ig.measure_archive(targets, region=args.region) if targets else {"found": False, "zips_read": 0}
    except (zipfile.BadZipFile, OSError, ValueError, UnicodeDecodeError) as exc:
        err = {"found": False, "error": type(exc).__name__}
        if args.json:
            print(json.dumps(err, ensure_ascii=False, indent=2))
        else:
            print(f"Erro ao ler arquivo(s): {type(exc).__name__}")
        return 1

    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    else:
        _print_human(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
