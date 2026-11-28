"""pesquisai/onboarding.py — v0.7.10: primeiro uso guiado por provedor.

Objetivo: um usuário que abre o UFVAI pela primeira vez (ou que ainda não tem
nenhuma chave salva) escolhe o provedor numa tela única, recebe o tutorial do
provedor e cola a chave — sem passar pela lista de 15 provedores.

Regras de integridade (valem para este módulo):

* Nenhuma função aqui inventa chave, cota ou modelo: o identificador do modelo
  do Google é um **padrão configurável** (``GOOGLE_DEFAULT_MODEL``) e, quando o
  catálogo do motor está disponível, ele é conferido contra a lista real.
* A chave nunca é registrada em log nem devolvida inteira por API; só
  ``mask_key()``.
* Funções puras (sem rede e sem disco) para poderem ser testadas sem runtime.

O módulo não importa ``launch_app`` para evitar ciclo: o handler HTTP é quem
salva/criptografa e reinicia o serviço.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Mapping

# ── Provedores oferecidos no onboarding ────────────────────────────────────
# `prefixes` serve só para reconhecer o que o usuário colou; a validação real
# é feita pelo provedor na primeira chamada.
PROVIDERS: dict[str, dict[str, Any]] = {
    "google": {
        "id": "google",
        "label": "Google Gemini",
        "env": "GOOGLE_GENERATIVE_AI_API_KEY",
        "prefixes": ("AIza",),
        "url": "https://aistudio.google.com/api-keys",
        "url_label": "aistudio.google.com/api-keys",
        "paid": False,
        "recommended": True,
        "tagline": "Grátis no Google AI Studio · recomendado",
        "model": "google/gemini-flash-lite-latest",
    },
    "nvidia": {
        "id": "nvidia",
        "label": "NVIDIA NIM",
        "env": "NVIDIA_API_KEY",
        "prefixes": ("nvapi-",),
        "url": "https://build.nvidia.com/",
        "url_label": "build.nvidia.com",
        "paid": False,
        "recommended": False,
        "tagline": "Grátis com conta NVIDIA · modelos nvidia/*",
        "model": "",
    },
    "openrouter": {
        "id": "openrouter",
        "label": "OpenRouter",
        "env": "OPENROUTER_API_KEY",
        "prefixes": ("sk-or-",),
        "url": "https://openrouter.ai/keys",
        "url_label": "openrouter.ai/keys",
        "paid": False,
        "recommended": False,
        "tagline": "Grátis nos modelos :free",
        "model": "openrouter/free",
    },
    "opencode_go": {
        "id": "opencode_go",
        "label": "OpenCode Go",
        "env": "OPENCODE_API_KEY",
        "prefixes": ("sk-",),
        "url": "https://opencode.ai/go",
        "url_label": "opencode.ai/go",
        "paid": True,
        "recommended": False,
        "tagline": "Plano pago",
        "model": "",
    },
}

ONBOARDING_ORDER: tuple[str, ...] = ("google", "nvidia", "openrouter", "opencode_go")

# v0.7.11: "Outro provedor" — servidores que o usuário já usa e cuja chave
# ele mesmo cola. A lista é curada; a validação real é sempre no provedor.
# `model` vazio = NÃO troca o modelo padrão (o usuário escolhe depois no
# seletor 🎛️, para não gravar um id que o catálogo do motor não tenha).
OTHER_PROVIDERS: dict[str, dict[str, Any]] = {
    "openai": {
        "id": "openai", "label": "OpenAI", "env": "OPENAI_API_KEY",
        "prefixes": ("sk-", "sk-proj-"),
        "url": "https://platform.openai.com/api-keys",
        "url_label": "platform.openai.com/api-keys",
        "paid": True, "recommended": False,
        "tagline": "GPT-4o / GPT-5 · chave própria", "model": "",
    },
    "anthropic": {
        "id": "anthropic", "label": "Anthropic", "env": "ANTHROPIC_API_KEY",
        "prefixes": ("sk-ant-",),
        "url": "https://console.anthropic.com/settings/keys",
        "url_label": "console.anthropic.com/settings/keys",
        "paid": True, "recommended": False,
        "tagline": "Claude · chave própria", "model": "",
    },
    "groq": {
        "id": "groq", "label": "Groq", "env": "GROQ_API_KEY",
        "prefixes": ("gsk_",),
        "url": "https://console.groq.com/keys",
        "url_label": "console.groq.com/keys",
        "paid": False, "recommended": False,
        "tagline": "Llama / Mixtral · free tier", "model": "",
    },
    "mistral": {
        "id": "mistral", "label": "Mistral", "env": "MISTRAL_API_KEY",
        "prefixes": (),
        "url": "https://console.mistral.ai/api-keys/",
        "url_label": "console.mistral.ai/api-keys",
        "paid": False, "recommended": False,
        "tagline": "Mistral · free tier", "model": "",
    },
    "deepseek": {
        "id": "deepseek", "label": "DeepSeek", "env": "DEEPSEEK_API_KEY",
        "prefixes": ("sk-",),
        "url": "https://platform.deepseek.com/api_keys",
        "url_label": "platform.deepseek.com/api_keys",
        "paid": True, "recommended": False,
        "tagline": "DeepSeek · chave própria", "model": "",
    },
    "together": {
        "id": "together", "label": "Together AI", "env": "TOGETHER_API_KEY",
        "prefixes": (),
        "url": "https://api.together.xyz/settings/api-keys",
        "url_label": "api.together.xyz/settings/api-keys",
        "paid": True, "recommended": False,
        "tagline": "Modelos open-source · chave própria", "model": "",
    },
    "fireworks": {
        "id": "fireworks", "label": "Fireworks AI", "env": "FIREWORKS_API_KEY",
        "prefixes": ("fw_",),
        "url": "https://fireworks.ai/account/api-keys",
        "url_label": "fireworks.ai/account/api-keys",
        "paid": True, "recommended": False,
        "tagline": "Modelos open-source · chave própria", "model": "",
    },
    "xai": {
        "id": "xai", "label": "xAI", "env": "XAI_API_KEY",
        "prefixes": ("xai-",),
        "url": "https://console.x.ai/",
        "url_label": "console.x.ai",
        "paid": True, "recommended": False,
        "tagline": "Grok · chave própria", "model": "",
    },
    "cohere": {
        "id": "cohere", "label": "Cohere", "env": "COHERE_API_KEY",
        "prefixes": (),
        "url": "https://dashboard.cohere.com/api-keys",
        "url_label": "dashboard.cohere.com/api-keys",
        "paid": False, "recommended": False,
        "tagline": "Command · free tier", "model": "",
    },
}

# Modelo padrão quando existe chave do Google. Pedido do autor (v0.7.10):
# "se o usuário tem uma key do google o modelo padrão é o gemini 3.5 flash".
# O id pode ser trocado por `UFVAI_GOOGLE_MODEL` sem mexer no código.
GOOGLE_DEFAULT_MODEL: str = "google/gemini-flash-lite-latest"

# v0.7.10: o modelo padrão é "Gemini Flash-Lite Latest · high". O sufixo `#high`
# é um VARIANTE do motor (esforço de raciocínio) — o `model` raiz não guarda
# variante (doc V2 de modelos), então ele vai no modelo do AGENTE UFVAI.
GOOGLE_DEFAULT_VARIANT: str = "high"

# Ordem de preferência caso o catálogo do motor não tenha o modelo acima.
GOOGLE_MODEL_FALLBACKS: tuple[str, ...] = (
    "google/gemini-flash-lite-latest",
    "google/gemini-3.1-flash-lite",
    "google/gemini-3.5-flash-lite",
    "google/gemini-3.5-flash",
    "google/gemini-3-flash",
    "google/gemini-2.5-flash",
)

CHAVES_DOC_URL = (
    "https://github.com/gustavobraga-byte/PesquisAI/blob/main/docs/CHAVES_API.md"
)
GUIDE_DOC_URL = (
    "https://github.com/gustavobraga-byte/PesquisAI/blob/main/docs/chaves-api-tutorial.html"
)


# ── Utilidades puras ───────────────────────────────────────────────────────

def normalize_key(raw: str | None) -> str:
    """Limpa o que vem da área de transferência.

    Colar de um site costuma trazer espaço, quebra de linha e aspas. Nada
    disso faz parte da chave e só geraria um 401 confuso.
    """
    text = str(raw or "")
    for ch in ("\u00a0", "\u200b", "\ufeff"):
        text = text.replace(ch, "")
    return text.strip().strip('"').strip("'").strip()


def provider_ids() -> tuple[str, ...]:
    return ONBOARDING_ORDER


def get_provider(provider_id: str) -> dict[str, Any] | None:
    pid = (provider_id or "").strip().lower()
    return PROVIDERS.get(pid) or OTHER_PROVIDERS.get(pid)


def is_supported(provider_id: str) -> bool:
    return get_provider(provider_id) is not None


def detect_provider(key: str) -> str:
    """Descobre o provedor pelo prefixo da chave.

    Devolve ``""`` quando ambíguo (ex.: ``sk-`` pode ser OpenAI, DeepSeek ou
    OpenCode Go) — nesse caso o onboarding pede a escolha explícita.
    """
    k = normalize_key(key)
    if not k:
        return ""
    # OpenRouter antes de qualquer prefixo genérico de "sk-".
    if k.startswith("sk-or-"):
        return "openrouter"
    # Prefixo mais específico vence: "sk-ant-" (Anthropic) > "sk-" (OpenAI).
    scored: list[tuple[int, str]] = []
    for pid, prov in {**PROVIDERS, **OTHER_PROVIDERS}.items():
        if pid == "opencode_go":
            continue
        for prefix in (prov.get("prefixes") or ()):
            if k.startswith(prefix):
                scored.append((len(prefix), pid))
    if not scored:
        return ""
    best = max(length for length, _pid in scored)
    winners = {pid for length, pid in scored if length == best}
    # "sk-" puro é ambíguo (OpenAI, DeepSeek…): o usuário escolhe.
    return next(iter(winners)) if len(winners) == 1 else ""


def validate_key_format(provider_id: str, key: str) -> tuple[bool, str]:
    """Validação *de formato* (barata). A validação real é no provedor."""
    prov = get_provider(provider_id)
    if prov is None:
        return False, "Provedor não suportado."
    k = normalize_key(key)
    if not k:
        return False, "Cole a chave para continuar."
    if len(k) < 20:
        return False, "A chave parece incompleta (menos de 20 caracteres)."
    # v0.7.11-web9: prefixos são apenas heurística de reconhecimento.
    # Provedores emitem chaves com formatos variados (o Google, por exemplo,
    # não começa necessariamente com "AIza"); a validação real é feita pelo
    # próprio provedor na primeira chamada. Não bloqueamos pelo prefixo.
    return True, ""


def mask_key(key: str) -> str:
    """``sk-or-…7f2a`` — nunca devolve a chave inteira."""
    k = normalize_key(key)
    if not k:
        return ""
    if len(k) <= 12:
        return k[:3] + "…"
    return f"{k[:6]}…{k[-4:]}"


#: v0.7.11-web46: flag persistente "usuário optou por não adicionar chave".
#: Usa prefixo ``_env_`` para NÃO ser contado como chave de provedor por
#: :func:`store_keys` / :func:`has_any_key` (metadados são ignorados).
SKIP_KEY_META = "_env_skip_key"


def skip_key_selected(store: Mapping[str, Any] | None) -> bool:
    """True se o usuário escolheu "não adicionar chave" (decisão persistida)."""
    try:
        return str((store or {}).get(SKIP_KEY_META, "") or "").strip() in ("1", "true", "yes")
    except Exception:  # pragma: no cover
        return False


def store_keys(store: Mapping[str, Any] | None) -> dict[str, str]:
    """Remove metadados ``_env_*`` e entradas vazias do store."""
    out: dict[str, str] = {}
    for k, v in dict(store or {}).items():
        if str(k).startswith("_env_"):
            continue
        if isinstance(v, str) and v.strip():
            out[str(k)] = v
    return out


def has_any_key(
    store: Mapping[str, Any] | None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """True se existe **qualquer** chave utilizável (store ou ambiente)."""
    if store_keys(store):
        return True
    env = env or {}
    for prov in {**PROVIDERS, **OTHER_PROVIDERS}.values():
        if str(env.get(prov["env"], "") or "").strip():
            return True
    # Chaves de provedores fora do onboarding também contam.
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        if str(env.get(var, "") or "").strip():
            return True
    return False


def needs_onboarding(
    store: Mapping[str, Any] | None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """A tela aparece sempre que **não há chave** — inclusive para quem já usa.

    Não usamos flag de "já viu": a condição é objetiva. Assim o usuário antigo
    que perdeu a chave (trocou de conta Google, apagou o store) volta a ver o
    guia em vez de cair num terminal sem provedor.
    """
    if str(os.environ.get("UFVAI_SKIP_ONBOARDING", "") or "").strip() in ("1", "true", "yes"):
        return False
    # v0.7.11-web46: quem escolheu "não adicionar chave" não volta a ver a tela
    # a cada boot; a decisão fica persistida no store (e pode ser revertida
    # depois em 🔌 Provedores, quando o usuário adicionar uma chave).
    if skip_key_selected(store):
        return False
    return not has_any_key(store, env)


def google_key_present(env: Mapping[str, str] | None = None) -> bool:
    env = env or {}
    return bool(
        str(env.get(PROVIDERS["google"]["env"], "") or "").strip()
        or str(env.get("GEMINI_API_KEY", "") or "").strip()
    )


def google_model() -> str:
    """Modelo padrão do Google (respeita ``UFVAI_GOOGLE_MODEL``)."""
    override = str(os.environ.get("UFVAI_GOOGLE_MODEL", "") or "").strip()
    if override:
        return override if "/" in override else f"google/{override}"
    return GOOGLE_DEFAULT_MODEL


def google_variant() -> str:
    """Variante (esforço) do modelo Google. Padrão: ``high``."""
    override = str(os.environ.get("UFVAI_GOOGLE_VARIANT", "") or "").strip()
    return override if override else GOOGLE_DEFAULT_VARIANT


def google_model_selector(variant: str | None = None) -> str:
    """``google/modelo#high`` — referência com variante (agente/comando)."""
    base = google_model().split("#", 1)[0]
    var = google_variant() if variant is None else str(variant or "").strip()
    return f"{base}#{var}" if var else base


