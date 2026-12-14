"""shared_readme.py — texto LEIA-ME do pacote compartilhado (v0.7.13, sem bump).

O pacote é montado ANTES de o compartilhamento no Drive existir, mas o
destinatário precisa do LINK REAL do pacote.zip (para colar em "Receber
compartilhamento"). Por isso o LEIA-ME é (re)gerado depois que `drive_share`
devolve os links, e o zip é refeito — assim o link está dentro do próprio
pacote e, no modo por e-mail, pode ser enviado no corpo da mensagem.

Funções puras (sem disco), testáveis.
"""

from __future__ import annotations


def build_shared_readme(
    slug: str,
    created: str,
    note: str = "",
    conversation: bool = False,
    n_outputs: int = 0,
    n_memories: int = 0,
    zip_url: str = "",
    folder_url: str = "",
) -> str:
    """Texto do LEIA-ME com o link real do pacote (nunca um marcador)."""
    lines = [
        "PACOTE COMPARTILHADO DO UFVAI",
        "=" * 31,
        "",
        f"Slug: {slug}",
        f"Criado em: {created}",
        f"Itens: conversa={'sim' if conversation else 'não'}, "
        f"outputs={n_outputs}, memórias={n_memories}",
        "",
    ]
    if str(note or "").strip():
        lines += ["Recado do remetente:", str(note).strip(), ""]
    lines += ["Como receber em outro UFVAI", "-" * 28, "",]
    if zip_url:
        lines += [
            "1. Abra o UFVAI e escolha \"Receber compartilhamento\".",
            f"2. Cole o link do arquivo pacote.zip: {zip_url}",
            "   (ou suba o próprio pacote.zip).",
        ]
    else:
        lines += [
            "1. Abra o UFVAI e escolha \"Receber compartilhamento\".",
            "2. Cole o link do arquivo pacote.zip (ou suba o próprio pacote.zip).",
            "   O link foi enviado pelo remetente na mensagem de compartilhamento.",
        ]
    lines += [
        "3. O UFVAI valida o manifesto e importa em backups/recebidos/<slug>/ e em",
        "   Minha memória > inbox > recebido-<slug>/.",
        "",
    ]
    if folder_url:
        lines += [f"Pasta do pacote no Drive: {folder_url}", ""]
    lines += [
        "O manifesto.json traz o sha256 de cada arquivo: o conteúdo é verificado",
        "na importação e nada existente é sobrescrito.",
        "",
    ]
    return "\n".join(lines)


__all__ = ["build_shared_readme"]
