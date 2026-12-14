"""model_policy.py — modelo padrão e cadeia de fallback (v0.7.13, sem bump).

Pedido do autor (13/12/2026): "O modelo padrão quando abre, se o usuário não
selecionar um modelo preferido, deve ser o big pickle com fallback para o
gemini-flash-lite-latest e depois os gratuitos que tiverem disponíveis", com a
sequência visível e editável nos Ajustes.

Regras:
- Sem preferência explícita (``mode == "auto"``): a cadeia é
  ``opencode/big-pickle`` → ``google/gemini-flash-lite-latest`` → demais
  modelos gratuitos do catálogo, em ordem determinística de provedores.
- Com preferência explícita (``mode == "user"``): o padrão e a ordem são os
  que o usuário escolheu; nada é reordenado por conta própria. Um modelo que
  saiu do catálogo é apenas sinalizado como ausente — o motor usa o primeiro
  disponível da cadeia.
- A escolha fica em ``config/prefs.json`` (Drive, sobrevive ao Colab) e é
  espelhada em ``~/.config/opencode/ufvai-model-chain.json`` para o plugin
  ``ufvai-retry`` usá-la em tempo de execução.

Funções puras onde possível (testáveis sem rede e sem escrever em disco).
Nunca levanta no boot: quem chama trata ``ValueError`` só na validação de
escolhas do usuário.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from . import free_models as _fm

# Cabeça da cadeia automática (pedido do autor). O resto entra com os
# gratuitos do catálogo, na ordem de PROVIDER_ORDER.
AUTO_HEAD: tuple[str, ...] = (
    "opencode/big-pickle",
    "google/gemini-flash-lite-latest",
)
MAX_CHAIN: int = 8
PROVIDER_ORDER: tuple[str, ...] = (
    "opencode", "opencode-go", "openrouter", "nvidia", "google",
)
# Variante (esforço) usada quando o Gemini Flash-Lite é o padrão — preserva
# o comportamento da v0.7.10 ("… · high").
DEFAULT_VARIANT_MODEL = "google/gemini-flash-lite-latest"
DEFAULT_VARIANT = "high"

PREFS_KEY = "model_policy"
CHAIN_FILE_ENV = "UFVAI_MODEL_CHAIN_FILE"
OPENCODE_CFG = os.path.expanduser("~/.config/opencode/opencode.json")


# ── utilidades ──────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str:
    """``"google/gemini-flash-lite-latest#high"`` → ``"google/gemini-flash-lite-latest"``."""
    text = str(value or "").strip()
    return text.split("#", 1)[0].strip()


def _known(catalog_ids: Iterable[str] | None) -> set[str]:
    return {_clean(item) for item in (catalog_ids or []) if _clean(item)}


def default_variant(model_id: str) -> str:
    """Variante a gravar no modelo do agente UFVAI para o padrão."""
    return DEFAULT_VARIANT if _clean(model_id) == DEFAULT_VARIANT_MODEL else ""


def _free_sort_key(model_id: str) -> tuple[int, str]:
    provider = _fm.provider_of(model_id)
    try:
        rank = PROVIDER_ORDER.index(provider)
    except ValueError:
        rank = len(PROVIDER_ORDER)
    return (rank, model_id)


def free_ids(catalog_ids: Iterable[str] | None) -> list[str]:
    """Ids gratuitos do catálogo, na ordem determinística de provedores."""
    rows = _fm.filter_free_models(_known(catalog_ids))
    return [row["id"] for row in rows]


# ── cadeia ──────────────────────────────────────────────────────────────────

def auto_chain(catalog_ids: Iterable[str] | None = None) -> list[str]:
    """Cadeia automática: Big Pickle → Gemini Flash-Lite → gratuitos do catálogo.

    Com catálogo conhecido, só entram modelos que existem nele; sem catálogo
    (motor fora do ar), devolve apenas a cabeça — nunca inventa identificador.
    """
    known = _known(catalog_ids)
    if not known:
        return list(AUTO_HEAD)
    chain = [mid for mid in AUTO_HEAD if mid in known]
    for mid in sorted(free_ids(known), key=_free_sort_key):
        if mid not in chain:
            chain.append(mid)
    return chain[:MAX_CHAIN]


def validate_policy(
    mode: Any,
    default: Any = "",
    chain: Iterable[Any] | None = None,
    catalog_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Valida e normaliza uma escolha do usuário. Lança ``ValueError`` (pt-BR)."""
    known = _known(catalog_ids)
    if str(mode or "auto") != "user":
        return {"mode": "auto", "default": "", "chain": auto_chain(known)}

    head = _clean(default)
    if not head or "/" not in head:
        raise ValueError("Escolha um modelo padrão válido (provedor/modelo).")
    if known and head not in known:
        raise ValueError(f"O modelo {head} não está no catálogo do motor.")
    if not known and not _fm.is_free_model(head):
        raise ValueError(
            "Sem o catálogo do motor, só é possível fixar modelos gratuitos."
        )

    items: list[str] = []
    for raw in chain or []:
        mid = _clean(raw)
        if not mid:
            continue
        if "/" not in mid:
            raise ValueError(f"Modelo inválido na cadeia: {mid!r}.")
        if known and mid not in known:
            raise ValueError(f"O modelo {mid} não está no catálogo do motor.")
        if not known and not _fm.is_free_model(mid):
            raise ValueError(
                f"Sem o catálogo do motor, só é possível usar modelos gratuitos ({mid})."
            )
        if mid not in items:
            items.append(mid)
    if head in items:
        items.remove(head)
    items.insert(0, head)
    if len(items) > MAX_CHAIN:
        raise ValueError(f"A cadeia pode ter no máximo {MAX_CHAIN} modelos.")
    return {"mode": "user", "default": head, "chain": items}


