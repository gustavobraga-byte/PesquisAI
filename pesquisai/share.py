"""share.py — compartilhamento via Google Drive e recebimento (v0.7.13, sem bump).

Pedido do autor (13/12/2026): "Criar a opção de compartilhar a conversa e
compartilhar (via compartilhamento do google drive) os outputs, e também
memórias selecionadas. crie um mecanismo para outro usuário receber." No
checkpoint: "perguntar ao usuário e dar duas opções: selecionar o email para
compartilhar ou explicar que o link se tornará público e qualquer pessoa com
o link".

Envio:
1. monta um pacote em ``backups/compartilhamentos/<slug>/`` (pedido do autor,
   14/12) com ``manifest.json``,
   ``conversa/conversa.md``, ``outputs/…``, ``memoria/…``, ``LEIA-ME.txt`` e
   ``pacote.zip``;
2. aplica a permissão no Drive (``anyone`` com o link, ou ``user`` por e-mail)
   e devolve os links.

Recebimento:
1. o outro usuário cola o link do ``pacote.zip`` (ou sobe o arquivo);
2. o pacote é baixado, validado contra o manifesto (caminhos, tamanhos,
   sha256) e importado em ``backups/recebidos/<slug>/`` e em
   ``vault/inbox/recebido-<slug>/`` — nunca sobrescreve nada existente.

Segurança: só entram caminhos sob ``outputs-*`` e ``vault/`` (com exclusões);
arquivos de chave nunca são lidos; o conteúdo é varrido por padrões de
segredo; há limites de tamanho e de quantidade. A API do Drive usa a
credencial ambiente do ambiente (Colab); sem ela, o pacote é montado
localmente e o compartilhamento precisa ser feito à mão.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

FORMAT = "ufvai-share/1"
# 14/12 (sem bump): pacotes enviados e recebidos ficam dentro de `backups/`
# (pedido do autor) — nada solto na raiz do PesquisAI. O caminho ANTIGO
# (`compartilhamentos/` na raiz) continua legível em api_list/api_revoke.
BACKUPS_DIRNAME = "backups"
SHARES_DIRNAME = "compartilhamentos"
RECEIVED_DIRNAME = "recebidos"
LEGACY_SHARES_DIRNAME = "compartilhamentos"

MAX_FILE_BYTES = 50 * 1024 * 1024          # 50 MB por arquivo
MAX_TOTAL_BYTES = 300 * 1024 * 1024        # 300 MB descompactados
MAX_ZIP_BYTES = 200 * 1024 * 1024          # 200 MB para download/importação
MAX_FILES = 500
MAX_LIST = 500
SCAN_BYTES = 5 * 1024 * 1024               # varredura de segredo por arquivo

EXCLUDED_VAULT_DIRS = frozenset({
    ".obsidian", ".backups", ".trash", "embeddings_cache", "skills",
})
EXCLUDED_OUTPUT_DIRS = frozenset({
    ".git", "__pycache__", ".ipynb_checkpoints", "node_modules",
})

SECRET_PATTERNS: tuple[tuple[re.Pattern[bytes], str], ...] = (
    (re.compile(rb"AIza[0-9A-Za-z_\-]{35}"), "chave de API do Google"),
    (re.compile(rb"sk-[A-Za-z0-9_\-]{20,}"), "chave de API (sk-)"),
    (re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"), "token do GitHub"),
    (re.compile(rb"xox[baprs]-[A-Za-z0-9\-]{10,}"), "token do Slack"),
    (re.compile(rb"AKIA[0-9A-Z]{16}"), "chave de acesso da AWS"),
    (
        re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
        "chave privada",
    ),
)
KEYLIKE_NAMES = frozenset({
    "keys_store.json", "keys_encryption_key.bin", ".gemini_key", "id_rsa",
    "id_ed25519", "credentials.json", "token.json", ".env",
})
KEYLIKE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ShareError(ValueError):
    """Erro de validação/negócio (mensagem em pt-BR, vira HTTP 400)."""


# ── caminhos ────────────────────────────────────────────────────────────────

def root_dir() -> str:
    drive = "/content/drive/My Drive/PesquisAI"
    return drive if os.path.isdir(drive) else os.path.join(
        os.path.expanduser("~"), "PesquisAI"
    )


def _rel(path: str, base: str | None = None) -> str:
    return os.path.relpath(path, base or root_dir()).replace(os.sep, "/")


def _safe_join(base: str, rel: str) -> str:
    """Junta ``rel`` a ``base`` recusando absoluto, ``..`` e links simbólicos."""
    text = str(rel or "").replace("\\", "/").strip()
    if not text or text.startswith("/"):
        raise ShareError("Caminho vazio ou absoluto não é permitido.")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ShareError(f"Caminho inválido: {rel!r}.")
    full = os.path.normpath(os.path.join(base, *parts))
    if not (full == base or full.startswith(base + os.sep)):
        raise ShareError(f"Caminho fora da pasta permitida: {rel!r}.")
    if os.path.islink(full):
        raise ShareError("Atalhos (links simbólicos) não são compartilhados.")
    return full


def shares_dir() -> str:
    """Pasta dos pacotes enviados: ``backups/compartilhamentos``."""
    return os.path.join(root_dir(), BACKUPS_DIRNAME, SHARES_DIRNAME)


def received_dir() -> str:
    """Pasta dos pacotes recebidos: ``backups/recebidos``."""
    return os.path.join(root_dir(), BACKUPS_DIRNAME, RECEIVED_DIRNAME)


def _shares_base(rel: str) -> str:
    """Base (absoluta) de um caminho de pacote, novo ou legado."""
    return os.path.join(root_dir(), *rel.replace("\\", "/").split("/"))


def _check_output_rel(rel: str) -> str:
    first = str(rel or "").replace("\\", "/").split("/")[0]
    if not first.startswith("outputs-"):
        raise ShareError(
            f"Só é possível compartilhar arquivos de pastas outputs-* ({rel!r})."
        )
    return rel


def _check_memory_rel(rel: str) -> str:
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    if len(parts) < 2 or parts[0] != "vault":
        raise ShareError(f"Só é possível compartilhar notas da Minha memória ({rel!r}).")
    if parts[1] in EXCLUDED_VAULT_DIRS:
        raise ShareError(f"A pasta {parts[1]!r} da memória não é compartilhada.")
    return rel


def _is_keylike(name: str) -> bool:
    base = os.path.basename(name).lower()
    return base in KEYLIKE_NAMES or base.startswith(".env.") or base.endswith(KEYLIKE_SUFFIXES)


# ── utilidades de arquivo ───────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scan_secrets(path: str) -> str:
    """Rótulo do padrão de segredo encontrado (ou ``""``)."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(SCAN_BYTES)
    except OSError:
        return ""
    for pattern, label in SECRET_PATTERNS:
        if pattern.search(data):
            return label
    return ""


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _title_of(path: str, text: str = "") -> str:
    if text:
        for line in text.splitlines():
            if line.startswith("# "):
                return line[2:].strip()[:160]
        match = re.search(r'^title:\s*"?([^"\n]+)"?\s*$', text, re.M)
        if match:
            return match.group(1).strip()[:160]
    return os.path.splitext(os.path.basename(path))[0]


