"""Testes da política de modelo padrão + cadeia de fallback (v0.7.13, sem bump).

Cobre a regra do autor: sem preferência explícita, o padrão é o Big Pickle,
com fallback para o Gemini Flash-Lite e depois os gratuitos disponíveis; a
sequência escolhida pelo usuário (Ajustes → Modelo) é respeitada e gravada
no prefs.json do Drive.
"""

from __future__ import annotations

import json

import pytest

from pesquisai import model_policy as mp

CATALOG = [
    "google/gemini-3.5-flash",
    "openai/gpt-4o",
    "opencode/big-pickle",
    "google/gemini-flash-lite-latest",
    "opencode/flint-v1.1-free",
    "opencode-go/kimi-k3",
    "openrouter/free",
]


def test_cadeia_automatica_comeca_big_pickle_e_flash_lite():
    chain = mp.auto_chain(CATALOG)
    assert chain[0] == "opencode/big-pickle"
    assert chain[1] == "google/gemini-flash-lite-latest"


def test_cadeia_automatica_so_tem_gratuitos_do_catalogo():
    chain = mp.auto_chain(CATALOG)
    assert "openai/gpt-4o" not in chain          # pago, fora do catálogo free
    assert "opencode-go/kimi-k3" not in chain    # assinatura, não é -free
    assert "opencode/flint-v1.1-free" in chain
    assert "openrouter/free" in chain
    assert len(chain) == len(set(chain))         # sem duplicados
    assert len(chain) <= mp.MAX_CHAIN


def test_cadeia_automatica_sem_catalogo_devolve_a_cabeca():
    assert mp.auto_chain([]) == list(mp.AUTO_HEAD)
    assert mp.auto_chain(None) == list(mp.AUTO_HEAD)


def test_resolve_auto_usa_big_pickle_quando_disponivel():
    resolved = mp.resolve({"mode": "auto"}, CATALOG)
    assert resolved["mode"] == "auto"
    assert resolved["default"] == "opencode/big-pickle"
    assert resolved["effective"] == "opencode/big-pickle"
    assert resolved["missing"] == []


def test_resolve_do_usuario_marca_ausente_e_usa_o_primeiro_disponivel():
    policy = {
        "mode": "user",
        "default": "google/modelo-que-sumiu",
        "chain": ["google/modelo-que-sumiu", "opencode/big-pickle"],
    }
    resolved = mp.resolve(policy, CATALOG)
    assert resolved["mode"] == "user"
    assert resolved["missing"] == ["google/modelo-que-sumiu"]
    assert resolved["effective"] == "opencode/big-pickle"
    # a ordem do usuário não é reordenada
    assert resolved["chain"][0] == "google/modelo-que-sumiu"


def test_validate_user_coloca_o_padrao_no_topo_e_deduplica():
    out = mp.validate_policy(
        "user", "google/gemini-flash-lite-latest",
        ["opencode/big-pickle", "google/gemini-flash-lite-latest"],
        CATALOG,
    )
    assert out["chain"] == [
        "google/gemini-flash-lite-latest", "opencode/big-pickle",
    ]
    assert out["default"] == "google/gemini-flash-lite-latest"


def test_validate_recusa_vazio_e_modelo_fora_do_catalogo():
    with pytest.raises(ValueError):
        mp.validate_policy("user", "", [], CATALOG)
    with pytest.raises(ValueError):
        mp.validate_policy("user", "x/modelo-inexistente", [], CATALOG)
    with pytest.raises(ValueError):
        mp.validate_policy(
            "user", "opencode/big-pickle", ["openai/gpt-999"], CATALOG
        )


def test_validate_respeita_o_limite_da_cadeia():
    catalog = [f"opencode/m{i}-free" for i in range(mp.MAX_CHAIN + 3)]
    with pytest.raises(ValueError, match="no máximo"):
        mp.validate_policy("user", catalog[0], catalog[1:], catalog)