def google_model_from_catalog(lines: Iterable[str]) -> str:
    """Escolhe o primeiro modelo do Google disponível no catálogo do motor.

    Recebe a saída de ``opencode models`` (uma linha por modelo). Se nenhum
    candidato aparecer — catálogo vazio, sem rede ou nome novo — devolve o
    padrão configurado. Nunca inventa um identificador: só devolve algo que
    esteja na lista ou o padrão declarado.
    """
    available = {str(l or "").strip() for l in lines if str(l or "").strip()}
    for candidate in (google_model(), *GOOGLE_MODEL_FALLBACKS):
        if candidate in available:
            return candidate
    return google_model()


def default_model_for(provider_id: str, catalog: Iterable[str] | None = None) -> str:
    """Modelo a gravar como padrão ao conectar o provedor (``""`` = não mexer)."""
    prov = get_provider(provider_id)
    if prov is None:
        return ""
    if provider_id == "google":
        return google_model_from_catalog(catalog or ())
    return str(prov.get("model") or "")


def merge_model(
    existing: Mapping[str, Any] | None,
    model_id: str,
    variant: str = "",
    agent: str = "UFVAI",
) -> dict[str, Any]:
    """Copia a configuração e define o modelo — preserva todo o resto.

    v0.7.10: o ``model`` raiz fica SEM variante (limite do motor V2) e a
    variante (ex.: ``high``) é gravada no modelo do agente ``UFVAI``, que é
    quem aparece no seletor da TUI ("… · high").
    """
    mid = str(model_id or "").strip()
    if not mid:
        raise ValueError("model_id vazio")
    base, _, inline = mid.partition("#")
    var = str(variant or inline or "").strip()
    merged = dict(existing or {})
    merged["model"] = base
    if var and agent:
        agents = dict(merged.get("agents") or {})
        entry = dict(agents.get(agent) or {})
        entry["model"] = f"{base}#{var}"
        agents[agent] = entry
        merged["agents"] = agents
    return merged


