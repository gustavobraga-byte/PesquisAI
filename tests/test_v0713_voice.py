"""Testes offline da v0.7.13 — anti-eco, acompanhamento e fila com confirmação.

Não exigem GPU, chave de API, rede ou serviços: apenas leitura de código e
`UFVAIBridge` com `webapi` falso em memória.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "ufvai_bridge_v0713", ROOT / "voice" / "bridge.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeWebAPI:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def engine(self):
        return ("127.0.0.1", 8002, "")

    def session(self, sid):
        return {"id": sid, "busy": True}

    def messages(self, sid, limit=200):
        return [{
            "role": "assistant",
            "text": "Acionei a skill ibge-br e estou cruzando os dados oficiais.",
            "tools": [{"name": "bash", "status": "running"}],
            "error": "",
        }]

    def pending_permissions(self, sid):
        return [{"id": "perm_1"}]

    def send_prompt(self, sid, text):
        self.sent.append((sid, text))
        return {"ok": True, "id": "msg_1"}


def test_versao_e_componentes_0713():
    import sys

    sys.path.insert(0, str(ROOT))
    from pesquisai import __version__ as v

    assert v.__version__ == "0.7.13"
    for key in ("voice_anti_echo", "voice_motor_monitor",
                "voice_enqueue_confirm", "drive_primary"):
        assert key in v.__components__, key
    assert v.__components__["voice_anti_echo"] == "0.7.13"


def test_agentes_tem_regra_7():
    alvos = [
        ROOT / "AGENTS.md",
        ROOT / "agents" / "UFVAI.md",
        ROOT / "agents" / "AGENTS.pt.md",
        ROOT / "agents" / "AGENTS.en.md",
        ROOT / "agents" / "AGENTS.es.md",
        ROOT / "agents" / "AGENTS.fr.md",
        ROOT / "agents" / "AGENTS.zh.md",
    ]
    marcadores = [
        "Drive é sempre primário",
        "Drive is always primary",
        "Drive es siempre primario",
        "Drive est toujours prioritaire",
        "Drive 始终为主",
    ]
    for p in alvos:
        texto = p.read_text(encoding="utf-8")
        assert sum(texto.count(m) for m in marcadores) == 1, p
        assert texto.count("v0.7.13") >= 1, p


def test_live_0713_tem_anti_eco_e_acompanhamento():
    live = (ROOT / "voice" / "live.py").read_text(encoding="utf-8")
    assert "MODO ACOMPANHAMENTO (v0.7.13)" in live
    assert "consultar_andamento" in live
    assert "enfileirar_ajuste" in live
    assert "_monitor_motor" in live
    assert "BLOQUEADO" in live
    assert "pode fechar esta janela" in live or "FECHAR A JANELA" in live.upper()
    assert "vou seguir te atualizando sobre o que está acontecendo no motor" in live
    assert "EXATAMENTE esta mensagem" in live

    html = (ROOT / "voice" / "static" / "live.html").read_text(encoding="utf-8")
    for marcador in ("ttsActive", "ttsTailUntil", "playingChunks",
                     "autoGainControl", "echoCancellation", "motor_update"):
        assert marcador in html, marcador
    assert "Date.now()+300" in html


def test_bridge_andamento_factual():
    bridge = _load_bridge()
    bridge.webapi = FakeWebAPI()
    info = bridge.UFVAIBridge().andamento("ses_teste")
    assert info["ok"] is True
    assert info["busy"] is True
    assert info["permissoes_pendentes"] == 1
    assert "bash" in info["ferramentas"]
    assert "trabalhando" in info["resumo"]
    assert "%" not in info["resumo"]


def test_bridge_enqueue_envia_para_o_motor():
    bridge = _load_bridge()
    falso = FakeWebAPI()
    bridge.webapi = falso
    res = bridge.UFVAIBridge().enqueue("Ajuste revisado pelo usuário", "ses_teste")
    assert res["ok"] is True
    assert falso.sent == [("ses_teste", "Ajuste revisado pelo usuário")]


def test_bridge_falha_fechado_sem_motor():
    bridge = _load_bridge()
    bridge.webapi = None
    b = bridge.UFVAIBridge()
    assert b.enqueue("x", "ses_teste")["ok"] is False
    assert b.andamento("ses_teste")["ok"] is False


def test_dispatch_nao_espera_e_nao_duplica_envio():
    bridge = _load_bridge()
    falso = FakeWebAPI()
    bridge.webapi = falso
    b = bridge.UFVAIBridge()
    res = b.dispatch("Comando aprovado", "ses_teste")
    assert res["ok"] is True
    assert res["sid"] == "ses_teste"
    # dispatch envia UMA vez e retorna sem polling.
    assert falso.sent == [("ses_teste", "Comando aprovado")]


def test_wait_result_nao_reenvia_o_prompt():
    class FakeConcluido(FakeWebAPI):
        def messages(self, sid, limit=200):
            return [
                {"id": "msg_1", "role": "user", "text": "Comando",
                 "created": 1000, "completed": 1000},
                {"id": "msg_2", "role": "assistant", "text": "Concluído",
                 "created": 2000, "completed": 2000, "tools": []},
            ]

        def session(self, sid):
            return {"id": sid, "busy": False}

    bridge = _load_bridge()
    falso = FakeConcluido()
    bridge.webapi = falso
    texto = bridge.UFVAIBridge().wait_result(
        "ses_teste", "msg_1", timeout=2, poll=0.01
    )
    assert texto == "Concluído"
    assert falso.sent == []  # nunca reenvia o prompt


def test_live_nao_bloqueia_no_despacho():
    live = (ROOT / "voice" / "live.py").read_text(encoding="utf-8")
    # O despacho é imediato; a espera acontece em segundo plano.
    assert "self.bridge.dispatch, comando" in live
    assert "self.bridge.wait_result" in live
    assert "self.bridge.ask" not in live
    assert "_coletar_resultado" in live
    assert "fila do assistente UFVAI" in live


def test_build_deb_inclui_voice():
    src = (ROOT / "build-deb.sh").read_text(encoding="utf-8")
    assert "pesquisai voice agents i18n" in src


def test_changelog_tem_0713():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.7.13]" in changelog