def test_set_policy_preserva_o_prefs_e_grava_a_escolha(tmp_path):
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps({"lang": "pt_BR"}), encoding="utf-8")
    resolved = mp.set_policy(
        "user", "google/gemini-flash-lite-latest",
        ["google/gemini-flash-lite-latest", "opencode/big-pickle"],
        CATALOG, path=str(prefs),
    )
    assert resolved["effective"] == "google/gemini-flash-lite-latest"
    saved = json.loads(prefs.read_text(encoding="utf-8"))
    assert saved["lang"] == "pt_BR"  # idioma intacto
    assert saved["model_policy"]["mode"] == "user"
    assert saved["model_policy"]["chain"][0] == "google/gemini-flash-lite-latest"


def test_remember_choice_vira_preferencia_sem_perder_a_cadeia(tmp_path):
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps({"lang": "pt_BR"}), encoding="utf-8")
    resolved = mp.remember_choice(
        {"providerID": "opencode", "id": "flint-v1.1-free"}, CATALOG, path=str(prefs),
    )
    assert resolved["mode"] == "user"
    assert resolved["chain"][0] == "opencode/flint-v1.1-free"
    assert "opencode/big-pickle" in resolved["chain"]
    assert resolved["effective"] == "opencode/flint-v1.1-free"


def test_apply_to_engine_grava_raiz_e_agente_com_variante(tmp_path, monkeypatch):
    cfg = tmp_path / "opencode.json"
    cfg.write_text(json.dumps({
        "default_agent": "UFVAI",
        "agents": {"UFVAI": {"model": "google/antigo#low"}},
    }), encoding="utf-8")
    chain_file = tmp_path / "ufvai-model-chain.json"
    monkeypatch.setenv(mp.CHAIN_FILE_ENV, str(chain_file))

    selector = mp.apply_to_engine(
        {"mode": "auto", "default": "google/gemini-flash-lite-latest",
         "chain": ["google/gemini-flash-lite-latest"], "effective": "google/gemini-flash-lite-latest"},
        cfg_path=str(cfg),
    )
    assert selector == "google/gemini-flash-lite-latest#high"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["model"] == "google/gemini-flash-lite-latest"  # raiz sem variante
    assert data["agents"]["UFVAI"]["model"] == "google/gemini-flash-lite-latest#high"
    assert data["default_agent"] == "UFVAI"
    chain = json.loads(chain_file.read_text(encoding="utf-8"))
    assert chain["chain"] == ["google/gemini-flash-lite-latest"]
    assert chain["effective"] == "google/gemini-flash-lite-latest"


def test_api_post_auto_e_user(monkeypatch, tmp_path):
    prefs = tmp_path / "prefs.json"
    monkeypatch.setattr(mp, "catalog_ids", lambda: CATALOG)
    monkeypatch.setattr(mp, "prefs_path", lambda: str(prefs))
    monkeypatch.setattr(mp, "apply_to_engine", lambda *a, **k: "opencode/big-pickle")

    auto = mp.api_post({"mode": "auto"})
    assert auto["mode"] == "auto"
    assert auto["chain"][0] == "opencode/big-pickle"

    user = mp.api_post({
        "mode": "user", "default": "opencode/flint-v1.1-free",
        "chain": ["opencode/flint-v1.1-free", "opencode/big-pickle"],
    })
    assert user["mode"] == "user"
    assert user["default"] == "opencode/flint-v1.1-free"
    assert user["effective"] == "opencode/flint-v1.1-free"
    by_id = {row["id"]: row for row in user["candidates"]}
    assert by_id["opencode/flint-v1.1-free"]["inChain"] is True


def test_scripts_de_servidor_expoem_as_rotas():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for name in ("pesquisai/webui_server.py", "gateway_webui_server.py"):
        src = (root / name).read_text(encoding="utf-8")
        assert 'resource == "model-policy"' in src, name
        assert "remember_choice" in src, name


def test_boot_aplica_a_politica_e_legado_e_opt_in():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    launch = (root / "pesquisai" / "launch_app.py").read_text(encoding="utf-8")
    assert "def _apply_model_policy" in launch
    assert "_apply_model_policy(" in launch
    # o comportamento antigo (Google vira padrão) só com o opt-in explícito
    assert "UFVAI_GOOGLE_MODEL_LOCK" in launch
    run_fast = (root / "pesquisai" / "run_fast.py").read_text(encoding="utf-8")
    assert "model_policy" in run_fast
    assert "apply_to_engine" in run_fast
