"""Testes do UFVAI Retry (v0.7.10) — plugin de retry para cota/429."""

from __future__ import annotations

import json
import pathlib

from pesquisai import opencode_config as oc
from pesquisai import retry_plugin as rp


def test_plugin_fonte_tem_o_hook_e_a_janela_de_62s():
    src = pathlib.Path(rp.PLUGIN_SRC_DIR)
    js = (src / "index.js").read_text(encoding="utf-8")
    assert 'ctx.session.hook("retry"' in js
    assert "429" in js and "503" in js
    assert "62_000" in js
    assert "switchModel" in js and "switchAfter" in js
    # v0.7.13 (sem bump): a cadeia padrão é Big Pickle → Gemini Flash-Lite.
    assert "opencode/big-pickle" in js
    assert "google/gemini-flash-lite-latest" in js
    assert "ufvai-model-chain.json" in js
    assert (src / "package.json").is_file()
    assert json.loads((src / "package.json").read_text(encoding="utf-8"))["type"] == "module"


def test_install_copia_e_registra_sem_duplicar(tmp_path):
    cfg = tmp_path / "opencode.json"
    cfg.write_text(json.dumps({"model": "x", "plugins": ["/a"]}), encoding="utf-8")
    dest = tmp_path / "plugins" / "ufvai-retry"

    first = rp.ensure_retry_plugin(cfg_path=str(cfg), dest=str(dest))
    assert first["ok"] is True
    assert (dest / "index.js").is_file()

    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["plugins"] == ["/a", str(dest)]
    assert data["model"] == "x"  # preserva o resto

    second = rp.ensure_retry_plugin(cfg_path=str(cfg), dest=str(dest))
    assert second["written"] == []  # idempotente
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["plugins"].count(str(dest)) == 1


def test_merge_plugin_preserva_configuracao_do_usuario():
    cfg = {"plugins": ["/a"], "agents": {"UFVAI": {"model": "m"}}, "permissions": []}
    out = oc.merge_plugin(cfg, "/b")
    assert out["plugins"] == ["/a", "/b"]
    assert out["agents"] == cfg["agents"]
    assert out["permissions"] == cfg["permissions"]
    assert cfg["plugins"] == ["/a"]  # não muta


def test_config_ilegivel_nao_e_sobrescrito(tmp_path):
    cfg = tmp_path / "opencode.json"
    cfg.write_text("{ isto não é json", encoding="utf-8")
    before = cfg.read_text(encoding="utf-8")
    r = rp.ensure_retry_plugin(cfg_path=str(cfg), dest=str(tmp_path / "p"))
    assert r["ok"] is False
    assert cfg.read_text(encoding="utf-8") == before


def test_cadeia_de_fallback(tmp_path):
    """Executa o plugin de verdade no Node: cota espera, 5ª falha troca para o
    Big Pickle, falha dura troca na hora e a cadeia não volta para um modelo
    que já falhou na mesma sessão."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node indisponível")

    script = tmp_path / "t.mjs"
    plugin = pathlib.Path(rp.PLUGIN_SRC_DIR) / "index.js"
    chain_file = tmp_path / "chain.json"
    chain_file.write_text(
        json.dumps({"chain": ["opencode/big-pickle", "google/gemini-flash-lite-latest"]}),
        encoding="utf-8",
    )
    script.write_text(
        f"""
import plugin from {plugin.as_uri()!r};
let hook;
const calls = [];
const ctx = {{
  options: {{ chainFile: {chain_file.as_uri()!r}.replace("file://", "") }},
  session: {{
    hook: async (_name, cb) => {{ hook = cb; }},
    switchModel: async (arg) => {{ calls.push(arg); }},
  }},
  model: {{
    list: async () => ([
      {{ providerID: "opencode", id: "big-pickle", enabled: true, status: "active",
         cost: [{{ input: 0, output: 0 }}] }},
      {{ providerID: "opencode", id: "flint-v1.1-free", enabled: true, status: "active",
         cost: [{{ input: 0, output: 0 }}] }},
      {{ providerID: "opencode-go", id: "kimi-k3", enabled: true, status: "active",
         cost: [{{ input: 1, output: 2 }}] }},
    ]),
  }},
}};
await plugin.setup(ctx);
const base = {{
  sessionID: "s1",
  model: {{ providerID: "google", id: "gemini-flash-lite-latest" }},
  error: {{ status: 429, message: "quota exceeded" }},
}};
const a = {{ ...base, attempt: 2, decision: {{}} }};
await hook(a);
const b = {{ ...base, attempt: 5, decision: {{}} }};
await hook(b);
// logo depois da troca: espera no modelo novo (janela de 90 s)
const c = {{ ...base, attempt: 6, model: {{ providerID: "opencode", id: "big-pickle" }}, decision: {{}} }};
await hook(c);
const d = {{ ...base, attempt: 2, error: {{ status: 429, message: "Too many requests" }}, decision: {{}} }};
await hook(d);
const e = {{ ...base, attempt: 2, error: {{ status: 503, message: "Service overloaded" }}, decision: {{}} }};
await hook(e);
const f = {{ ...base, attempt: 2, error: {{ status: 503, message: "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later." }}, decision: {{}} }};
await hook(f);
// falha dura em outra sessão: troca imediata, sem esperar 5 tentativas
const g = {{ sessionID: "s2", model: {{ providerID: "opencode", id: "big-pickle" }},
            error: {{ status: 401, message: "Unauthorized" }}, attempt: 1, decision: {{ retry: false }} }};
await hook(g);
// o modelo que já falhou na s2 (big-pickle) não é escolhido de novo
const h = {{ sessionID: "s2", model: {{ providerID: "google", id: "gemini-flash-lite-latest" }},
            error: {{ status: 402, message: "insufficient credits" }}, attempt: 2, decision: {{}} }};
await hook(h);
console.log(JSON.stringify({{
  calls,
  a: a.decision, b: b.decision, c: c.decision, d: d.decision,
  e: e.decision, f: f.decision, g: g.decision, h: h.decision,
}}));
""",
        encoding="utf-8",
    )
    out = subprocess.run(
        [node, str(script)], capture_output=True, text=True, timeout=30, check=True
    )
    import json as _json

    data = _json.loads(out.stdout)
    assert data["a"]["retry"] is True and data["a"]["delay"] >= 5000   # espera, sem trocar
    assert data["calls"][0] == {"sessionID": "s1", "model": {"providerID": "opencode", "id": "big-pickle"}}
    assert data["b"]["retry"] is True and data["b"]["delay"] == 1500    # 5ª falha → fallback
    assert data["c"]["retry"] is True and data["c"]["delay"] >= 5000    # janela de 90 s: espera
    assert data["d"] == {}                                              # 429 genérico: motor decide
    assert data["e"] == {"retry": True, "delay": 5000}                  # overload: espera curta
    assert data["f"] == {"retry": True, "delay": 5000}                  # "high demand": 5 s
    assert data["g"] == {"retry": True, "delay": 1500}                  # falha dura: troca já
    assert data["calls"][1] == {"sessionID": "s2", "model": {"providerID": "google", "id": "gemini-flash-lite-latest"}}
    assert data["h"] == {"retry": True, "delay": 1500}                  # s2: big-pickle já falhou
    assert data["calls"][2]["model"] == {"providerID": "opencode", "id": "flint-v1.1-free"}