def resolve(
    policy: Mapping[str, Any] | None,
    catalog_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Política efetiva: cadeia, itens ausentes do catálogo e modelo a usar."""
    known = _known(catalog_ids)
    stored = policy if isinstance(policy, Mapping) else {}
    raw_chain = [_clean(item) for item in (stored.get("chain") or []) if _clean(item)]
    default = _clean(stored.get("default"))
    mode = "user" if str(stored.get("mode")) == "user" and raw_chain else "auto"
    if mode == "auto":
        raw_chain = auto_chain(known)
        default = raw_chain[0] if raw_chain else ""
    missing = [mid for mid in raw_chain if known and mid not in known]
    available = [mid for mid in raw_chain if not known or mid in known]
    effective = available[0] if available else (raw_chain[0] if raw_chain else "")
    return {
        "mode": mode,
        "default": default or (raw_chain[0] if raw_chain else ""),
        "chain": raw_chain,
        "effective": effective,
        "missing": missing,
        "catalog": bool(known),
        "variant": _clean(stored.get("variant")) if mode == "user" else "",
    }


# ── preferências (Drive) ────────────────────────────────────────────────────

def _drive_base() -> str:
    drive = "/content/drive/My Drive/PesquisAI"
    return drive if os.path.isdir(drive) else os.path.join(
        os.path.expanduser("~"), "PesquisAI"
    )


def prefs_path() -> str:
    """``config/prefs.json`` — mesmo arquivo usado pelo idioma do motor."""
    return os.path.join(_drive_base(), "config", "prefs.json")


def read_prefs(path: str | None = None) -> dict[str, Any]:
    try:
        with open(path or prefs_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — preferência nunca derruba o boot
        return {}


def write_prefs(data: Mapping[str, Any], path: str | None = None) -> dict[str, Any]:
    """Grava o prefs.json de forma atômica e devolve o conteúdo final."""
    target = path or prefs_path()
    payload = dict(data)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return payload


def get_policy(prefs: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Política gravada (sem validar contra o catálogo)."""
    data = prefs if prefs is not None else read_prefs()
    stored = data.get(PREFS_KEY) if isinstance(data, Mapping) else None
    if not isinstance(stored, Mapping):
        return {"mode": "auto", "default": "", "chain": []}
    return {
        "mode": str(stored.get("mode") or "auto"),
        "default": _clean(stored.get("default")),
        "chain": [_clean(item) for item in (stored.get("chain") or []) if _clean(item)],
        "variant": str(stored.get("variant") or "").strip(),
    }


def set_policy(
    mode: Any,
    default: Any = "",
    chain: Iterable[Any] | None = None,
    catalog_ids: Iterable[str] | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    """Valida e grava a política no prefs.json. Devolve a política resolvida."""
    policy = validate_policy(mode, default, chain, catalog_ids)
    prefs = read_prefs(path)
    prefs[PREFS_KEY] = {
        **policy,
        "variant": "",
        "source": "user",
        "updated": _now(),
    }
    write_prefs(prefs, path)
    return resolve(policy, catalog_ids)


def remember_choice(
    model: Mapping[str, Any] | None,
    catalog_ids: Iterable[str] | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    """Escolha explícita no seletor da sessão vira preferência do usuário.

    O modelo escolhido passa a ser o padrão e o primeiro da cadeia; o resto da
    cadeia atual é preservado (sem duplicar). Best-effort: devolve ``{}`` quando
    o modelo não pode ser identificado.
    """
    provider = str((model or {}).get("providerID") or "").strip()
    model_id = str((model or {}).get("id") or "").strip()
    if not provider or not model_id:
        return {}
    ref = f"{provider}/{model_id}"
    known = _known(catalog_ids)
    if known and ref not in known:
        return {}
    current = resolve(get_policy(read_prefs(path)), catalog_ids)
    chain = [ref] + [
        mid for mid in current["chain"] if mid != ref and (not known or mid in known)
    ]
    variant = str((model or {}).get("variant") or "").strip()
    if variant:
        # Variante desconhecida faz o motor recusar o modelo: só a mantém
        # quando o catálogo a lista para este modelo.
        for row in catalog_rows():
            if f"{row.get('providerID')}/{row.get('id')}" != ref:
                continue
            if variant not in [str(item) for item in (row.get("variants") or [])]:
                variant = ""
            break
    policy = validate_policy("user", ref, chain[:MAX_CHAIN], catalog_ids)
    prefs = read_prefs(path)
    prefs[PREFS_KEY] = {
        **policy,
        "variant": variant,
        "source": "user",
        "updated": _now(),
    }
    write_prefs(prefs, path)
    return resolve(prefs[PREFS_KEY], catalog_ids)


# ── catálogo ────────────────────────────────────────────────────────────────

def catalog_ids_from_cli(timeout: float = 25.0) -> list[str]:
    """Ids do catálogo via ``opencode models`` (funciona sem o motor no ar)."""
    binary = shutil.which("opencode") or os.path.expanduser(
        "~/.opencode/bin/opencode"
    )
    if not os.path.isfile(binary):
        return []
    try:
        result = subprocess.run(
            [binary, "models"], capture_output=True, text=True, timeout=timeout
        )
    except Exception:  # noqa: BLE001 — best-effort
        return []
    out: list[str] = []
    for line in (result.stdout or "").splitlines():
        mid = line.strip()
        if mid and " " not in mid and "/" in mid and mid not in out:
            out.append(mid)
    return out


def catalog_rows() -> list[dict[str, Any]]:
    """Catálogo do motor via HTTP (com disponibilidade por provedor)."""
    try:
        from .webapi import catalog  # type: ignore

        data = catalog() or {}
        return [row for row in (data.get("models") or []) if isinstance(row, dict)]
    except Exception:  # noqa: BLE001 — motor fora do ar
        return []


def catalog_ids() -> list[str]:
    """Ids do catálogo: HTTP do motor quando existe, senão o CLI."""
    rows = catalog_rows()
    ids = [
        f"{row.get('providerID')}/{row.get('id')}"
        for row in rows
        if row.get("providerID") and row.get("id")
    ]
    return ids or catalog_ids_from_cli()


def candidates(catalog_ids_: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Modelos candidatos para os Ajustes (com disponibilidade e custo)."""
    rows = catalog_rows()
    out: list[dict[str, Any]] = []
    if rows:
        for row in rows:
            provider = str(row.get("providerID") or "")
            model_id = str(row.get("id") or "")
            if not provider or not model_id:
                continue
            out.append(
                {
                    "id": f"{provider}/{model_id}",
                    "provider": provider,
                    "name": str(row.get("name") or model_id),
                    "available": bool(row.get("available")),
                    "free": bool((row.get("cost") or {}).get("free")),
                    "context": int(row.get("context") or 0),
                }
            )
    else:
        for mid in _known(
            catalog_ids_ if catalog_ids_ is not None else catalog_ids_from_cli()
        ):
            provider = _fm.provider_of(mid)
            out.append(
                {
                    "id": mid,
                    "provider": provider,
                    "name": mid.split("/", 1)[1],
                    "available": True,
                    "free": _fm.is_free_model(mid),
                    "context": 0,
                }
            )
    out.sort(
        key=lambda item: (
            not item["free"],
            not item["available"],
            _free_sort_key(item["id"]),
        )
    )
    return out


# ── aplicação no motor ──────────────────────────────────────────────────────

def chain_file_path() -> str:
    override = str(os.environ.get(CHAIN_FILE_ENV, "") or "").strip()
    if override:
        return override
    return os.path.expanduser("~/.config/opencode/ufvai-model-chain.json")


def write_chain_file(resolved: Mapping[str, Any], path: str | None = None) -> str:
    """Espelho da cadeia para o plugin ``ufvai-retry`` (modo 0644: o runtime
    do plugin não lê arquivo com modo restrito)."""
    target = path or chain_file_path()
    payload = {
        "version": 1,
        "mode": str(resolved.get("mode") or "auto"),
        "default": str(resolved.get("default") or ""),
        "chain": [str(item) for item in (resolved.get("chain") or [])],
        "effective": str(resolved.get("effective") or ""),
        "updated": _now(),
    }
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return target


def apply_to_engine(
    resolved: Mapping[str, Any] | None = None,
    cfg_path: str | None = None,
    catalog_ids_: Iterable[str] | None = None,
) -> str:
    """Grava o modelo efetivo no ``opencode.json`` e o arquivo da cadeia.

    Devolve a referência gravada (``provedor/modelo[#variante]``) ou ``""``
    quando não havia o que gravar / o arquivo não pôde ser lido.
    """
    from .opencode_config import load_json_config, write_json_atomic
    from . import onboarding as _ob

    if resolved is None:
        resolved = resolve(get_policy(), _known(catalog_ids_) or catalog_ids())
    effective = _clean(resolved.get("effective"))
    if not effective:
        return ""
    path = cfg_path or OPENCODE_CFG
    can_write, cfg = load_json_config(path)
    if not can_write:
        return ""
    variant = str(resolved.get("variant") or "").strip() or default_variant(effective)
    selector = f"{effective}#{variant}" if variant else effective
    agent_model = str(((cfg.get("agents") or {}).get("UFVAI") or {}).get("model") or "")
    if cfg.get("model") != effective or agent_model != selector:
        merged = _ob.merge_model(cfg, effective, variant=variant)
        agents = dict(merged.get("agents") or {})
        entry = dict(agents.get("UFVAI") or {})
        entry["model"] = selector
        agents["UFVAI"] = entry
        merged["agents"] = agents
        write_json_atomic(path, merged)
    write_chain_file(resolved)
    return selector


# ── API usada pelas rotas da interface web ──────────────────────────────────

def api_get() -> dict[str, Any]:
    """Estado completo para os Ajustes → Modelo."""
    ids = catalog_ids()
    resolved = resolve(get_policy(), ids)
    rows = candidates(ids)
    for row in rows:
        row["inChain"] = row["id"] in resolved["chain"]
    return {
        "ok": True,
        "mode": resolved["mode"],
        "default": resolved["default"],
        "chain": resolved["chain"],
        "effective": resolved["effective"],
        "missing": resolved["missing"],
        "candidates": rows,
        "limits": {"maxChain": MAX_CHAIN},
    }


def api_post(body: Mapping[str, Any] | None) -> dict[str, Any]:
    """Aplica a escolha do usuário (auto ou user) e devolve o novo estado."""
    data = body if isinstance(body, Mapping) else {}
    ids = catalog_ids()
    mode = str(data.get("mode") or "auto")
    if mode == "user":
        resolved = set_policy(
            "user", data.get("default"), data.get("chain") or [], ids
        )
    else:
        resolved = set_policy("auto", "", [], ids)
    apply_to_engine(resolved, catalog_ids_=ids)
    return api_get()
