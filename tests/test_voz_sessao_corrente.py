"""Testes puros da reutilização de sessão 'Assistente de voz (...)'.

Sem rede, sem GPU, sem serviços e sem testes que encerrem o Colab: apenas
`UFVAIBridge` com `webapi` falso em memória e leitura estática de live.py.
"""
from __future__ import annotations

import importlib.util
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "ufvai_bridge_sessao_corrente", ROOT / "voice" / "bridge.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeWebAPI:
    """Somente o contrato usado por UFVAIBridge.verificar_sessao_voz."""

    def __init__(self, sessoes=None, ativas=None):
        self.sessoes = list(sessoes or [])
        self.ativas = dict(ativas or {})
        self.criadas: list[dict] = []
        self.mensagens: list[dict] = []

    def engine(self):
        return ("127.0.0.1", 8002, "")

    def sessions(self):
        return list(self.sessoes)

    def active_sessions(self):
        return dict(self.ativas)

    def messages(self, sid, limit=200):
        return list(self.mensagens[:limit])

    def session(self, sid):
        for row in self.sessoes:
            if row.get("id") == sid:
                return row
        return None

    def create_session(self, title=None, agent=None, **kwargs):
        row = {
            "id": f"ses_nova_{len(self.criadas) + 1}",
            "title": str(title or ""),
            "agent": str(agent or ""),
        }
        self.criadas.append(row)
        self.sessoes.insert(0, row)
        return row


def _sessao(sid, titulo, updated, busy=0):
    return {"id": sid, "title": titulo, "updated": updated, "busy": busy}


def test_titulo_tem_data_e_hora_entre_parenteses():
    mod = _load_bridge()
    titulo = mod.titulo_sessao_voz(datetime(2026, 12, 7, 19, 35, 2))
    assert titulo == "Assistente de voz (07/12/2026 19:35:02)"
    assert re.fullmatch(r"Assistente de voz \(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\)", titulo)


def test_reconhece_titulo_novo_e_antigo_sem_diferir_maiusculas():
    mod = _load_bridge()
    assert mod.eh_titulo_sessao_voz("Assistente de voz (07/12/2026 19:35:02)")
    assert mod.eh_titulo_sessao_voz("Assistente de Voz (LFM3-Omni)")
    assert not mod.eh_titulo_sessao_voz("Terminal PesquisAI (UFVAI)")
    assert not mod.eh_titulo_sessao_voz("Assistente de voz sem parenteses")


def test_verifica_sessao_corrente_ativa_e_mais_recente():
    mod = _load_bridge()
    antiga = _sessao("ses_antiga", "Assistente de Voz (LFM3-Omni)", 100, 999)
    nova = _sessao("ses_nova", "Assistente de voz (08/12/2026 08:00:00)", 200)
    terminal = _sessao("ses_terminal", "Terminal PesquisAI (UFVAI)", 300)
    falso = FakeWebAPI([antiga, nova, terminal], {"ses_nova": {"type": "running"}})
    mod.webapi = falso
    info = mod.UFVAIBridge().verificar_sessao_voz()
    assert info["ok"] is True
    assert info["encontrada"] is True
    assert info["ativa"] is True
    assert info["sid"] == "ses_nova"
    assert "08/12/2026 08:00:00" in info["resumo"]


def test_verifica_ativa_por_busy_quando_fora_do_map_de_ativas():
    mod = _load_bridge()
    falso = FakeWebAPI(
        [_sessao("ses_voz", "Assistente de voz (07/12/2026 19:00:00)", 10, 12345)],
        {},
    )
    mod.webapi = falso
    info = mod.UFVAIBridge().verificar_sessao_voz()
    assert info["ativa"] is True
    assert info["busy"] == 12345


def test_verifica_sem_sessao_nao_inventa():
    mod = _load_bridge()
    mod.webapi = FakeWebAPI([_sessao("ses_t", "Terminal PesquisAI (UFVAI)", 1)])
    info = mod.UFVAIBridge().verificar_sessao_voz()
    assert info["ok"] is True
    assert info["encontrada"] is False
    assert info["sid"] == ""
    assert "Nenhuma sessão" in info["resumo"]