def _read_text(path: str, limit: int = 200_000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


# ── catálogo para a interface ───────────────────────────────────────────────

def list_outputs() -> list[dict[str, Any]]:
    """Arquivos e pastas de ``outputs-*`` (mais recentes primeiro)."""
    root = root_dir()
    rows: list[dict[str, Any]] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return rows
    for name in names:
        if not name.startswith("outputs-") or name.startswith("."):
            continue
        base = os.path.join(root, name)
        if os.path.islink(base) or not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [
                d for d in dirnames
                if d not in EXCLUDED_OUTPUT_DIRS and not d.startswith(".")
            ]
            for filename in sorted(filenames):
                if filename.startswith(".") or _is_keylike(filename):
                    continue
                full = os.path.join(dirpath, filename)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                try:
                    size = os.path.getsize(full)
                    mtime = os.path.getmtime(full)
                except OSError:
                    continue
                rows.append({
                    "path": _rel(full, root),
                    "name": filename,
                    "folder": name,
                    "size": size,
                    "kind": "file",
                    "mtime": int(mtime),
                })
                if len(rows) >= MAX_LIST:
                    break
            if len(rows) >= MAX_LIST:
                break
        if len(rows) >= MAX_LIST:
            break
    rows.sort(key=lambda row: (-row["mtime"], row["path"]))
    return rows


def list_memories() -> list[dict[str, Any]]:
    """Notas ``.md`` da Minha memória (mais recentes primeiro)."""
    root = root_dir()
    vault = os.path.join(root, "vault")
    rows: list[dict[str, Any]] = []
    if not os.path.isdir(vault):
        return rows
    for dirpath, dirnames, filenames in os.walk(vault):
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDED_VAULT_DIRS and not d.startswith(".")
        ]
        for filename in sorted(filenames):
            if not filename.lower().endswith(".md") or filename.startswith("."):
                continue
            full = os.path.join(dirpath, filename)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            text = _read_text(full, 40_000)
            meta_type = re.search(r"^type:\s*([^\n]+)$", text, re.M)
            updated = re.search(r"^updated:\s*([^\n]+)$", text, re.M)
            try:
                mtime = int(os.path.getmtime(full))
            except OSError:
                mtime = 0
            body = re.sub(r"^---.*?^---\s*", "", text, flags=re.S | re.M)
            preview = " ".join(body.split())[:200]
            rows.append({
                "path": _rel(full, root),
                "title": _title_of(full, text),
                "type": (meta_type.group(1).strip() if meta_type else
                         os.path.basename(os.path.dirname(full))),
                "updated": (updated.group(1).strip()[:10] if updated else
                            datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%d")),
                "preview": preview,
                "mtime": mtime,
            })
    rows.sort(key=lambda row: (-row["mtime"], row["path"]))
    return rows[:MAX_LIST]


# ── conversa ────────────────────────────────────────────────────────────────

def conversation_markdown(sid: str, title: str = "") -> tuple[str, int]:
    """Conversa da sessão em Markdown (texto, raciocínio e ferramentas)."""
    from . import webapi

    rows = webapi.messages(sid, limit=500)
    lines = [
        f"# {title or 'Conversa UFVAI'}",
        "",
        f"- Sessão: `{sid}`",
        f"- Exportada em: {_now()}",
        f"- Mensagens: {len(rows)}",
        "",
    ]
    for row in rows:
        who = "Usuário" if row.get("role") == "user" else (row.get("agent") or "UFVAI")
        created = int(row.get("created") or 0)
        if created > 10 ** 12:
            created //= 1000
        when = (
            datetime.fromtimestamp(created, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if created else ""
        )
        model = row.get("model") or {}
        head = f"## {who}" + (f" — {when}" if when else "")
        if row.get("role") == "assistant" and model.get("id"):
            head += f" · `{model.get('providerID')}/{model['id']}`"
        lines += [head, ""]
        if row.get("text"):
            lines += [str(row["text"]).strip(), ""]
        if row.get("reasoning"):
            lines += [
                "<details><summary>Raciocínio</summary>", "",
                str(row["reasoning"]).strip()[:20_000], "", "</details>", "",
            ]
        for tool in row.get("tools") or []:
            lines += [
                f"<details><summary>Ferramenta: {tool.get('name')} "
                f"({tool.get('status')})</summary>", "",
            ]
            if tool.get("input") is not None:
                lines += [
                    "```json",
                    json.dumps(tool["input"], ensure_ascii=False)[:8_000],
                    "```", "",
                ]
            if tool.get("output"):
                lines += ["```", str(tool["output"])[:8_000], "```", ""]
            lines += ["</details>", ""]
        if row.get("error"):
            lines += [f"> Erro registrado: {row['error']}", ""]
    return "\n".join(lines), len(rows)


# ── criação do pacote ───────────────────────────────────────────────────────

def _collect_outputs(rel: str) -> list[tuple[str, str]]:
    """``[(caminho absoluto, caminho relativo)]`` para um arquivo ou pasta."""
    root = root_dir()
    _check_output_rel(rel)
    full = _safe_join(root, rel)
    if not os.path.exists(full):
        raise ShareError(f"Arquivo ou pasta não encontrado: {rel}")
    if os.path.isfile(full):
        return [(full, _rel(full, root))]
    found: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(full):
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDED_OUTPUT_DIRS and not d.startswith(".")
        ]
        for filename in sorted(filenames):
            if filename.startswith(".") or _is_keylike(filename):
                continue
            path = os.path.join(dirpath, filename)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            found.append((path, _rel(path, root)))
    if not found:
        raise ShareError(f"A pasta {rel} não tem arquivos compartilháveis.")
    return found


def create_package(
    sid: str = "",
    conversation: bool = False,
    outputs: Iterable[str] | None = None,
    memories: Iterable[str] | None = None,
    note: str = "",
    allowed_outputs: Iterable[str] | None = None,
    allowed_memories: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Monta o pacote local e devolve o manifesto + caminhos.

    ``allowed_outputs``/``allowed_memories`` (14/12): quando informados, são a
    lista FECHADA do que esta conversa gerou — todo arquivo que entrar no
    pacote (inclusive os expandidos de uma pasta) precisa estar nela, senão o
    pacote é recusado. ``api_create`` passa sempre o escopo da sessão.
    """
    root = root_dir()
    out_list = [str(item).strip() for item in (outputs or []) if str(item).strip()]
    mem_list = [str(item).strip() for item in (memories or []) if str(item).strip()]
    if not conversation and not out_list and not mem_list:
        raise ShareError("Selecione ao menos um item: conversa, outputs ou memórias.")

    allow_out = None if allowed_outputs is None else {
        str(item).replace("\\", "/").strip().lstrip("./")
        for item in allowed_outputs if str(item).strip()
    }
    allow_mem = None if allowed_memories is None else {
        str(item).replace("\\", "/").strip().lstrip("./")
        for item in allowed_memories if str(item).strip()
    }

    def _refuse(what: str, offenders: list[str]) -> None:
        sample = ", ".join(offenders[:4])
        extra = f" e mais {len(offenders) - 4}" if len(offenders) > 4 else ""
        raise ShareError(
            f"{what} não foi gerado nesta conversa: {sample}{extra}. "
            "Só itens desta sessão podem ser compartilhados."
        )

    # 1) planeja e VALIDA tudo antes de criar qualquer pasta: um item fora do
    #    escopo não deixa pacote pela metade em backups/compartilhamentos.
    planned_outputs: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    refused: list[str] = []
    for rel in out_list:
        for src, src_rel in _collect_outputs(rel):
            if src_rel in seen_paths:
                continue
            if allow_out is not None and src_rel not in allow_out:
                refused.append(src_rel)
                continue
            seen_paths.add(src_rel)
            planned_outputs.append((src, src_rel))
    if refused:
        _refuse("Arquivo", sorted(refused))

    planned_memories: list[tuple[str, str]] = []
    refused_mem: list[str] = []
    for rel in mem_list:
        _check_memory_rel(rel)
        src = _safe_join(root, rel)
        if not os.path.isfile(src):
            raise ShareError(f"Nota da memória não encontrada: {rel}")
        if _is_keylike(src):
            raise ShareError(f"Arquivo de chave não é compartilhado: {rel}")
        src_rel = _rel(src, root)
        if src_rel in seen_paths:
            continue
        if allow_mem is not None and src_rel not in allow_mem:
            refused_mem.append(src_rel)
            continue
        seen_paths.add(src_rel)
        planned_memories.append((src, src_rel))
    if refused_mem:
        _refuse("Nota da memória", sorted(refused_mem))

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = f"compartilhado-{stamp}-{secrets.token_hex(2)}"
    base = os.path.join(shares_dir(), slug)
    os.makedirs(base, exist_ok=True)

    items: dict[str, Any] = {"conversation": None, "outputs": [], "memories": []}
    warnings: list[str] = []
    total = 0
    count = 0

    def _copy(src: str, rel_in_package: str) -> dict[str, Any]:
        nonlocal total, count
        if count >= MAX_FILES:
            raise ShareError(f"O pacote pode ter no máximo {MAX_FILES} arquivos.")
        size = os.path.getsize(src)
        if size > MAX_FILE_BYTES:
            raise ShareError(
                f"{_rel(src, root)} tem {_human(size)} e excede o limite de "
                f"{_human(MAX_FILE_BYTES)} por arquivo."
            )
        if total + size > MAX_TOTAL_BYTES:
            raise ShareError(
                f"O pacote excede o limite de {_human(MAX_TOTAL_BYTES)}."
            )
        label = _scan_secrets(src)
        if label:
            raise ShareError(
                f"{_rel(src, root)} parece conter {label} e não foi incluído."
            )
        dest = os.path.join(base, *rel_in_package.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
        total += size
        count += 1
        return {
            "path": rel_in_package,
            "sha256": _sha256(dest),
            "bytes": size,
        }

    if conversation:
        if not sid:
            raise ShareError("Não há sessão aberta para compartilhar a conversa.")
        from . import webapi

        row = webapi.session(sid) or {}
        title = str(row.get("title") or "Conversa UFVAI")
        text, n_msgs = conversation_markdown(sid, title)
        dest = os.path.join(base, "conversa", "conversa.md")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(text)
        size = os.path.getsize(dest)
        total += size
        count += 1
        items["conversation"] = {
            "path": "conversa/conversa.md",
            "title": title,
            "messages": n_msgs,
            "sha256": _sha256(dest),
            "bytes": size,
        }

    for src, src_rel in planned_outputs:
        entry = _copy(src, f"outputs/{src_rel}")
        entry["source"] = src_rel
        items["outputs"].append(entry)

    for src, src_rel in planned_memories:
        entry = _copy(src, f"memoria/{src_rel[len('vault/'):]}")
        entry["source"] = src_rel
        entry["title"] = _title_of(src, _read_text(src, 40_000))
        items["memories"].append(entry)

    manifest = {
        "format": FORMAT,
        "created": _now(),
        "slug": slug,
        "note": str(note or "")[:2000],
        "sender": {"label": "UFVAI"},
        "items": items,
    }
    manifest_path = os.path.join(base, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    from .shared_readme import build_shared_readme

    readme = build_shared_readme(
        slug, manifest["created"], note=note,
        conversation=bool(items["conversation"]),
        n_outputs=len(items["outputs"]), n_memories=len(items["memories"]),
    )
    with open(os.path.join(base, "LEIA-ME.txt"), "w", encoding="utf-8") as fh:
        fh.write(readme)

    zip_path = os.path.join(base, "pacote.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, _dirnames, filenames in os.walk(base):
            for filename in sorted(filenames):
                if filename == "pacote.zip":
                    continue
                full = os.path.join(dirpath, filename)
                zf.write(full, os.path.relpath(full, base).replace(os.sep, "/"))
    zip_size = os.path.getsize(zip_path)
    if zip_size > MAX_ZIP_BYTES:
        raise ShareError(
            f"O pacote compactado tem {_human(zip_size)} e excede o limite de "
            f"{_human(MAX_ZIP_BYTES)}."
        )
    manifest["zip"] = {
        "path": "pacote.zip",
        "sha256": _sha256(zip_path),
        "bytes": zip_size,
    }
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    return {
        "slug": slug,
        "path": _rel(base, root),
        "files": count,
        "bytes": total,
        "zip": _rel(zip_path, root),
        "manifest": manifest,
        "warnings": warnings,
    }


# ── Google Drive ────────────────────────────────────────────────────────────

def _drive_service() -> Any:
    """Serviço do Drive com a credencial ambiente (Colab). ``None`` se não houver."""
    try:
        import google.auth
        from googleapiclient.discovery import build

        creds, _ = google.auth.default()
        return build("drive", "v3", credentials=creds, cache_discovery=False)
    except Exception:  # noqa: BLE001 — sem Drive, o pacote continua local
        return None


def _q(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def _drive_child(service: Any, parent_id: str, name: str, folder: bool) -> str:
    mime = " and mimeType = 'application/vnd.google-apps.folder'" if folder else ""
    query = f"name = '{_q(name)}' and '{parent_id}' in parents and trashed = false{mime}"
    result = service.files().list(
        q=query, fields="files(id,name)", pageSize=10,
        supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute()
    files = result.get("files") or []
    return str(files[0]["id"]) if files else ""


def _wait_drive_id(rel: str, attempts: int = 8, delay: float = 4.0) -> str:
    """Localiza o caminho no Drive com novas tentativas.

    Arquivos recém-criados via FUSE levam alguns segundos para aparecer na
    API do Drive (sincronização) — sem espera, o compartilhamento logo após
    montar o pacote falhava com "pasta não encontrada".
    """
    found = ""
    for attempt in range(attempts):
        found = drive_id_for_path(rel)
        if found:
            return found
        if attempt + 1 < attempts:
            time.sleep(delay)
    return found


def _wait_child(service: Any, parent_id: str, name: str, folder: bool,
                attempts: int = 8, delay: float = 4.0) -> str:
    found = ""
    for attempt in range(attempts):
        found = _drive_child(service, parent_id, name, folder)
        if found:
            return found
        if attempt + 1 < attempts:
            time.sleep(delay)
    return found


def drive_id_for_path(rel: str) -> str:
    """Id no Drive de um caminho relativo à raiz PesquisAI (``""`` se não achar)."""
    service = _drive_service()
    if not service:
        return ""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return ""
    try:
        current = str(service.files().get(fileId="root", fields="id").execute()["id"])
        for index, name in enumerate([os.path.basename(root_dir())] + parts):
            nxt = _drive_child(service, current, name, index < len(parts))
            if not nxt:
                return ""
            current = nxt
    except Exception:  # noqa: BLE001
        return ""
    return current


def drive_share(rel: str, visibility: str, emails: Iterable[str] | None = None) -> dict[str, Any]:
    """Aplica a permissão no pacote e devolve os links."""
    service = _drive_service()
    if not service:
        return {
            "ok": False,
            "error": (
                "A API do Google Drive não está disponível neste ambiente. "
                "O pacote foi montado; compartilhe a pasta manualmente."
            ),
        }
    folder_id = _wait_drive_id(rel)
    if not folder_id:
        return {
            "ok": False,
            "error": "A pasta do pacote não foi encontrada no Drive (sincronização pendente?). Tente de novo em alguns segundos.",
        }
    applied: list[str] = []
    try:
        if visibility == "anyone":
            service.permissions().create(
                fileId=folder_id, body={"type": "anyone", "role": "reader"},
                fields="id", supportsAllDrives=True,
            ).execute()
            applied.append("anyone")
        else:
            # O link do zip precisa existir ANTES do convite para ir no corpo
            # da mensagem. Localiza o zip, monta a mensagem com o link real e
            # só então envia os convites.
            zip_id = _wait_child(service, folder_id, "pacote.zip", False)
            zip_url = ""
            if zip_id:
                _meta = service.files().get(
                    fileId=zip_id, fields="id,name,webViewLink", supportsAllDrives=True
                ).execute()
                zip_url = str(
                    _meta.get("webViewLink") or f"https://drive.google.com/file/d/{zip_id}/view"
                )
            zip_link = zip_url or (
                f"https://drive.google.com/file/d/{zip_id}/view" if zip_id else ""
            )
            from .shared_readme import build_shared_readme

            folder_link = f"https://drive.google.com/drive/folders/{folder_id}"
            email_message = build_shared_readme(
                os.path.basename(str(rel)), "",
                zip_url=zip_link, folder_url=folder_link,
            )
            for email in emails or []:
                service.permissions().create(
                    fileId=folder_id,
                    body={"type": "user", "role": "reader", "emailAddress": email},
                    sendNotificationEmail=True, emailMessage=email_message,
                    fields="id", supportsAllDrives=True,
                ).execute()
                applied.append(email)
        zip_id = _wait_child(service, folder_id, "pacote.zip", False)
        zip_url = ""
        if zip_id:
            meta = service.files().get(
                fileId=zip_id, fields="id,name,webViewLink", supportsAllDrives=True
            ).execute()
            zip_url = str(
                meta.get("webViewLink") or f"https://drive.google.com/file/d/{zip_id}/view"
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"Não foi possível compartilhar no Drive: {exc}"[:300]}
    return {
        "ok": True,
        "folderId": folder_id,
        "folderUrl": f"https://drive.google.com/drive/folders/{folder_id}",
        "zipId": zip_id,
        "zipUrl": zip_url,
        "applied": applied,
    }


def drive_revoke(rel: str) -> int:
    """Remove as permissões de leitura (link público e e-mails). Devolve o total."""
    service = _drive_service()
    folder_id = drive_id_for_path(rel) if service else ""
    if not folder_id:
        raise ShareError("Não foi possível localizar a pasta do pacote no Drive.")
    removed = 0
    perms = service.permissions().list(
        fileId=folder_id, fields="permissions(id,type,role,emailAddress)",
        supportsAllDrives=True,
    ).execute().get("permissions", [])
    for perm in perms:
        if perm.get("type") in ("anyone", "user") and perm.get("role") != "owner":
            service.permissions().delete(
                fileId=folder_id, permissionId=perm["id"], supportsAllDrives=True
            ).execute()
            removed += 1
    return removed


def drive_account() -> str:
    """E-mail da conta do Drive (para o manifesto/LEIA-ME)."""
    service = _drive_service()
    if not service:
        return ""
    try:
        about = service.about().get(fields="user(emailAddress)").execute()
        return str((about.get("user") or {}).get("emailAddress") or "")
    except Exception:  # noqa: BLE001
        return ""


# ── recebimento ─────────────────────────────────────────────────────────────

def parse_drive_id(link: str) -> str:
    """Extrai o id do arquivo de um link do Drive (ou aceita o id puro)."""
    text = str(link or "").strip()
    if not text:
        raise ShareError("Informe o link do pacote compartilhado.")
    for pattern in (
        r"/file/d/([A-Za-z0-9_\-]{10,})",
        r"/folders/([A-Za-z0-9_\-]{10,})",
        r"[?&]id=([A-Za-z0-9_\-]{10,})",
    ):
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_\-]{10,}", text):
        return text
    raise ShareError("Não foi possível identificar o arquivo no link informado.")


def download_public(file_id: str, dest: str) -> int:
    """Baixa um arquivo público do Drive (sem credencial)."""
    import urllib.error
    import urllib.request
    from urllib.parse import quote

    headers = {"User-Agent": "UFVAI/0.7.13"}

    def _open(url: str, timeout: int = 90):
        return urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=timeout
        )

    try:
        response = _open(f"https://drive.google.com/uc?export=download&id={quote(file_id)}")
        if "text/html" in str(response.headers.get("Content-Type", "")):
            html = response.read(200_000).decode("utf-8", "replace")
            response.close()
            if "accounts.google.com" in html or "ServiceLogin" in html:
                raise ShareError(
                    "Este link não está público. Peça ao remetente para compartilhar "
                    "com o seu e-mail ou para gerar o link público."
                )
            match = (
                re.search(r'name="confirm" value="([^"]+)"', html)
                or re.search(r"confirm=([0-9A-Za-z_\-]+)", html)
            )
            token = match.group(1) if match else "t"
            response = _open(
                "https://drive.usercontent.google.com/download"
                f"?id={quote(file_id)}&export=download&confirm={token}",
                timeout=180,
            )
        total = 0
        with open(dest, "wb") as fh:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ZIP_BYTES:
                    raise ShareError(
                        f"O pacote excede o limite de {_human(MAX_ZIP_BYTES)}."
                    )
                fh.write(chunk)
        return total
    except urllib.error.HTTPError as exc:
        raise ShareError(
            f"Não foi possível baixar o pacote (HTTP {exc.code}). "
            "Confirme que o link está acessível."
        ) from exc
    except urllib.error.URLError as exc:
        raise ShareError(f"Não foi possível baixar o pacote: {exc.reason}") from exc


def download_api(file_id: str, dest: str) -> int:
    """Baixa com a credencial ambiente (arquivo compartilhado com a conta)."""
    service = _drive_service()
    if not service:
        raise ShareError("A API do Google Drive não está disponível neste ambiente.")
    from googleapiclient.http import MediaIoBaseDownload

    request = service.files().get_media(fileId=file_id)
    total = 0
    with open(dest, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _status, done = downloader.next_chunk()
            total = fh.tell()
            if total > MAX_ZIP_BYTES:
                raise ShareError(f"O pacote excede o limite de {_human(MAX_ZIP_BYTES)}.")
    return total


def _unique_dir(base: str, name: str) -> str:
    candidate = os.path.join(base, name)
    index = 2
    while os.path.exists(candidate):
        candidate = os.path.join(base, f"{name}-{index}")
        index += 1
    return candidate


def _unique_file(directory: str, name: str) -> str:
    stem, ext = os.path.splitext(name)
    candidate = os.path.join(directory, name)
    index = 2
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem}-{index}{ext}")
        index += 1
    return candidate


def _imported_note(text: str, title: str, slug: str, source: str) -> str:
    """Nota recebida: frontmatter do agente + metadados originais + corpo."""
    original_meta = ""
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            original_meta = text[3:end].strip()
            body = text[end + 4:].lstrip("\n")
    head = [
        "---",
        f'title: "{title.replace(chr(34), chr(39))[:160]}"',
        f"created: {_now()}",
        "created_by: pesquisai",
        f"updated: {_now()}",
        "type: inbox",
        "tags: [pesquisai/inbox]",
        f"session_id: {os.environ.get('OPENCODE_SESSION_ID', '')}",
        "status: review",
        "source_language: pt-BR",
        f'imported_from: "{slug}"',
        f"imported_at: {_now()}",
        f'original_path: "{source}"',
        "evidence_refs: []",
        "---",
        "",
        f"# {title}",
        "",
        f"> Nota recebida pelo compartilhamento `{slug}` (importada em {_now()}).",
        "> Revise antes de usar: o conteúdo veio de outro usuário.",
        "",
    ]
    if original_meta:
        head += ["## Metadados da nota original", "", "```yaml", original_meta, "```", ""]
    return "\n".join(head) + body.rstrip() + "\n"


def import_package(zip_path: str, source: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Valida o pacote contra o manifesto e importa sem sobrescrever nada."""
    root = root_dir()
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ShareError("O arquivo enviado não é um pacote .zip válido.") from exc
    with zf:
        names = set(zf.namelist())
        if "manifest.json" not in names:
            raise ShareError("O pacote não tem manifest.json — não é um pacote do UFVAI.")
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ShareError("O manifest.json do pacote é inválido.") from exc
        if manifest.get("format") != FORMAT:
            raise ShareError(
                f"Formato de pacote não reconhecido: {manifest.get('format')!r}."
            )
        slug = re.sub(r"[^A-Za-z0-9_\-]", "-", str(manifest.get("slug") or "pacote"))[:80]
        items = manifest.get("items") or {}
        entries: list[tuple[str, dict[str, Any], str]] = []
        conv = items.get("conversation")
        if isinstance(conv, dict) and conv.get("path"):
            entries.append(("conversation", conv, "conversa.md"))
        for kind in ("outputs", "memories"):
            for item in items.get(kind) or []:
                if isinstance(item, dict) and item.get("path"):
                    entries.append((kind, item, ""))
        if not entries:
            raise ShareError("O pacote não tem itens para importar.")

        total = 0
        for _kind, item, _name in entries:
            path = str(item.get("path") or "")
            parts = [p for p in path.split("/") if p not in ("", ".")]
            if path.startswith("/") or any(p == ".." for p in parts) or not parts:
                raise ShareError(f"Caminho inválido no manifesto: {path!r}.")
            info = zf.getinfo(path)
            if info.file_size > MAX_FILE_BYTES:
                raise ShareError(f"Arquivo grande demais no pacote: {path}.")
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise ShareError("O pacote excede o limite de tamanho para importação.")
            data = zf.read(path)
            if hashlib.sha256(data).hexdigest() != str(item.get("sha256") or ""):
                raise ShareError(f"O conteúdo de {path} não confere com o manifesto.")

        received = _unique_dir(received_dir(), slug)
        os.makedirs(received, exist_ok=True)
        memory_dir = _unique_dir(os.path.join(root, "vault", "inbox"), f"recebido-{slug}")
        os.makedirs(memory_dir, exist_ok=True)

        imported: dict[str, Any] = {"conversation": None, "outputs": [], "memories": []}
        warnings: list[str] = []
        for kind, item, fixed_name in entries:
            path = str(item["path"])
            data = zf.read(path)
            if kind == "conversation":
                dest = os.path.join(received, "conversa.md")
                with open(dest, "wb") as fh:
                    fh.write(data)
                imported["conversation"] = _rel(dest, root)
                continue
            if kind == "outputs":
                source_rel = str(item.get("source") or path[len("outputs/"):])
                if not source_rel.startswith("outputs-"):
                    source_rel = f"outputs-recebidos/{os.path.basename(path)}"
                dest = _safe_join(received, source_rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if os.path.exists(dest):
                    dest = _unique_file(os.path.dirname(dest), os.path.basename(dest))
                with open(dest, "wb") as fh:
                    fh.write(data)
                imported["outputs"].append(_rel(dest, root))
                continue
            text = data.decode("utf-8", "replace")
            title = str(item.get("title") or os.path.splitext(os.path.basename(path))[0])
            dest = _unique_file(memory_dir, os.path.basename(path))
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(_imported_note(text, title, slug, str(item.get("source") or path)))
            imported["memories"].append(_rel(dest, root))
    return {
        "ok": True,
        "slug": slug,
        "source": dict(source or {}),
        "imported": imported,
        "warnings": warnings,
        "note": str(manifest.get("note") or ""),
    }


# ── API usada pelas rotas da interface web ──────────────────────────────────

def _package_info(base: str) -> dict[str, Any]:
    root = root_dir()
    manifest: dict[str, Any] = {}
    try:
        with open(os.path.join(base, "manifest.json"), "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError):
        manifest = {}
    side: dict[str, Any] = {}
    try:
        with open(os.path.join(base, "compartilhamento.json"), "r", encoding="utf-8") as fh:
            side = json.load(fh)
    except (OSError, ValueError):
        side = {}
    items = manifest.get("items") or {}
    return {
        "slug": os.path.basename(base),
        "path": _rel(base, root),
        "created": str(manifest.get("created") or side.get("created") or ""),
        "visibility": str(side.get("visibility") or ""),
        "emails": list(side.get("emails") or []),
        "folderUrl": str(side.get("folderUrl") or ""),
        "zipUrl": str(side.get("zipUrl") or ""),
        "bytes": int((manifest.get("zip") or {}).get("bytes") or 0),
        "files": (
            (1 if items.get("conversation") else 0)
            + len(items.get("outputs") or [])
            + len(items.get("memories") or [])
        ),
    }


# ── escopo da conversa (outputs/memórias ligados à sessão) ────────────────
#
# Pedido do autor (13/12/2026): ao compartilhar, aparecerem as memórias e os
# outputs DA CONVERSA que se quer compartilhar — buscar as pastas e memórias
# da conversa. Três sinais, em ordem de força:
#   1. caminho citado no texto/ferramentas da conversa (fraco: só o nome);
#   2. arquivo alterado por uma ferramenta (escrita) na conversa;
#   3. nota gravada pela memória durante a conversa (frontmatter com o
#      `session_id` desta sessão).
# Há ainda um sinal auxiliar: o diretório melhor citado (a "pasta da
# conversa") tem todos os seus arquivos marcados. Nada é inventado: só entra
# quem foi citado/alterado/gravado, ou está dentro da pasta da conversa.

# Ferramentas que ESCREVEM arquivo (sinal forte, como a escrita da conversa).
_WRITE_TOOLS = frozenset({
    "write", "edit", "apply_patch", "notebookedit", "multiedit",
})
# Ferramentas de linha de comando: o COMANDO diz o que a sessão criou (14/12:
# nesta instalação os outputs nascem por script — `bash`, heredoc Python, `cp`,
# `zip` — e não por `write`/`edit`, por isso a sessão de 13–14/12 mostrava
# 0 outputs no escopo mesmo tendo gerado o pacote inteiro).
_SHELL_TOOLS = frozenset({
    "shell", "bash", "sh", "zsh", "terminal", "run", "exec", "execute",
})
_SHELL_WRITE_HINT = re.compile(
    r"(?:>>?[^>&=]|\btee\b|\bcp\b|\bmv\b|\binstall\b|\brsync\b|\bdd\b|"
    r"\btruncate\b|\bsed\s+-i|\bpatch\b|\bunzip\b|\bzip\b|\btar\b|"
    r"\btouch\b|\bmkdir\b|\bchmod\b|\bopen\s*\()",
    re.I,
)
_SHELL_TOKEN = re.compile(r"""[A-Za-z0-9_.~/\-][^\s"'`|<>&;()\[\]{},*?]*""")
_SHELL_QUOTED = re.compile(r"""(['"])((?:\\.|(?!\1).){1,400})\1""")
_CONV_TEXT_LIMIT = 2_000_000   # teto de texto varrido por conversa
_CONV_JSON_LIMIT = 200_000     # teto de JSON serializado por ferramenta
# Janela de tolerância (s) entre o início da conversa e o `mtime` de um arquivo
# criado por comando — cobre o relógio do arquivo anterior à 1ª mensagem.
_SHELL_MTIME_SLACK = 300
# Pastas da memória cujas notas contam como "notas do projeto" (o research/ e o
# MOC do projeto que a conversa produziu). Diários e inbox ficam de fora.
_PROJECT_NOTE_DIRS = frozenset({"research", "moc"})


def _conv_scalar_paths(value: Any, out: list[str], depth: int = 0) -> None:
    """Coleta strings de caminhos em estruturas aninhadas (input/output)."""
    if depth > 6:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _conv_scalar_paths(item, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _conv_scalar_paths(item, out, depth + 1)


def _conv_norm(value: str) -> str:
    """Normaliza um caminho citado (separadores `/`, sem `./` inicial)."""
    return str(value or "").replace("\\", "/").strip().lstrip("./")


def _conv_tool_strings(tool: Mapping[str, Any]) -> list[str]:
    strings: list[str] = []
    for field in ("input", "output", "title"):
        value = tool.get(field)
        if value is None:
            continue
        if isinstance(value, str):
            strings.append(value)
        else:
            try:
                strings.append(json.dumps(value, ensure_ascii=False)[:_CONV_JSON_LIMIT])
            except (TypeError, ValueError):
                pass
    return strings


def _shell_candidates(tool: Mapping[str, Any]) -> list[str]:
    """Caminhos citados no COMANDO de uma ferramenta de linha de comando.

    Só vale quando o comando tem indício de escrita (redirecionamento, `cp`,
    `tee`, heredoc com `open(...)`, `zip`…): aí todos os caminhos do comando
    são candidatos e o `mtime` decide se foram gerados nesta conversa. Sem
    indício de escrita (ex.: `ls`, `find`, `grep`), nada é coletado — foi
    assim que uma listagem derramou milhares de caminhos no histórico.
    """
    name = str(tool.get("name") or "").lower()
    if name not in _SHELL_TOOLS:
        return []
    inp = tool.get("input")
    command = inp.get("command") if isinstance(inp, Mapping) else None
    if not isinstance(command, str) or not command.strip():
        return []
    if not _SHELL_WRITE_HINT.search(command):
        return []
    raw: list[str] = []
    raw.extend(match.group(2) for match in _SHELL_QUOTED.finditer(command))
    raw.extend(match.group(0) for match in _SHELL_TOKEN.finditer(command))
    return raw


def _conv_session_notes(sid: str) -> set[str]:
    """Notas da memória gravadas com o `session_id` desta conversa."""
    found: set[str] = set()
    if not sid:
        return found
    pattern = re.compile(r'^session_id:\s*"?' + re.escape(sid) + r'"?\s*$', re.M)
    for rel, text in _vault_notes():
        if pattern.search(text):
            found.add(rel)
    return found


def _vault_notes() -> list[tuple[str, str]]:
    """``[(caminho relativo, texto)]`` das notas ``.md`` da Minha memória."""
    root = root_dir()
    vault = os.path.join(root, "vault")
    found: list[tuple[str, str]] = []
    if not os.path.isdir(vault):
        return found
    for dirpath, dirnames, filenames in os.walk(vault):
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDED_VAULT_DIRS and not d.startswith(".")
        ]
        for filename in filenames:
            if not filename.lower().endswith(".md"):
                continue
            full = os.path.join(dirpath, filename)
            if os.path.islink(full):
                continue
            found.append((_rel(full, root), _read_text(full, 12_000)))
    return found


def _conv_project_notes(slugs: set[str]) -> set[str]:
    """Notas de pesquisa/MOC do PROJETO que a conversa produziu.

    Pedido do autor (14/12): além das notas com o `session_id`, entram as notas
    do projeto — o `research/` e o MOC que citam a pasta ``outputs-<slug>``
    gerada nesta conversa (e qualquer nota com ``project: <slug>`` no
    frontmatter). Diários e inbox ficam de fora.
    """
    found: set[str] = set()
    if not slugs:
        return found
    project_re = re.compile(
        r"^project:\s*\"?(" + "|".join(re.escape(s) for s in sorted(slugs)) + r")\"?\s*$",
        re.M,
    )
    for rel, text in _vault_notes():
        parts = rel.split("/")
        if len(parts) < 3 or parts[0] != "vault":
            continue
        if parts[1] in EXCLUDED_VAULT_DIRS:
            continue
        in_project_dir = parts[1] in _PROJECT_NOTE_DIRS
        if not in_project_dir and not project_re.search(text):
            continue
        if project_re.search(text) or any(
            f"outputs-{slug}" in text or slug in parts[-1] for slug in slugs
        ):
            found.add(rel)
    return found


def _output_meta(rel: str) -> dict[str, Any] | None:
    """Metadados de UM arquivo de ``outputs-*`` (para o catálogo travado)."""
    root = root_dir()
    text = str(rel or "").replace("\\", "/").strip()
    if not text:
        return None
    full = _safe_join(root, text)
    if os.path.islink(full) or not os.path.isfile(full):
        return None
    try:
        size = os.path.getsize(full)
        mtime = int(os.path.getmtime(full))
    except OSError:
        return None
    return {
        "path": _rel(full, root),
        "name": os.path.basename(full),
        "folder": text.split("/")[0],
        "size": size,
        "kind": "file",
        "mtime": mtime,
    }


def _memory_meta(rel: str) -> dict[str, Any] | None:
    """Metadados de UMA nota da Minha memória (para o catálogo travado)."""
    root = root_dir()
    text_rel = str(rel or "").replace("\\", "/").strip()
    if not text_rel:
        return None
    full = _safe_join(root, text_rel)
    if os.path.islink(full) or not os.path.isfile(full):
        return None
    text = _read_text(full, 40_000)
    meta_type = re.search(r"^type:\s*([^\n]+)$", text, re.M)
    updated = re.search(r"^updated:\s*([^\n]+)$", text, re.M)
    try:
        mtime = int(os.path.getmtime(full))
    except OSError:
        mtime = 0
    body = re.sub(r"^---.*?^---\s*", "", text, flags=re.S | re.M)
    return {
        "path": _rel(full, root),
        "title": _title_of(full, text),
        "type": (meta_type.group(1).strip() if meta_type else
                 os.path.basename(os.path.dirname(full))),
        "updated": (updated.group(1).strip()[:10] if updated else
                    datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%d")),
        "preview": " ".join(body.split())[:200],
        "mtime": mtime,
    }


def conversation_scope(
    sid: str,
    rows: list[dict[str, Any]],
    outputs: list[dict[str, Any]] | None = None,
    memories: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Outputs/memórias DESTA conversa (critério estrito, por caminho).

    Relato do autor (14/12): "o filtro não funciona — tem vários arquivos que
    não são desta conversa". Causas encontradas e removidas:

    1. **janela temporal** (tudo modificado durante a conversa, mesmo por
       outra sessão) — removida como critério isolado;
    2. **pasta inteira** (qualquer menção marcava a pasta `outputs-*` toda)
       — removida;
    3. **JSON de saída de ferramenta varrido como "menção"**: uma listagem
       (`ls`/`find`/`glob`) despejava milhares de caminhos no histórico e
       tudo virava "citado" — a menção agora só vale no **texto visível**
       (mensagens do usuário/assistente);
    4. **mesmo diretório de uma escrita** marcava irmãos nunca tocados —
       removido: escrita vale só para o arquivo exato.

    Entram apenas:
    - arquivo **escrito/editado** por ferramenta de escrita nesta conversa
      (caminho exato, normalizado para relativo à raiz);
    - arquivo **citado por caminho relativo** no texto visível;
    - arquivo **criado por comando** nesta conversa: caminho no `input` de uma
      ferramenta de linha de comando que tem indício de escrita (`cp`, `tee`,
      `>`/`>>`, heredoc com `open(...)`, `zip`…) **e** `mtime` dentro da
      conversa (14/12 — é assim que os outputs nascem nesta instalação);
    - nota de memória gravada com o ``session_id`` desta sessão;
    - nota de **pesquisa/MOC do projeto** que cita a pasta ``outputs-<slug>``
      (pedido do autor, 14/12).

    O resultado não depende do catálogo (que é truncado em ``MAX_LIST``): os
    caminhos são conferidos no sistema de arquivos.
    """
    root = root_dir()
    texts: list[str] = []
    created_ms: list[int] = []
    write_paths: set[str] = set()
    shell_raw: set[str] = set()

    def _norm_candidate(value: str, allow_space: bool = False) -> str:
        """Normaliza um candidato a caminho para relativo à raiz (ou '')."""
        item = _conv_norm(value)
        if not item or "/" not in item:
            return ""
        if os.path.isabs(item):
            try:
                rel = _rel(item, root).replace("\\", "/")
            except Exception:  # noqa: BLE001
                return ""
            return "" if rel.startswith("..") else rel
        # descarta prosa com espaços (ex.: saída de ferramenta inteira)
        if not allow_space and (" " in item or "\n" in item):
            return ""
        if "\n" in item:
            return ""
        return item

    def _write_paths_of(tool: Mapping[str, Any]) -> list[str]:
        """Caminhos de arquivo que ESTA ferramenta escreveu/editou."""
        name = str(tool.get("name") or "").lower()
        if name not in _WRITE_TOOLS:
            return []
        inp = tool.get("input")
        found: list[str] = []
        if isinstance(inp, Mapping):
            for key in ("filePath", "path", "file_path", "filename", "filepath"):
                value = inp.get(key)
                if isinstance(value, str):
                    norm = _norm_candidate(value)
                    if norm:
                        found.append(norm)
        return found

    for row in rows or []:
        created = int(row.get("created") or 0)
        if created:
            created_ms.append(created)
        for field in ("text", "reasoning"):
            value = row.get(field)
            if isinstance(value, str) and value:
                texts.append(value)
        for tool in row.get("tools") or []:
            if not isinstance(tool, Mapping):
                continue
            write_paths.update(_write_paths_of(tool))
            for cand in _shell_candidates(tool):
                norm = _norm_candidate(cand, allow_space=True)
                if norm:
                    shell_raw.add(norm)

    # menção = caminho citado no TEXTO VISÍVEL (nunca no JSON de ferramenta)
    cited: set[str] = set()
    for blob in texts:
        for match in re.findall(r"[A-Za-z0-9_][^\s\"'<>()\[\]{},;]*", blob):
            norm = _norm_candidate(match)
            if norm:
                cited.add(norm)

    real_ms = [n for n in created_ms if n > 1_000_000_000_000]
    start_ms = min(real_ms) if real_ms else 0
    start_s = start_ms / 1000.0

    end_s = max(real_ms) / 1000.0 if real_ms else 0.0

    def _in_window(full: str) -> bool:
        """Arquivo com `mtime` dentro desta conversa (± tolerância)."""
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            return False
        if start_s and mtime < start_s - _SHELL_MTIME_SLACK:
            return False
        if end_s and mtime > end_s + _SHELL_MTIME_SLACK:
            return False
        return True

    # comando que escreve: só vale o arquivo que existe e cujo `mtime` cai
    # dentro desta conversa (um `ls`/`find` não tem indício de escrita).
    shell_paths: set[str] = set()
    for rel in shell_raw:
        if not rel.startswith("outputs-"):
            continue
        full = os.path.join(root, *rel.split("/"))
        if os.path.islink(full) or not os.path.isfile(full):
            continue
        if not _in_window(full):
            continue
        shell_paths.add(rel)

    # Projeto da conversa: uma pasta `outputs-<slug>` nomeada no texto visível
    # ou no comando de uma ferramenta. DENTRO dela, entra o que foi escrito
    # durante a conversa (`mtime`) — é assim que os entregáveis aparecem aqui,
    # porque nascem de script (`snapshot.sh`, `gerar_pacote.sh`, `zip`), não de
    # `write`/`edit`. Fora da pasta, vale só o caminho exato (escrita/citação).
    def _folder_of(value: str) -> str:
        text = _norm_candidate(value, allow_space=True) or _conv_norm(value)
        for part in text.split("/"):
            if re.fullmatch(r"outputs-[A-Za-z0-9._-]+", part):
                return part
        return ""

    named_folders = {f for f in (_folder_of(t) for t in write_paths | cited | shell_raw) if f}
    generated: set[str] = set()
    for folder in named_folders:
        base = os.path.join(root, folder)
        if not os.path.isdir(base) or os.path.islink(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [
                d for d in dirnames
                if d not in EXCLUDED_OUTPUT_DIRS and not d.startswith(".")
            ]
            for filename in filenames:
                if filename.startswith(".") or _is_keylike(filename):
                    continue
                full = os.path.join(dirpath, filename)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                if _in_window(full):
                    generated.add(_rel(full, root))

    touched = write_paths | cited | shell_paths

    def _file_exists(rel: str) -> bool:
        full = os.path.join(root, *rel.split("/"))
        return os.path.isfile(full) and not os.path.islink(full)

    scoped_outputs = sorted(
        {p for p in touched if p.startswith("outputs-") and _file_exists(p)}
        | {p for p in generated if _file_exists(p)}
    )
    scoped_memories = {
        p for p in touched
        if p.startswith("vault/") and _file_exists(p)
        and len(p.split("/")) > 2 and p.split("/")[1] not in EXCLUDED_VAULT_DIRS
    }

    session_notes = _conv_session_notes(sid)
    folders = {p.split("/")[0] for p in scoped_outputs}
    slugs = {f[len("outputs-"):] for f in folders if f.startswith("outputs-")}
    project_notes = _conv_project_notes(slugs)
    scoped_memories |= {p for p in (session_notes | project_notes) if _file_exists(p)}

    return {
        "scopedOutputs": scoped_outputs,
        "scopedMemories": sorted(scoped_memories),
        "scope": {
            "start": start_ms,
            "end": max(real_ms) if real_ms else 0,
            # sem "pasta da conversa": a pasta NÃO é expandida (14/12)
            "folder": "",
            "paths": sorted(touched),
        },
        "debug": {
            "writePaths": sorted(write_paths),
            "shellPaths": sorted(shell_paths),
            "projectFolders": sorted(named_folders),
            "generated": len(generated),
            "citedPaths": len(cited),
            "sessionNotes": sorted(session_notes),
            "projectNotes": sorted(project_notes),
            "rows": len(rows or []),
        },
    }


def api_catalog(sid: str = "") -> dict[str, Any]:
    """Catálogo TRAVADO: só o que esta conversa gerou (14/12, pedido do autor).

    ``outputs``/``memories`` devolvem exatamente o escopo (as mesmas listas de
    ``scopedOutputs``/``scopedMemories``), com metadados lidos do disco — não
    mais o catálogo global truncado em ``MAX_LIST``. Sem ``sid`` (ou com a
    sessão já fora do motor) as listas vêm vazias: nada de outra conversa
    aparece para ser compartilhado.
    """
    conversation: dict[str, Any] = {"available": False, "sid": "", "title": "", "messages": 0}
    scoped_outputs: list[str] = []
    scoped_memories: list[str] = []
    scope: dict[str, Any] = {"start": 0, "end": 0, "folder": "", "paths": []}
    if sid:
        try:
            from . import webapi

            row = webapi.session(sid) or {}
            rows = webapi.messages(sid, limit=500) if row else []
            conversation = {
                "available": bool(row),
                "sid": sid,
                "title": str(row.get("title") or ""),
                "messages": len(rows),
            }
            if rows:
                found = conversation_scope(sid, rows)
                scoped_outputs = found["scopedOutputs"]
                scoped_memories = found["scopedMemories"]
                scope = found["scope"]
        except Exception:  # noqa: BLE001 — catálogo não depende da conversa
            conversation = {"available": False, "sid": sid, "title": "", "messages": 0}
            scoped_outputs, scoped_memories = [], []
    outputs = [row for row in (_output_meta(p) for p in scoped_outputs) if row]
    memories = [row for row in (_memory_meta(p) for p in scoped_memories) if row]
    return {
        "ok": True,
        "root": root_dir(),
        "conversation": conversation,
        "outputs": outputs,
        "memories": memories,
        "scopedOutputs": scoped_outputs,
        "scopedMemories": scoped_memories,
        "scope": scope,
        "locked": True,
    }





def _rewrite_package_readme(
    rel: str,
    manifest: Mapping[str, Any],
    zip_url: str = "",
    folder_url: str = "",
    note: str = "",
) -> None:
    """Regenera LEIA-ME.txt com os links reais e refaz o pacote.zip.

    O zip é refeito porque o próprio arquivo distribuído precisa conter o
    link (é o arquivo que o destinatário baixa/sobe). Best-effort: falha de
    disco aqui não pode derrubar um compartilhamento já aplicado.
    """
    from .shared_readme import build_shared_readme

    base = os.path.join(root_dir(), rel)
    items = manifest.get("items") or {}
    text = build_shared_readme(
        str(manifest.get("slug") or os.path.basename(base)),
        str(manifest.get("created") or ""),
        note=note or str(manifest.get("note") or ""),
        conversation=bool(items.get("conversation")),
        n_outputs=len(items.get("outputs") or []),
        n_memories=len(items.get("memories") or []),
        zip_url=zip_url,
        folder_url=folder_url,
    )
    with open(os.path.join(base, "LEIA-ME.txt"), "w", encoding="utf-8") as fh:
        fh.write(text)
    zip_path = os.path.join(base, "pacote.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, _dirnames, filenames in os.walk(base):
            for filename in sorted(filenames):
                if filename == "pacote.zip":
                    continue
                full = os.path.join(dirpath, filename)
                zf.write(full, os.path.relpath(full, base).replace(os.sep, "/"))


def scope_allowed(sid: str) -> tuple[set[str], set[str]]:
    """Lista FECHADA do que esta conversa gerou: (outputs, memórias).

    É a mesma conta do catálogo (``conversation_scope``), sem o teto do
    catálogo. Sem sessão, ou com a sessão já fora do motor, recusa: sem
    histórico não há como provar o que foi gerado aqui.
    """
    if not sid:
        raise ShareError(
            "Não há sessão aberta: só é possível compartilhar o que foi gerado "
            "nesta conversa."
        )
    from . import webapi

    row = webapi.session(sid) or {}
    if not row:
        raise ShareError(
            "Esta conversa não está mais disponível no motor; não é possível "
            "confirmar o que ela gerou, então nada é compartilhado."
        )
    rows = webapi.messages(sid, limit=2_000)
    if not rows:
        raise ShareError("Esta conversa não tem mensagens para conferir o escopo.")
    found = conversation_scope(sid, rows)
    return set(found["scopedOutputs"]), set(found["scopedMemories"])


def api_create(body: Mapping[str, Any] | None) -> dict[str, Any]:
    data = body if isinstance(body, Mapping) else {}
    visibility = str(data.get("visibility") or "").strip()
    if visibility not in ("email", "anyone"):
        raise ShareError(
            "Escolha como compartilhar: com uma pessoa (e-mail) ou com qualquer "
            "pessoa que tiver o link."
        )
    emails: list[str] = []
    if visibility == "email":
        raw = data.get("emails")
        if isinstance(raw, str):
            raw = [part.strip() for part in re.split(r"[,;\s]+", raw) if part.strip()]
        for item in raw or []:
            email = str(item).strip()
            if not EMAIL_RE.match(email):
                raise ShareError(f"E-mail inválido: {email!r}.")
            if email not in emails:
                emails.append(email)
        if not emails:
            raise ShareError("Informe o e-mail de quem vai receber.")
    elif data.get("confirmPublic") is False:
        raise ShareError(
            "Confirme que o link se tornará público antes de compartilhar."
        )

    sid = str(data.get("sid") or "").strip()
    # trava (14/12): só entra no pacote o que ESTA conversa gerou. A lista é
    # fechada e calculada antes de montar a pasta — sem sessão (ou com a sessão
    # fora do motor) nada é compartilhado.
    _scope_out, _scope_mem = scope_allowed(sid)
    created = create_package(
        sid=sid,
        conversation=bool(data.get("conversation")),
        outputs=data.get("outputs") or [],
        memories=data.get("memories") or [],
        note=str(data.get("note") or ""),
        allowed_outputs=_scope_out,
        allowed_memories=_scope_mem,
    )
    warnings = list(created["warnings"])
    share = drive_share(created["path"], visibility, emails)
    if not share.get("ok"):
        warnings.append(str(share.get("error") or ""))
    # v0.7.13 (sem bump): com o compartilhamento aplicado, o LEIA-ME é
    # regenerado já com o LINK REAL do pacote.zip (e o zip é refeito), para o
    # destinatário encontrar o link dentro do próprio pacote.
    zip_url = str(share.get("zipUrl") or "")
    folder_url = str(share.get("folderUrl") or "")
    readme_text = ""
    try:
        _rewrite_package_readme(
            created["path"], created["manifest"],
            zip_url=zip_url, folder_url=folder_url,
            note=str(data.get("note") or ""),
        )
        readme_text = _read_text(
            os.path.join(root_dir(), created["path"], "LEIA-ME.txt")
        )
    except Exception:  # noqa: BLE001 — o pacote já foi compartilhado
        readme_text = ""
    # Mensagem pronta para enviar ao destinatário. No modo por e-mail ela
    # viaja no CORPO da notificação do Drive (parâmetro `message`), com o
    # link real do pacote.zip.
    from .shared_readme import build_shared_readme

    _items = created["manifest"].get("items") or {}
    message_text = build_shared_readme(
        created["slug"], created["manifest"]["created"],
        note=str(data.get("note") or ""),
        conversation=bool(_items.get("conversation")),
        n_outputs=len(_items.get("outputs") or []),
        n_memories=len(_items.get("memories") or []),
        zip_url=zip_url, folder_url=folder_url,
    )
    account = drive_account()
    if account:
        created["manifest"]["sender"]["email"] = account
        with open(
            os.path.join(root_dir(), created["path"], "manifest.json"),
            "w", encoding="utf-8",
        ) as fh:
            json.dump(created["manifest"], fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    side = {
        "created": created["manifest"]["created"],
        "visibility": visibility,
        "emails": emails,
        "folderUrl": str(share.get("folderUrl") or ""),
        "zipUrl": str(share.get("zipUrl") or ""),
        "zipId": str(share.get("zipId") or ""),
    }
    with open(
        os.path.join(root_dir(), created["path"], "compartilhamento.json"),
        "w", encoding="utf-8",
    ) as fh:
        json.dump(side, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return {
        "ok": True,
        "package": {
            "slug": created["slug"],
            "path": created["path"],
            "files": created["files"],
            "bytes": created["bytes"],
            "zip": created["zip"],
        },
        "message": message_text,
        "readme": readme_text,
        "share": {
            "visibility": visibility,
            "folderUrl": str(share.get("folderUrl") or ""),
            "zipUrl": str(share.get("zipUrl") or ""),
            "zipId": str(share.get("zipId") or ""),
            "emails": emails,
        },
        "warnings": [item for item in warnings if item],
    }


def api_list() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    # 14/12 (sem bump): pasta nova (backups/) + legada (raiz) — pacotes antigos
    # continuam listáveis e revogáveis.
    for base in (shares_dir(), os.path.join(root_dir(), LEGACY_SHARES_DIRNAME)):
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base), reverse=True):
            full = os.path.join(base, name)
            if os.path.isdir(full) and os.path.isfile(os.path.join(full, "manifest.json")):
                rows.append(_package_info(full))
    rows.sort(key=lambda row: row.get("created") or "", reverse=True)
    return {"ok": True, "packages": rows}


def api_revoke(body: Mapping[str, Any] | None) -> dict[str, Any]:
    data = body if isinstance(body, Mapping) else {}
    rel = str(data.get("path") or "").strip()
    prefixes = (f"{BACKUPS_DIRNAME}/{SHARES_DIRNAME}/", f"{LEGACY_SHARES_DIRNAME}/")
    if not any(rel.startswith(prefix) for prefix in prefixes):
        raise ShareError(
            f"Informe o caminho do pacote em {BACKUPS_DIRNAME}/{SHARES_DIRNAME}/."
        )
    _safe_join(root_dir(), rel)
    removed = drive_revoke(rel)
    side_path = os.path.join(root_dir(), rel, "compartilhamento.json")
    try:
        with open(side_path, "r", encoding="utf-8") as fh:
            side = json.load(fh)
        side.update({"visibility": "revogado", "folderUrl": "", "zipUrl": ""})
        with open(side_path, "w", encoding="utf-8") as fh:
            json.dump(side, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except (OSError, ValueError):
        pass
    return {"ok": True, "revoked": removed}


def api_receive(body: Mapping[str, Any] | None) -> dict[str, Any]:
    data = body if isinstance(body, Mapping) else {}
    upload = data.get("upload")
    tmp_dir = tempfile.mkdtemp(prefix="ufvai-share-")
    try:
        if isinstance(upload, Mapping) and upload.get("data"):
            try:
                raw = base64.b64decode(str(upload["data"]), validate=False)
            except (ValueError, TypeError) as exc:
                raise ShareError("O arquivo enviado não pôde ser lido.") from exc
            if len(raw) > MAX_ZIP_BYTES:
                raise ShareError(f"O pacote excede o limite de {_human(MAX_ZIP_BYTES)}.")
            zip_path = os.path.join(tmp_dir, "pacote.zip")
            with open(zip_path, "wb") as fh:
                fh.write(raw)
            source = {"kind": "upload", "id": "", "name": str(upload.get("name") or "")}
        else:
            file_id = parse_drive_id(str(data.get("link") or ""))
            zip_path = os.path.join(tmp_dir, "pacote.zip")
            source = {"kind": "drive-link", "id": file_id}
            try:
                download_public(file_id, zip_path)
            except ShareError:
                # A permissão de link público leva alguns segundos para
                # propagar; uma segunda tentativa resolve o caso comum de
                # receber logo após o remetente compartilhar.
                time.sleep(6)
                try:
                    download_public(file_id, zip_path)
                except ShareError:
                    # Link privado compartilhado com a conta: tenta pela API.
                    download_api(file_id, zip_path)
        return import_package(zip_path, source)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