def providers_public() -> list[dict[str, Any]]:
    """Lista para a UI (sem segredo, sem função)."""
    out: list[dict[str, Any]] = []
    for pid in ONBOARDING_ORDER:
        prov = PROVIDERS[pid]
        out.append({
            "id": pid,
            "label": prov["label"],
            "env": prov["env"],
            "url": prov["url"],
            "url_label": prov["url_label"],
            "paid": bool(prov["paid"]),
            "recommended": bool(prov["recommended"]),
            "tagline": prov["tagline"],
            "model": default_model_for(pid),
        })
    for pid, prov in OTHER_PROVIDERS.items():
        out.append({
            "id": pid,
            "label": prov["label"],
            "env": prov["env"],
            "url": prov["url"],
            "url_label": prov["url_label"],
            "paid": bool(prov["paid"]),
            "recommended": False,
            "tagline": prov["tagline"],
            "model": "",
            "other": True,
        })
    return out


def _free_models_from_cli() -> list[dict[str, str]]:
    """Lista os gratuitos via `opencode models` — funciona SEM sessão do motor.

    Usado no onboarding de novo usuário, quando o gateway HTTP do motor ainda
    não está no ar e :func:`webapi.catalog` falharia.
    """
    try:
        import shutil
        import subprocess

        from . import free_models as _fm

        binary = shutil.which("opencode") or str(
            Path.home() / ".opencode" / "bin" / "opencode"
        )
        if not binary or not os.path.isfile(binary):
            return []
        result = subprocess.run(
            [binary, "models"], capture_output=True, text=True, timeout=25
        )
        return _fm.filter_free_models((result.stdout or "").splitlines())
    except Exception:  # pragma: no cover — best-effort
        return []