def test_verifica_falha_fechada_sem_motor():
    mod = _load_bridge()
    mod.webapi = None
    info = mod.UFVAIBridge().verificar_sessao_voz()
    assert info["ok"] is False
    assert info["encontrada"] is False


def test_monitorar_reaproveita_sid_sem_criar_outra():
    mod = _load_bridge()
    falso = FakeWebAPI([_sessao("ses_antiga", "Assistente de Voz (LFM3-Omni)", 10)])
    mod.webapi = falso
    bridge = mod.UFVAIBridge()
    res = bridge.monitorar_sessao("ses_antiga")
    assert res["ok"] is True
    assert res["acao"] == "monitorar"
    assert bridge.session_id == "ses_antiga"
    assert falso.criadas == []


def test_nova_sessao_tem_data_e_hora_e_troca_o_sid():
    mod = _load_bridge()
    falso = FakeWebAPI([_sessao("ses_antiga", "Assistente de Voz (LFM3-Omni)", 10)])
    mod.webapi = falso
    bridge = mod.UFVAIBridge()
    bridge.session_id = "ses_antiga"
    res = bridge.criar_sessao_voz()
    assert res["ok"] is True
    assert res["acao"] == "nova"
    assert bridge.session_id != "ses_antiga"
    assert re.fullmatch(
        r"Assistente de voz \(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\)",
        str(res["titulo"]),
    )


def test_resumo_le_resultados_registrados_sem_inventar():
    mod = _load_bridge()
    falso = FakeWebAPI(
        [_sessao("ses_voz", "Assistente de voz (07/12/2026 19:00:00)", 10)]
    )
    falso.mensagens = [
        {"role": "user", "text": "Monte um artigo sobre café em MG", "tools": []},
        {"role": "assistant", "text": "Dados PAM/IBGE de MG (2016-2025) obtidos.",
         "tools": [{"name": "shell", "status": "completed"}]},
        {"role": "assistant", "text": "",
         "tools": [{"name": "websearch", "status": "error"}],
         "error": "fonte indisponível"},
    ]
    mod.webapi = falso
    info = mod.UFVAIBridge().resumir_sessao("ses_voz")
    assert info["ok"] is True
    assert "Resultados até o momento" in info["resumo"]
    assert "Dados PAM/IBGE" in info["ultimo_trecho"]
    assert "shell (completed)" in info["resumo"]
    assert "1 erro(s) registrado(s)" in info["resumo"]


def test_resumo_sem_texto_diz_que_nao_ha_resultados():
    mod = _load_bridge()
    falso = FakeWebAPI()
    falso.mensagens = [{"role": "assistant", "text": "", "tools": []}]
    mod.webapi = falso
    info = mod.UFVAIBridge().resumir_sessao("ses_qualquer")
    assert info["ok"] is True
    assert "ainda não há resposta com texto" in info["resumo"]


def test_resumo_falha_fechada_sem_sid_ou_motor():
    mod = _load_bridge()
    mod.webapi = FakeWebAPI()
    bridge = mod.UFVAIBridge()
    assert bridge.resumir_sessao("")["ok"] is False
    mod.webapi = None
    assert bridge.resumir_sessao("ses_qualquer")["ok"] is False


def test_live_tem_pergunta_por_voz_e_ferramentas():
    live = (ROOT / "voice" / "live.py").read_text(encoding="utf-8")
    for marcador in (
        "VERIFICAR_SESSAO_VOZ_TOOL", "ESCOLHER_SESSAO_VOZ_TOOL",
        "_verificar_sessao_inicial", "escolher_sessao_voz",
        "MONITORAR a sessão corrente", "INICIAR UMA NOVA sessão",
        "sessao_voz_escolhida", "_garantir_monitor(session)",
        "resumir_sessao", "sessao_resumo", "DADOS REAIS DA SESSÃO",
        "OFERECER",
    ):
        assert marcador in live, marcador
    ponte = (ROOT / "voice" / "bridge.py").read_text(encoding="utf-8")
    assert "ainda não há resposta com texto registrada" in ponte
    html = (ROOT / "voice" / "static" / "live.html").read_text(encoding="utf-8")
    assert "sessao_voz_escolhida" in html
    assert "m.type==='sessao_resumo'" in html
