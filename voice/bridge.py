"""Ponte entre o assistente de voz e o motor UFVAI (OpenCode).

Permite que o assistente de voz delegue perguntas científicas/complexas
para o UFVAI, criando sessões e recuperando respostas reais.
"""
from __future__ import annotations

import sys
import time
import logging
from pathlib import Path

logger = logging.getLogger("lfm3-voz")

# Tenta localizar o pacote pesquisai no projeto UFVAI
ROOT = Path(__file__).resolve().parents[2]
UFVAI_SRC = ROOT / "UFVAI-v0.7.11-web46"
if UFVAI_SRC.exists() and str(UFVAI_SRC) not in sys.path:
    sys.path.insert(0, str(UFVAI_SRC))

try:
    from pesquisai import webapi
except ImportError:
    webapi = None
    logger.warning("Módulo pesquisai.webapi não encontrado. A ponte com o UFVAI estará indisponível.")


class UFVAIBridge:
    def __init__(self):
        self.session_id = None

    def available(self) -> bool:
        if not webapi:
            return False
        host, port, _ = webapi.engine()
        return bool(port)

    def ensure_session(self, sid: str | None = None) -> str | None:
        if not self.available():
            return None
        if sid:
            self.session_id = sid
            return sid
        if self.session_id:
            sess = webapi.session(self.session_id)
            if sess:
                return self.session_id
        
        # Cria nova sessão dedicada à voz
        sess = webapi.create_session(title="Assistente de Voz (LFM3-Omni)", agent="UFVAI")
        if sess:
            self.session_id = sess["id"]
            return self.session_id
        return None

    def list_models(self, limit: int = 24) -> list[dict]:
        """Modelos disponíveis no UFVAI (gratuitos primeiro) para a voz escolher."""
        if not self.available():
            return []
        try:
            data = webapi.catalog() if hasattr(webapi, "catalog") else None
            rows = (data or {}).get("models") if isinstance(data, dict) else None
            if not rows:
                import urllib.request, json
                req = urllib.request.Request("http://127.0.0.1:8002/api/ufvai/models")
                with urllib.request.urlopen(req, timeout=10) as r:
                    rows = json.load(r).get("models", [])
            free = [m for m in rows if (m.get("cost") or {}).get("free")]
            paid = [m for m in rows if not (m.get("cost") or {}).get("free")]
            picked = (free + paid)[:limit]
            return [
                {
                    "id": m.get("id"),
                    "providerID": m.get("providerID"),
                    "name": m.get("name") or m.get("id"),
                    "free": bool((m.get("cost") or {}).get("free")),
                    "context": m.get("context"),
                }
                for m in picked
            ]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao listar modelos: %s", exc)
            return []

    def set_model(self, model: dict, sid: str | None = None) -> bool:
        """Troca o modelo da sessão antes de executar o comando."""
        sid = self.ensure_session(sid)
        if not sid or not model.get("id") or not model.get("providerID"):
            return False
        try:
            res = webapi.set_model(sid, model)
            if res.get("ok"):
                logger.info("Modelo da sessão alterado para %s/%s", model["providerID"], model["id"])
                return True
            logger.warning("Falha ao trocar modelo: %s", res.get("error"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Erro ao trocar modelo: %s", exc)
        return False

    def dispatch(self, prompt: str, sid: str | None = None,
                 model: dict | None = None) -> dict:
        """Envia o prompt e RETORNA IMEDIATAMENTE (v0.7.13, sem bump).

        Diferente de :meth:`ask`, não espera a resposta do motor. É o que
        permite ao assistente de voz continuar falando e acompanhando a
        sessão em vez de congelar a conversa por até 180 s.

        Se a sessão estiver ocupada, o próprio motor enfileira o prompt no
        inbox do assistente (``session.inbox.enqueued``); não interrompemos
        nada.
        """
        if not self.available():
            return {"ok": False, "erro": "Motor UFVAI não acessível."}
        sid = self.ensure_session(sid)
        if not sid:
            return {"ok": False, "erro": "Não foi possível abrir a sessão do motor."}
        if model:
            self.set_model(model, sid)
        try:
            res = webapi.send_prompt(sid, prompt)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao despachar prompt: %s", exc)
            return {"ok": False, "sid": sid, "erro": f"Falha ao enviar: {exc}"}
        if not res.get("ok"):
            return {
                "ok": False,
                "sid": sid,
                "erro": str(res.get("error") or "erro desconhecido"),
            }
        logger.info("Prompt despachado para a sessão %s (msg %s).",
                    sid, res.get("id") or "?")
        return {"ok": True, "sid": sid, "msg_id": str(res.get("id") or "")}

    def wait_result(self, sid: str, prompt_id: str = "",
                    timeout: int = 180, poll: float = 2.0,
                    desde: float = 0.0) -> str:
        """Aguarda a resposta do motor SEM reenviar o prompt.

        Usado em segundo plano depois de :meth:`dispatch`. Nunca duplica o
        envio. Devolve o texto final ou ``""`` se o tempo acabar (quem chama
        decide como avisar, sem inventar resultado).
        """
        if not sid:
            return "Sessão do UFVAI indisponível."
        start = time.time()
        while time.time() - start < timeout:
            time.sleep(poll)
            try:
                msgs = webapi.messages(sid)
                sess = webapi.session(sid)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Falha ao acompanhar a resposta: %s", exc)
                continue
            inicio = None
            if prompt_id:
                for i, m in enumerate(msgs):
                    if m.get("id") == prompt_id:
                        inicio = i + 1
                        break
            if inicio is None and desde:
                # Ainda não há o id (prompt na fila do assistente): usa o
                # instante do despacho para não confundir com resposta antiga.
                novas = [
                    m for m in msgs
                    if int(m.get("created") or 0) >= int(desde * 1000)
                ]
            else:
                novas = msgs[inicio or 0:]
            for m in reversed(novas):
                if m.get("role") == "assistant" and m.get("completed"):
                    return str(m.get("text") or "")
            if sess and not sess.get("busy") and novas:
                ultima = novas[-1]
                if ultima.get("role") == "assistant":
                    return str(ultima.get("text") or "")
        return ""

    def ask(self, prompt: str, sid: str | None = None, model: dict | None = None,
            timeout: int = 180) -> str:
        """Envia e espera a resposta (bloqueante — use só fora do loop ao vivo)."""
        envio = self.dispatch(prompt, sid, model)
        if not envio.get("ok"):
            return f"Erro ao enviar para o UFVAI: {envio.get('erro')}"
        texto = self.wait_result(
            envio["sid"], envio.get("msg_id", ""), timeout=timeout
        )
        return texto or "O UFVAI demorou muito para responder. Verifique a interface principal."


    def andamento(self, sid: str | None = None) -> dict:
        """Resumo FACTUAL do estado da sessão do motor (v0.7.13 item 2).

        Nunca inventa: devolve apenas o que `webapi.session`,
        `webapi.messages` e `webapi.pending_permissions` retornaram.
        """
        sid = sid or self.session_id
        if not sid or not self.available():
            return {"ok": False,
                    "resumo": "Não foi possível consultar o motor UFVAI agora."}
        try:
            sess = webapi.session(sid) or {}
            msgs = webapi.messages(sid, limit=12)
            perms = webapi.pending_permissions(sid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao consultar andamento: %s", exc)
            return {"ok": False,
                    "resumo": "Não foi possível consultar o motor UFVAI agora."}
        busy = sess.get("busy")
        ultima = msgs[-1] if msgs else {}
        ferramentas: list[str] = []
        for m in reversed(msgs[-4:]):
            for t in (m.get("tools") or []):
                if t.get("status") == "running" and t.get("name"):
                    ferramentas.append(str(t["name"]))
        ferramentas = list(dict.fromkeys(ferramentas))[:3]
        trecho = " ".join(str(ultima.get("text") or "").split())[:180]
        partes = []
        if busy is True:
            partes.append("o motor está trabalhando")
        elif busy is False:
            partes.append("o motor está ocioso")
        if ferramentas:
            partes.append("ferramentas em execução: " + ", ".join(ferramentas))
        if perms:
            partes.append(f"{len(perms)} pedido(s) de permissão aguardando sua decisão")
        if trecho:
            partes.append("última mensagem do agente: " + trecho)
        if ultima.get("error"):
            partes.append("há um erro reportado: " + str(ultima["error"])[:120])
        if not partes:
            partes.append("sem novidades na sessão")
        return {
            "ok": True,
            "sid": sid,
            "busy": busy,
            "total_mensagens": len(msgs),
            "ferramentas": ferramentas,
            "permissoes_pendentes": len(perms),
            "ultima_trecho": trecho,
            "resumo": "UFVAI: " + "; ".join(partes) + ".",
        }

    def enqueue(self, comando: str, sid: str | None = None) -> dict:
        """Insere o prompt revisado na fila do assistente UFVAI.

        Não mantemos fila paralela: ``webapi.send_prompt`` entrega o prompt
        à sessão; se o assistente estiver trabalhando, o próprio motor o
        guarda no inbox da sessão (``session.inbox.enqueued``) e o executa no
        fim do turno, sem interromper o que já está em andamento.
        """
        # Falha fechada (v0.7.13): sem motor acessível NAO envia nada,
        # mesmo que um sid tenha sido passado. Encontrado por validar_seguro.py.
        if not self.available():
            return {"ok": False, "erro": "Motor UFVAI não acessível."}
        sid = self.ensure_session(sid)
        if not sid:
            return {"ok": False, "erro": "Não foi possível abrir a sessão do motor."}
        ocupado = False
        try:
            sess = webapi.session(sid) or {}
            ocupado = bool(sess.get("busy"))
        except Exception:  # noqa: BLE001 — informativo, não bloqueia
            ocupado = False
        try:
            res = webapi.send_prompt(sid, comando)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao enfileirar ajuste: %s", exc)
            return {"ok": False, "erro": f"Falha ao enfileirar: {exc}"}
        logger.info(
            "Ajuste %s para a sessão %s (assistente %s).",
            "enfileirado" if ocupado else "enviado",
            sid,
            "ocupado" if ocupado else "ocioso",
        )
        return {
            "ok": bool(res.get("ok")),
            "erro": str(res.get("error") or ""),
            "sid": sid,
            "msg_id": str(res.get("id") or ""),
            "queued": ocupado,
        }