def free_models_available() -> dict[str, Any]:
    """Modelos **gratuitos** do catálogo do motor, inclusive para novo usuário.

    Primeiro tenta o catálogo HTTP do motor; se ele ainda não subiu (caso típico
    de quem nunca abriu uma sessão), cai para `opencode models` via CLI e
    devolve também a LISTA de modelos, para a tela mostrar quais são.
    """
    try:
        from .webapi import catalog  # type: ignore

        data = catalog() or {}
        catalog_models = data.get("models") or []
        free = [m for m in catalog_models if (m.get("cost") or {}).get("free")]
        if free:
            items = [
                {"id": str(m.get("modelID") or m.get("id") or ""),
                 "provider": str(m.get("providerID") or "")}
                for m in free
            ]
            items = [m for m in items if m["id"] and m["provider"]]
            return {
                "known": True,
                "count": len([m for m in free if m.get("available")]) or len(items),
                "total_free": len(free),
                "providers": sorted({m["provider"] for m in items}),
                "models": items,
                "source": "catalog",
            }
    except Exception:  # pragma: no cover — motor fora do ar
        pass

    items = _free_models_from_cli()
    if items:
        return {
            "known": True,
            "count": len(items),
            "total_free": len(items),
            "providers": sorted({m["provider"] for m in items}),
            "models": items,
            "source": "cli",
        }
    return {"known": False, "count": 0, "total_free": 0, "providers": [], "models": []}


def onboarding_state(
    store: Mapping[str, Any] | None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Payload do ``GET /api/onboarding``."""
    return {
        "needs": needs_onboarding(store, env),
        "has_key": has_any_key(store, env),
        "skip_key": skip_key_selected(store),
        "free_models": free_models_available(),
        "google_model": google_model(),
        "providers": providers_public(),
        "docs": CHAVES_DOC_URL,
        "guide": GUIDE_DOC_URL,
    }
