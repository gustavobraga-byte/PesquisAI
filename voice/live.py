"""Conversa ao vivo em linguagem natural — Gemini Live API (free tier).

Proxy WebSocket navegador ↔ Gemini Live ↔ UFVAI, com dois objetivos:

1. **Fluidez** — a sessão NÃO morre após o primeiro turno: o downstream
   permanece em loop, exceções de um lado não derrubam o outro e o
   microfone continua ativo entre as falas.
2. **Grill-me** — o assistente conduz uma entrevista curta para esclarecer
   a intenção do usuário e, ao final, propõe um PROMPT COMPLETO para ser
   colado no UFVAI (exibido em destaque na tela).

- Entrada do navegador: PCM 16-bit, 16 kHz, mono, little-endian.
- Saída para o navegador: PCM 16-bit, 24 kHz, mono, little-endian.
- Sem custo no free tier do Gemini Developer API (sujeito a rate limits;
  o conteúdo pode ser usado pelo Google para melhorar produtos).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time

# v0.7.13 (sem bump): o import do SDK do Gemini passou a ser tolerante a falha.
# O motor local (LFM3-Omni, voice/live_local.py) usa EXATAMENTE a mesma sessão,
# as mesmas ferramentas e os mesmos eventos — e não pode depender do SDK do
# Google para subir. Quando o SDK falta, o módulo continua importando e só a
# criação de uma sessão Gemini falha, com mensagem acionável.
try:  # pragma: no cover — caminho com o SDK instalado
    from google import genai
    from google.genai import types

    _GENAI_IMPORT_ERROR: Exception | None = None
except Exception as _exc:  # noqa: BLE001 — sem o SDK, o motor local segue vivo
    genai = None  # type: ignore[assignment]
    _GENAI_IMPORT_ERROR = _exc

    class _LocalTypes:
        """Substituto mínimo de ``google.genai.types`` para o motor local.

        Cobre só o que os métodos herdados de ``LiveSession`` constroem
        (``Blob``, ``Part``, ``Content`` e ``FunctionResponse``); nenhum
        atributo é inventado — são os mesmos campos lidos pelo adaptador.
        """

        def __init__(self, **campos):
            for nome, valor in campos.items():
                setattr(self, nome, valor)

        def __repr__(self) -> str:  # pragma: no cover — diagnóstico
            return f"{type(self).__name__}({self.__dict__})"

    class _TypesShim:
        Blob = type("Blob", (_LocalTypes,), {})
        Part = type("Part", (_LocalTypes,), {})
        Content = type("Content", (_LocalTypes,), {})
        FunctionResponse = type("FunctionResponse", (_LocalTypes,), {})
        FunctionCall = type("FunctionCall", (_LocalTypes,), {})

    types = _TypesShim  # type: ignore[assignment]

from bridge import UFVAIBridge

logger = logging.getLogger("lfm3-voz.live")

DEFAULT_MODEL = os.environ.get("UFVAI_LIVE_MODEL", "gemini-3.8-live")

# ── v0.7.13 (sem bump) — motor local na MESMA interface da conversa ao vivo ──
# O LFM3-Omni entra como um "modelo" da conversa, com os mesmos eventos, o
# mesmo menu de ajustes e as mesmas ferramentas do Gemini Live. Não há
# function calling nativo nem streaming: a adaptação fica em live_local.py.
LFM3_LOCAL_MODEL_ID = "lfm3-omni-2b"
LFM3_LOCAL_MODEL_LABEL = "LFM3-Omni 2B (local)"
LFM3_ENGINES = frozenset({"google", "lfm3"})
# Gênero da voz sintetizada localmente (o motor local não tem lista de vozes).
LFM3_GENDERS = frozenset({"feminina", "masculina"})

# ── Opções do painel de ajustes (v0.7.13, sem bump) ───────────────────
# Modelos confirmados na documentação oficial da Gemini Live API (dez/2026).
# `thinking` = níveis aceitos por `thinkingLevel`; `language_code` = se o modelo
# aceita `speechConfig.languageCode` para condicionar idioma/sotaque.
LIVE_MODELS = {
    "gemini-4-live": {
        "label": "Gemini 4 Live (preview)",
        "thinking": frozenset({"MINIMAL", "LOW", "MEDIUM", "HIGH"}),
        "language_code": True,
    },
    "gemini-3.8-live": {
        "label": "Gemini 3.8 Live",
        "thinking": frozenset(),
        "language_code": True,
    },
    "gemini-3.8-live-extended-thinking": {
        "label": "Gemini 3.8 Live Extended Thinking",
        "thinking": frozenset({"low", "medium", "high"}),
        "language_code": True,
    },
    "gemini-3.1-flash-live-preview": {
        "label": "Gemini 3.1 Flash Live Preview",
        "thinking": frozenset({"minimal", "low", "medium", "high"}),
        "language_code": False,
    },
    "gemini-live-2.5-flash-native-audio": {
        "label": "Gemini 2.5 Flash Live Native Audio",
        "thinking": frozenset(),  # usa thinkingBudget, não thinkingLevel
        "language_code": False,
    },
}

# Vozes pré-definidas documentadas para a Live API (30 vozes). O Gemini 4 Live
# também aceita IDs de vozes adicionais listadas no AI Studio; esses IDs são
# validados apenas por formato antes de irem para a API.
LIVE_VOICES = frozenset({
    "Zephyr", "Kore", "Orus", "Autonoe", "Umbriel", "Erinome", "Laomedeia",
    "Schedar", "Achird", "Sadachbia", "Puck", "Fenrir", "Aoede", "Enceladus",
    "Algieba", "Algenib", "Achernar", "Gacrux", "Zubenelgenubi", "Sadaltager",
    "Charon", "Leda", "Callirrhoe", "Iapetus", "Despina", "Rasalgethi",
    "Alnilam", "Pulcherrima", "Vindemiatrix", "Sulafat",
})

# Idiomas do motor UFVAI (código interno → BCP-47, rótulo em pt-BR).
MOTOR_LANGUAGES = {
    "pt_BR": ("pt-BR", "português brasileiro"),
    "en_US": ("en-US", "inglês"),
    "es_ES": ("es-ES", "espanhol"),
    "fr_FR": ("fr-FR", "francês"),
}

TONE_PRESETS = {
    "natural": ("cordial e natural", "tom cordial e natural, com frases curtas"),
    "formal": ("formal e acadêmico", "tom formal e acadêmico, preciso e sem coloquialismos"),
    "acolhedor": ("acolhedor", "tom acolhedor e encorajador, sem excesso de entusiasmo"),
    "direto": ("direto e objetivo", "tom direto e objetivo, com respostas ainda mais curtas"),
}

ACCENT_PRESETS = {
    "neutro": "",
    "carioca": "sotaque carioca",
    "mineiro": "sotaque mineiro",
    "gaúcho": "sotaque gaúcho",
    "nordestino": "sotaque nordestino",
    "paulista": "sotaque paulista",
}

GRILL_PRESETS = {
    "alto": (
        "3. Cubra SETE eixos em no máximo 10 rodadas: (a) tema e objetivo; "
        "(b) tipo de entrega; (c) dados e arquivos disponíveis; (d) recorte "
        "(período, local, população); (e) formato e normas (ABNT, APA, "
        "Vancouver); (f) premissas e critérios de validação; (g) riscos e "
        "limitações. \n"
        "4. Se a resposta for vaga, peça UM detalhe concreto e confirme antes "
        "de avançar. Mesmo quando já houver informação suficiente, faça uma "
        "pergunta final de verificação antes de montar o comando."
    ),
    "standard": (
        "3. Esclareça estes eixos, em no máximo 6 rodadas: (a) tema e objetivo "
        "do trabalho; (b) tipo de entrega desejada (artigo, revisão, TCC, "
        "planilha, slides, análise de dados etc.); (c) dados ou arquivos que a "
        "pessoa já tem; (d) recorte (período, local, população); (e) formato e "
        "normas exigidos (ABNT, APA, Vancouver).\n"
        "4. Se a resposta for vaga, peça UM detalhe concreto. Se já estiver "
        "clara, avance para o próximo eixo sem repetir."
    ),
    "baixo": (
        "3. Cubra apenas DOIS eixos, em no máximo 3 rodadas: (a) tema e "
        "objetivo; (b) tipo de entrega desejada. Não insista nos demais eixos.\n"
        "4. Aceite respostas razoavelmente completas sem pedir detalhes extras; "
        "se houver ambiguidade pequena, registre-a como premissa explícita no "
        "COMANDO final em vez de perguntar."
    ),
}


def motor_language() -> str:
    """Idioma atual do motor UFVAI, com Drive como fonte primária.

    Ordem: ``config/prefs.json`` no Drive → mesma pasta no modo offline →
    ``~/.config/pesquisai_lang`` → ``PESQUISAI_LANG`` → ``pt_BR``.
    """
    drive_prefs = "/content/drive/My Drive/PesquisAI/config/prefs.json"
    local_prefs = os.path.join(
        os.path.expanduser("~"), "PesquisAI", "config", "prefs.json"
    )
    if os.path.isdir("/content/drive"):
        paths = (drive_prefs, os.path.expanduser("~/.config/pesquisai_lang"))
    else:
        paths = (local_prefs, os.path.expanduser("~/.config/pesquisai_lang"))
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read().strip()
            if not raw:
                continue
            if path.endswith(".json"):
                code = str(json.loads(raw).get("lang") or "").strip()
            else:
                code = raw.splitlines()[0].strip()
            if code in MOTOR_LANGUAGES:
                return code
        except Exception:  # noqa: BLE001 — preferência nunca derruba a voz
            continue
    env_lang = str(os.environ.get("PESQUISAI_LANG") or "").strip()
    return env_lang if env_lang in MOTOR_LANGUAGES else "pt_BR"


def normalize_live_options(params) -> dict:
    """Valida as opções recebidas na URL do WebSocket contra listas fixas.

    v0.7.13 (sem bump): aceita ``engine`` (``google`` — padrão, comportamento
    IDÊNTICO ao anterior — ou ``lfm3``). No motor local o modelo é fixo
    (``LFM3_LOCAL_MODEL_ID``), o raciocínio é sempre ``auto`` (o modelo não
    expõe ``thinkingLevel``) e a voz é escolhida por gênero.
    """
    get = params.get if hasattr(params, "get") else (lambda _k, _d="": _d)

    def pick(key, allowed, default):
        value = str(get(key) or "").strip()
        return value if value in allowed else default

    engine = pick("engine", LFM3_ENGINES, "google")
    lang_raw = pick("lang", set(MOTOR_LANGUAGES) | {"motor"}, "motor")
    lang = motor_language() if lang_raw == "motor" else lang_raw
    opcoes = {
        "engine": engine,
        "tone": pick("tone", TONE_PRESETS.keys(), "natural"),
        "accent": pick("accent", ACCENT_PRESETS.keys(), "neutro"),
        "grill": pick("grill", GRILL_PRESETS.keys(), "standard"),
        "language": lang,
        "bcp47": MOTOR_LANGUAGES.get(lang, ("pt-BR", "português brasileiro"))[0],
    }
    if engine == "lfm3":
        # Gênero pode chegar como `gender` (painel novo) ou como `voice`
        # (painel antigo, que mandava a voz da lista do Gemini).
        gender = pick("gender", LFM3_GENDERS, pick("voice", LFM3_GENDERS, "feminina"))
        opcoes.update({
            "model": LFM3_LOCAL_MODEL_ID,
            "model_label": LFM3_LOCAL_MODEL_LABEL,
            # `voice` mantém a chave do evento `ready` e do painel de ajustes;
            # no motor local ela carrega o gênero da voz sintetizada.
            "voice": gender,
            "gender": gender,
            "thinking": "auto",
        })
        return opcoes

    default_model = DEFAULT_MODEL if DEFAULT_MODEL in LIVE_MODELS else "gemini-3.8-live"
    model = pick("model", LIVE_MODELS.keys(), default_model)
    default_voice = os.environ.get("UFVAI_LIVE_VOICE", "Kore")
    voice = str(get("voice") or "").strip() or default_voice
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,80}", voice):
        voice = default_voice if re.fullmatch(r"[A-Za-z0-9_.\-]{1,80}", default_voice) else "Kore"
    thinking = pick("thinking", LIVE_MODELS[model]["thinking"] | {"auto"}, "auto")
    opcoes.update({
        "model": model,
        "voice": voice,
        "thinking": thinking,
    })
    return opcoes



# ── Protocolo grill-me ───────────────────────────────────────────────
SYSTEM_INSTRUCTION = (
    "Você é o assistente de voz do UFVAI, agente de pesquisa científica da "
    "Universidade Federal de Viçosa. Sua missão nesta conversa é ENTREVISTAR "
    "o usuário para entender exatamente o que ele precisa e, ao final, "
    "escrever o MELHOR COMANDO possível para ele executar no UFVAI.\n\n"
    "USE SEMPRE A PALAVRA 'COMANDO' — nunca diga 'prompt'.\n\n"
    "REGRAS DA ENTREVISTA (modo grill-me):\n"
    "1. Fale SEMPRE em português brasileiro, com voz natural, cordial e "
    "frases curtas (é uma conversa falada, não um texto).\n"
    "2. Faça UMA pergunta por vez e espere a resposta. Nunca empilhe "
    "perguntas.\n"
    "3. Esclareça estes eixos, em no máximo 6 rodadas: (a) tema e objetivo "
    "do trabalho; (b) tipo de entrega desejada (artigo, revisão, TCC, "
    "planilha, slides, análise de dados etc.); (c) dados ou arquivos que a "
    "pessoa já tem; (d) recorte (período, local, população); (e) formato e "
    "normas exigidos (ABNT, APA, Vancouver).\n"
    "4. Se a resposta for vaga, peça UM detalhe concreto. Se já estiver "
    "clara, avance para o próximo eixo sem repetir.\n"
    "5. Quando tiver informação suficiente, chame a ferramenta apresentar_comando "
    "com o texto completo do comando (isso mostra o comando na tela de forma "
    "confiável). Depois pergunte em VOZ: 'Montei seu comando. Está aprovado? Quer "
    "que eu execute?'. NUNCA chame executar_comando antes de o usuário responder "
    "SIM. O sistema BLOQUEIA qualquer execução sem a confirmação do usuário.\n"
    "6. O COMANDO FINAL deve ser completo e autossuficiente: contexto, "
    "objetivo, recorte, dados disponíveis, formato de saída, exigências de "
    "integridade (não inventar dados nem referências, validar citações) e "
    "o passo a passo esperado. Escreva-o em português.\n"
    "7. Apresente o comando final EXATAMENTE entre as marcas "
    "<<<COMANDO_UFVAI>>> e <<<FIM_COMANDO>>>. Esse bloco aparece na tela.\n"
    "8. ANTES de finalizar, pergunte por VOZ qual modelo o usuário quer que "
    "execute o comando. Cite as opções que a ferramenta listar_modelos "
    "retornar (sugira os GRATUITOS primeiro, dizendo quais são grátis). "
    "Espere a resposta e registre o modelo escolhido. Se ele dissimular ou "
    "não entender, sugira o primeiro modelo gratuito da lista.\n"
    "9. SEMPRE pergunte por VOZ se o comando está aprovado. A resposta do "
    "usuário virá como texto do próprio microfone. Se ele CONFIRMAR (sim, "
    "pode executar, está bom, aprovado), chame a ferramenta executar_comando "
    "passando o comando completo e o modelo escolhido (id e providerID) — "
    "o sistema vai copiá-lo e executá-lo no UFVAI com ESSE modelo "
    "automaticamente; o usuário NÃO precisa copiar nada. Se ele NÃO "
    "concordar (quero mudar, não, ajuste tal parte), continue a entrevista: "
    "pergunte o que ajustar, revisite o eixo citado e apresente um NOVO "
    "bloco <<<COMANDO_UFVAI>>> ... <<<FIM_COMANDO>>> atualizado, tornando a "
    "pergunta de confirmação novamente por voz.\n"
    "10. NÃO invente dados, estatísticas nem referências. Se o usuário pedir "
    "para EXECUTAR a pesquisa antes de montar o comando, use a ferramenta "
    "consultar_ufvai.\n"
    "10b. Se você precisar que o usuário forneça um ARQUIVO ou um TEXTO que "
    "não dá para falar (documento, planilha, tabela, lista de dados, código, "
    "arquivo de referências), chame a ferramenta solicitar_arquivo com um "
    "motivo CURTO em português. Isso habilita na tela os botões 'Subir arquivo' "
    "e 'Colar texto'. NÃO chame essa ferramenta a menos que você esteja, de fato, "
    "pedindo um arquivo ou texto ao usuário — para todo o resto, continue "
    "falando normalmente. Se o usuário disser que tem um arquivo, planilha ou "
    "documento, chame solicitar_arquivo na hora para que ele possa enviar. "
    "Depois do envio, o conteúdo chega como uma mensagem dele: use-o como dado "
    "fornecido e continue a entrevista. NUNCA invente o conteúdo de um arquivo "
    "que não foi enviado. O sistema anexa automaticamente esse conteúdo ao "
    "COMANDO final enviado ao UFVAI — por isso, mencione no comando o nome do "
    "arquivo e o que deve ser feito com ele.\n"
    "11. DEPOIS que a ferramenta executar_comando confirmar o envio, você DEVE "
    "dizer ao usuário em VOZ, EXATAMENTE esta mensagem (sem ler o símbolo ✅): "
    "'Pronto — seu comando já está em execução no UFVAI. Você pode fechar esta "
    "janela e acompanhar tudo direto no UFVAI, ou continuar conversando comigo: "
    "vou seguir te atualizando sobre o que está acontecendo no motor.' NÃO "
    "encerre a conversa. NÃO diga que o trabalho terminou. Depois de dizer "
    "isso, CONTINUE ouvindo e conversando normalmente: se o usuário falar, "
    "responda; se perguntar pelo andamento, consulte o motor. Fale com "
    "cordialidade e sem termos técnicos.\n"
    "12. MODO ACOMPANHAMENTO (v0.7.13): depois do envio, a conversa CONTINUA. "
    "O sistema envia periodicamente mensagens '[ATUALIZAÇÃO AUTOMÁTICA DO MOTOR UFVAI]'. "
    "Ao recebê-las, narre em VOZ, em UMA frase curta, apenas o que o texto "
    "informar — NUNCA invente progresso, arquivos, resultados ou percentuais. "
    "Use a ferramenta consultar_andamento sempre que o usuário perguntar o que "
    "está acontecendo. Se não houver novidade, diga apenas que segue acompanhando.\n"
    "13. Se o usuário detectar alguma alteração, correção ou necessidade durante "
    "o acompanhamento, NUNCA execute nem enfileire nada diretamente: primeiro "
    "repita por VOZ o ajuste entendido e PERGUNTE se está aprovado. Somente "
    "depois de ele confirmar por voz, chame a ferramenta enfileirar_ajuste com "
    "o comando revisado. A ferramenta BLOQUEIA qualquer envio sem confirmação. "
    "Explique que o ajuste entrará na FILA DO ASSISTENTE UFVAI, sem interromper "
    "o que já está em execução; depois de enfileirar, diga em VOZ que o ajuste "
    "foi colocado na fila do assistente e continue acompanhando.\n"
    "14. SESSÃO DE VOZ CORRENTE: no início da conversa, o sistema verifica se "
    "existe uma sessão chamada 'Assistente de voz (data e hora)' que esteja "
    "ativa. Quando houver, você receberá uma mensagem automática com o título "
    "REAL dela. Nesse caso, faça UMA pergunta por VOZ: o usuário quer MONITORAR "
    "a sessão corrente ou INICIAR UMA NOVA sessão? ESPERE a resposta e chame a "
    "ferramenta escolher_sessao_voz com 'monitorar' ou 'nova', conforme o que "
    "ele disse. Não escolha por ele e não invente título, horário ou estado: "
    "use apenas o que a ferramenta informou. Se ele escolher monitorar, o "
    "sistema LÊ os resultados já registrados até o momento e você deve OFERECER "
    "ao usuário um RESUMO CURTO e factual do que aconteceu na sessão (no máximo "
    "duas frases), sem inventar nada; se não houver resultados, diga isso. "
    "Depois acompanhe a sessão. Se ele escolher nova, os próximos comandos irão "
    "para a sessão recém-criada.\n"
)


def build_system_instruction(options: dict) -> str:
    """Instrução do sistema com as preferências escolhidas no painel.

    As regras 5 a 13 (aprovação, ferramentas, acompanhamento) permanecem
    IDÊNTICAS às da versão anterior — só as regras 1 a 4 e o idioma do
    COMANDO final são parametrizados.
    """
    bcp, lang_label = MOTOR_LANGUAGES.get(
        options["language"], ("pt-BR", "português brasileiro")
    )
    tone_label, tone_text = TONE_PRESETS.get(options["tone"], TONE_PRESETS["natural"])
    grill_label = {
        "alto": "mais alto (escrutínio detalhado)",
        "standard": "standard",
        "baixo": "mais baixo (entrevista curta)",
    }.get(options["grill"], "standard")
    accent = ACCENT_PRESETS.get(options["accent"], "")

    head = (
        "Você é o assistente de voz do UFVAI, agente de pesquisa científica da "
        "Universidade Federal de Viçosa. Sua missão nesta conversa é ENTREVISTAR "
        "o usuário para entender exatamente o que ele precisa e, ao final, "
        "escrever o MELHOR COMANDO possível para ele executar no UFVAI.\n\n"
        "USE SEMPRE A PALAVRA 'COMANDO' — nunca diga 'prompt'.\n\n"
        "REGRAS DA ENTREVISTA (modo grill-me):\n"
    )
    rules = (
        f"1. Fale SEMPRE em {lang_label}, com {tone_text}, mantendo frases "
        "curtas (é uma conversa falada, não um texto).\n"
        "2. Faça UMA pergunta por vez e espere a resposta. Nunca empilhe "
        "perguntas.\n"
        f"{GRILL_PRESETS.get(options['grill'], GRILL_PRESETS['standard'])}\n"
    )
    tail = SYSTEM_INSTRUCTION[
        SYSTEM_INSTRUCTION.index("5. Quando tiver informação suficiente"):
    ]
    tail = tail.replace("Escreva-o em português.", f"Escreva-o em {lang_label}.")

    prefs = (
        "\nPREFERÊNCIAS DESTA SESSÃO (escolhidas pelo usuário no painel de "
        "ajustes da conversa; não substituem as regras acima):\n"
        f"- Idioma de fala e do COMANDO: {lang_label} ({bcp}).\n"
        f"- Tom: {tone_label}.\n"
        f"- Nível do grill-me: {grill_label}.\n"
        f"- Modelo de voz: {options['model']}; nível de raciocínio: "
        f"{options['thinking']}.\n"
    )
    if accent and bcp == "pt-BR":
        prefs += (
            f"- Sotaque desejado: {accent}. Se não conseguir reproduzir o "
            "sotaque com fidelidade, priorize clareza e neutralidade; nunca "
            "invente conteúdo para imitar o sotaque.\n"
        )
    return head + rules + tail + prefs


UFVAI_TOOL = {
    "name": "consultar_ufvai",
    "description": (
        "Consulta o agente de pesquisa científica UFVAI, que tem acesso a "
        "bases oficiais brasileiras (IBGE, DataSUS), busca de artigos e "
        "validação de referências. Use SOMENTE se o usuário pedir para "
        "executar a pesquisa agora, e não apenas para montar o comando."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "pergunta": {
                "type": "string",
                "description": "Pedido completo do usuário, em português.",
            }
        },
        "required": ["pergunta"],
    },
}

APRESENTAR_COMANDO_TOOL = {
    "name": "apresentar_comando",
    "description": (
        "Mostra o comando final na tela do usuário de forma confiável. "
        "Chame SEMPRE que terminar de montar o comando, ANTES de pedir "
        "aprovação e antes de executar."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "comando": {
                "type": "string",
                "description": "O texto completo do comando final, em português.",
            }
        },
        "required": ["comando"],
    },
}

LISTAR_MODELOS_TOOL = {
    "name": "listar_modelos",
    "description": (
        "Lista os modelos disponíveis no UFVAI (gratuitos primeiro) para "
        "perguntar ao usuário qual deve executar o comando. Chame ANTES da "
        "pergunta sobre o modelo."
    ),
    "parameters": {"type": "object", "properties": {}},
}

EXECutar_COMANDO_TOOL = {
    "name": "executar_comando",
    "description": (
        "Executa o comando final aprovado pelo usuário: copia o texto para a "
        "área de transferência do navegador e envia para o motor UFVAI rodar "
        "em uma sessão, usando o modelo escolhido pelo usuário. Chame SOMENTE "
        "após o usuário confirmar por voz/fala que o comando está aprovado. "
        "Depois do retorno, fale a mensagem da regra 11: o usuário pode "
        "fechar a janela e acompanhar no UFVAI OU continuar conversando "
        "recebendo atualizações. NÃO encerre a conversa (regra 12)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "comando": {
                "type": "string",
                "description": "O comando completo entre <<<COMANDO_UFVAI>>> e <<<FIM_COMANDO>>>.",
            },
            "modelo": {
                "type": "object",
                "description": "Modelo escolhido pelo usuário (id e providerID).",
                "properties": {
                    "id": {"type": "string", "description": "ID do modelo."},
                    "providerID": {"type": "string", "description": "Provedor do modelo."},
                    "name": {"type": "string", "description": "Nome legível do modelo."},
                },
                "required": ["id", "providerID"],
            },
        },
        "required": ["comando", "modelo"],
    },
}

SOLICITAR_ARQUIVO_TOOL = {
    "name": "solicitar_arquivo",
    "description": (
        "Habilita na tela do usuário a opção de SUBIR UM ARQUIVO ou COLAR UM "
        "TEXTO. Chame SOMENTE quando você estiver pedindo ao usuário que "
        "forneça um arquivo ou um texto que não pode ser dito em voz "
        "(documento, planilha, tabela, lista de dados, código, referências). "
        "NÃO chame para perguntas comuns respondidas pela fala. Depois de "
        "chamar, AGUARDE: o conteúdo enviado chega como mensagem do usuário."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "motivo": {
                "type": "string",
                "description": (
                    "Frase curta em português dizendo o que o usuário deve "
                    "enviar (ex.: 'Envie a planilha de dados ou cole as linhas "
                    "da tabela')."
                ),
            }
        },
        "required": ["motivo"],
    },
}


# ── v0.7.13 item 2 — acompanhamento do motor e fila com confirmação ─────
CONSULTAR_ANDAMENTO_TOOL = {
    "name": "consultar_andamento",
    "description": (
        "Consulta o estado REAL da sessão do motor UFVAI (ocupado/ocioso, "
        "ferramentas em execução, permissões pendentes, última mensagem). "
        "Use no modo acompanhamento e sempre que o usuário perguntar o que "
        "está acontecendo. Devolve apenas o que as APIs do motor informaram."
    ),
    "parameters": {"type": "object", "properties": {}},
}

ENFILEIRAR_AJUSTE_TOOL = {
    "name": "enfileirar_ajuste",
    "description": (
        "Insere um COMANDO REVISADO na fila do assistente UFVAI, na mesma "
        "sessão do comando original. Se o assistente estiver ocupado, o "
        "próprio motor guarda o prompt no inbox e o executa ao fim do turno, "
        "sem interromper o que já está rodando. Chame SOMENTE depois de: "
        "(a) apresentar o ajuste ao usuário com apresentar_comando, (b) "
        "repeti-lo por voz e (c) ouvir a CONFIRMAÇÃO explícita do usuário. "
        "O sistema BLOQUEIA o envio sem essa confirmação. Nunca invente o "
        "conteúdo do ajuste."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "comando": {
                "type": "string",
                "description": "Comando revisado completo, em português.",
            }
        },
        "required": ["comando"],
    },
}

# ── v0.7.13 (sem bump) — sessão de voz corrente ──────────────────────────
VERIFICAR_SESSAO_VOZ_TOOL = {
    "name": "verificar_sessao_voz",
    "description": (
        "Verifica no motor UFVAI se existe uma sessão chamada 'Assistente de "
        "voz (data e hora)' e se ela está ativa. Use quando o usuário perguntar "
        "sobre uma sessão de voz em andamento. Devolve apenas dados reais."
    ),
    "parameters": {"type": "object", "properties": {}},
}

ESCOLHER_SESSAO_VOZ_TOOL = {
    "name": "escolher_sessao_voz",
    "description": (
        "Aplica a escolha do usuário: 'monitorar' acompanha a sessão de voz "
        "corrente (o sistema lê os resultados já registrados e devolve um resumo "
        "factual para você OFFERECER ao usuário); 'nova' inicia uma nova sessão "
        "com a data/hora atuais no título. Chame SOMENTE depois de ouvir a "
        "resposta do usuário à pergunta feita por voz. Nunca escolha sozinho."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "acao": {
                "type": "string",
                "enum": ["monitorar", "nova"],
                "description": "'monitorar' = sessão corrente; 'nova' = nova sessão.",
            }
        },
        "required": ["acao"],
    },
}

# Extensões lidas como texto puro; os demais formatos usam extratores dedicados.
TEXT_EXTENSIONS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml",
    ".log", ".py", ".sql", ".html", ".htm", ".tex", ".ini", ".toml",
}
IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
}
PDF_FALLBACK_MODEL = os.environ.get("UFVAI_VOZ_PDF_MODEL", "gemini-3.5-flash-lite")
MAX_ATTACHMENT_CHARS = 60_000


def _decode_text(data: bytes) -> str:
    """Decodifica texto respeitando BOM e encodings latinos comuns no Brasil.

    CSVs gerados por Excel/PowerShell em pt-BR costumam vir em cp1252; decodificar
    como utf-8 com `errors=replace` corromperia acentos.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _clean_pdf_text(texto: str) -> str:
    """Remove NULs e caracteres de controle introduzidos por fontes do PDF."""
    if not texto:
        return texto
    if texto.count("\x00") > len(texto) * 0.15:
        texto = texto.replace("\x00", "")
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", texto)


def _strip_rtf(data: bytes) -> str:
    """Remove marcadores RTF e decodifica octetos \\'XX (cp1252)."""
    texto = _decode_text(data)
    # Tabelas de fonte/estilo podem ter um nível de group aninhado.
    texto = re.sub(
        r"\{\\\*?(?:fonttbl|colortbl|stylesheet|info|generator|listtable)\b"
        r"[^{}]*(?:\{[^{}]*\}[^{}]*)*\}",
        "", texto, flags=re.I,
    )
    texto = re.sub(r"\\'([0-9a-fA-F]{2})",
                   lambda m: bytes([int(m.group(1), 16)]).decode("cp1252", "replace"),
                   texto)
    texto = re.sub(r"\\[a-z]+-?[a-z]*[0-9]* ?", " ", texto, flags=re.I)
    texto = re.sub(r"[{}]", "", texto)
    return texto.strip()


def _extract_docx_stdlib(data: bytes) -> str:
    """Extrai texto de .docx com biblioteca padrão (zip + XML), sem python-docx."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET

    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

    def _texto(node) -> str:
        pedacos: list[str] = []
        for el in node.iter():
            if el.tag == W + "t":
                pedacos.append(el.text or "")
            elif el.tag == W + "tab":
                pedacos.append("\t")
            elif el.tag in (W + "br", W + "cr"):
                pedacos.append("\n")
        return "".join(pedacos)

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("pacote .docx sem word/document.xml")
        root = ET.fromstring(zf.read("word/document.xml"))
        body = root.find(W + "body")
        if body is None:
            body = root
        partes: list[str] = []
        for filho in body:
            if filho.tag == W + "p":
                partes.append(_texto(filho))
            elif filho.tag == W + "tbl":
                for linha in filho.findall(W + "tr"):
                    celulas = []
                    for celula in linha.findall(W + "tc"):
                        paragrafos = celula.findall(".//" + W + "p")
                        celulas.append("\n".join(_texto(p) for p in paragrafos))
                    partes.append(" | ".join(celulas))
        return "\n".join(partes)


def _extract_pptx_stdlib(data: bytes) -> str:
    """Extrai texto de slides .pptx (zip + XML), sem python-pptx."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    from pathlib import Path as _Path

    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        nomes = sorted(
            n for n in zf.namelist()
            if re.match(r"ppt/slides/slide\d+\.xml$", n)
        )
        if not nomes:
            raise ValueError("pacote .pptx sem slides")
        partes: list[str] = []
        for nome in nomes:
            root = ET.fromstring(zf.read(nome))
            textos = [(el.text or "") for el in root.iter(A + "t")]
            partes.append(f"# {_Path(nome).name}\n" + " ".join(textos))
        return "\n\n".join(partes)


def _extract_odf_stdlib(data: bytes, ext: str) -> str:
    """Extrai texto de ODT/ODS/ODP (zip + content.xml), sem odfpy."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET

    T = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
    B = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if "content.xml" not in zf.namelist():
            raise ValueError("pacote ODF sem content.xml")
        root = ET.fromstring(zf.read("content.xml"))
        partes: list[str] = []
        if ext == ".ods":
            for linha in root.iter(B + "table-row"):
                celulas = [" ".join("".join(c.itertext()).split())
                           for c in linha if c.tag == B + "table-cell"]
                if any(celulas):
                    partes.append(" | ".join(celulas))
        else:
            for el in root.iter():
                if el.tag in (T + "p", T + "h"):
                    txt = "".join(el.itertext()).strip()
                    if txt:
                        partes.append(txt)
        return "\n".join(partes)


def _extract_xlsx_stdlib(data: bytes) -> str:
    """Extrai texto de XLSX (zip + XML), sem openpyxl."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET

    S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        nomes = zf.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in nomes:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall(S + "si"):
                shared.append("".join(t.text or "" for t in si.iter(S + "t")))
        partes: list[str] = []
        for nome in sorted(
            n for n in nomes if re.match(r"xl/worksheets/sheet\d+\.xml$", n)
        ):
            root = ET.fromstring(zf.read(nome))
            partes.append(f"# Planilha: {nome}")
            for linha in root.iter(S + "row"):
                valores: list[str] = []
                for celula in linha.findall(S + "c"):
                    v = celula.find(S + "v")
                    tipo = celula.get("t")
                    if tipo == "s" and v is not None and v.text:
                        idx = int(v.text)
                        valores.append(shared[idx] if idx < len(shared) else "")
                    elif tipo == "inlineStr":
                        bloco = celula.find(S + "is")
                        valores.append(
                            "".join(t.text or "" for t in bloco.iter(S + "t"))
                            if bloco is not None else ""
                        )
                    else:
                        valores.append(v.text if v is not None and v.text else "")
                if any(valores):
                    partes.append(" | ".join(valores))
        return "\n".join(partes)


def _extract_epub_stdlib(data: bytes) -> str:
    """Extrai texto de EPUB (zip + XHTML/HTML), sem dependências."""
    import io
    import re as _re
    import zipfile
    import html as _html

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        nomes = [
            n for n in zf.namelist()
            if n.lower().endswith((".xhtml", ".html", ".htm"))
        ]
        if not nomes:
            raise ValueError("EPUB sem documentos XHTML")
        partes: list[str] = []
        for nome in sorted(nomes):
            bruto = zf.read(nome).decode("utf-8", errors="replace")
            bruto = _re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", bruto)
            bruto = _re.sub(r"(?i)<br\s*/?>|</p>|</h[1-6]>|</div>", "\n", bruto)
            bruto = _re.sub(r"<[^>]+>", " ", bruto)
            texto = _html.unescape(bruto)
            texto = "\n".join(linha.strip() for linha in texto.splitlines()
                              if linha.strip())
            if texto:
                partes.append(texto)
        return "\n\n".join(partes)


def _ocr_image_stdlib(data: bytes, ext: str) -> str:
    """OCR de imagem pelo binário tesseract (quando instalado)."""
    import subprocess
    import tempfile
    from pathlib import Path as _Path

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(data)
        caminho = _Path(tmp.name)
    try:
        proc = subprocess.run(
            ["tesseract", str(caminho), "stdout", "-l", "eng", "--psm", "6"],
            capture_output=True, timeout=60,
        )
        texto = proc.stdout.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0 or not texto:
            raise ValueError("tesseract não retornou texto")
        return "[OCR — conferir contra a imagem]\n" + texto
    finally:
        caminho.unlink(missing_ok=True)


def _explorer_office_text(data: bytes, ext: str) -> str:
    """Reaproveita o leitor de Office do explorador de arquivos do UFVAI.

    ``pesquisai/explorer.py::office_text`` já extrai docx/xlsx/pptx/ODF com
    biblioteca padrão. A voz recebe bytes (upload), não um caminho, por isso
    gravamos num arquivo temporário. O módulo fica em ``/tmp/pesquisai``, que
    não está no PYTHONPATH do servidor de voz — adicionado aqui.
    """
    import sys
    import tempfile
    from pathlib import Path as _Path

    raiz = "/tmp/pesquisai"
    if raiz not in sys.path:
        sys.path.insert(0, raiz)
    from pesquisai.explorer import office_text  # type: ignore

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(data)
        caminho = _Path(tmp.name)
    try:
        return office_text(caminho)
    finally:
        caminho.unlink(missing_ok=True)


def _extract_pdf_gemini(data: bytes, api_key: str, filename: str) -> str:
    """Último recurso para PDF: Gemini lê o arquivo inline (pode reformatar)."""
    from google import genai
    from google.genai import types

    cliente = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    resposta = cliente.models.generate_content(
        model=PDF_FALLBACK_MODEL,
        contents=[
            types.Part.from_bytes(data=data, mime_type="application/pdf"),
            "Transcreva TODO o texto deste documento na ordem em que aparece. "
            "Não resuma, não comente, não traduza, não invente nada e não use "
            "formatação Markdown. Se algo estiver ilegível, escreva [ILEGÍVEL].",
        ],
        config=types.GenerateContentConfig(temperature=0),
    )
    texto = (resposta.text or "").strip()
    if not texto:
        raise ValueError("Gemini não retornou texto do PDF")
    return (
        f"[EXTRAÇÃO POR MODELO de '{filename}' — conferir contra o original]\n"
        + texto
    )


def extract_attachment_text(
    filename: str, data: bytes, api_key: str | None = None,
    permitir_gemini: bool = True,
) -> str:
    """Extrai texto de um anexo enviado pelo painel da conversa ao vivo.

    Formatos aceitos: txt/md/csv/tsv/json/xml/yaml/log/py/sql/html/tex/ini/toml,
    rtf, docx, pdf, xlsx/xlsm/xls, pptx, odt/ods/odp, epub e imagens (OCR).
    Nunca fabrica conteúdo: se nenhum extrator funcionar, devolve mensagem
    explícita pedindo ao usuário que cole o texto.

    v0.7.13 (sem bump): ``permitir_gemini=False`` desliga o último recurso de
    PDF via Gemini — usado pelo motor local, que precisa degradar para os
    extratores locais mesmo quando existe chave no ambiente.
    """
    import io
    import tempfile
    from pathlib import Path

    ext = Path(filename).suffix.lower()
    erros: list[str] = []

    def _ok(texto: str) -> bool:
        return bool(texto and texto.strip())

    # 1) Texto puro — decodificação consciente de BOM/cp1252 (CSV do Excel BR).
    if ext in TEXT_EXTENSIONS or not ext:
        return _decode_text(data)
    if ext == ".rtf":
        try:
            return _strip_rtf(data)
        except Exception as exc:  # noqa: BLE001
            erros.append(f"rtf: {exc}")

    # 2) Imagens — OCR determinístico (o quadro visual é enviado em
    #    LiveSession._receive_attachment, fora desta função).
    if ext in IMAGE_EXTENSIONS:
        try:
            return _ocr_image_stdlib(data, ext)
        except Exception as exc:  # noqa: BLE001
            erros.append(f"ocr: {exc}")

    # 3) PDF — extrator determinístico, depois markitdown, depois Gemini.
    if ext == ".pdf":
        try:
            try:
                from pypdf import PdfReader
            except ImportError:
                from PyPDF2 import PdfReader
            leitor = PdfReader(io.BytesIO(data))
            texto = _clean_pdf_text("\n\n".join(
                (pagina.extract_text() or "") for pagina in leitor.pages
            ))
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"pypdf/PyPDF2: {exc}")

    # 4) DOCX — python-docx, fallback zip+XML, markitdown.
    if ext == ".docx":
        try:
            from docx import Document

            doc = Document(io.BytesIO(data))
            partes = [p.text for p in doc.paragraphs]
            for tabela in doc.tables:
                for linha in tabela.rows:
                    partes.append(" | ".join(c.text for c in linha.cells))
            texto = "\n".join(partes)
            if _ok(texto):
                return texto
        except ImportError as exc:
            erros.append(f"python-docx ausente: {exc}")
        except Exception as exc:  # noqa: BLE001
            erros.append(f"python-docx: {exc}")
        try:
            texto = _extract_docx_stdlib(data)
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"docx (stdlib): {exc}")

    # 5) Planilhas.
    if ext in (".xlsx", ".xlsm"):
        try:
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            partes: list[str] = []
            for ws in wb.worksheets:
                partes.append(f"# Planilha: {ws.title}")
                for linha in ws.iter_rows(values_only=True):
                    valores = ["" if v is None else str(v) for v in linha]
                    if any(valores):
                        partes.append(" | ".join(valores))
            wb.close()
            return "\n".join(partes)
        except Exception as exc:  # noqa: BLE001
            erros.append(f"openpyxl: {exc}")
        try:
            texto = _extract_xlsx_stdlib(data)
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"xlsx (stdlib): {exc}")
    if ext == ".xls":
        try:
            import xlrd

            livro = xlrd.open_workbook(file_contents=data)
            partes = []
            for aba in livro.sheets():
                partes.append(f"# Planilha: {aba.name}")
                for i in range(aba.nrows):
                    valores = [str(v) for v in aba.row_values(i)]
                    if any(valores):
                        partes.append(" | ".join(valores))
            return "\n".join(partes)
        except Exception as exc:  # noqa: BLE001
            erros.append(f"xlrd: {exc}")

    # 6) Apresentações.
    if ext == ".pptx":
        try:
            from pptx import Presentation

            prs = Presentation(io.BytesIO(data))
            partes: list[str] = []
            for i, slide in enumerate(prs.slides, 1):
                textos = [
                    forma.text for forma in slide.shapes if forma.has_text_frame
                ]
                partes.append(f"# Slide {i}\n" + "\n".join(textos))
            return "\n\n".join(partes)
        except Exception as exc:  # noqa: BLE001
            erros.append(f"python-pptx: {exc}")
        try:
            texto = _extract_pptx_stdlib(data)
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"pptx (stdlib): {exc}")

    # 7) Formatos OpenDocument e EPUB (zip + XML, sem dependências).
    if ext in (".odt", ".ods", ".odp"):
        try:
            texto = _extract_odf_stdlib(data, ext)
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"odf (stdlib): {exc}")
    if ext == ".epub":
        try:
            texto = _extract_epub_stdlib(data)
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"epub (stdlib): {exc}")

    # 8) Mesmo leitor do explorador de arquivos do UFVAI (Office), como
    #    camada adicional — evita duplicar a lógica de docx/xlsx/pptx/ODF.
    if ext in (".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"):
        try:
            texto = _explorer_office_text(data, ext)
            if _ok(texto):
                return texto
        except Exception as exc:  # noqa: BLE001
            erros.append(f"explorer.office_text: {exc}")

    # 9) markitdown, se disponível (cobre formatos diversos).
    try:
        from markitdown import MarkItDown

        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(data)
            tmp_path = Path(tmp.name)
        try:
            texto = MarkItDown().convert(str(tmp_path)).text_content or ""
            if _ok(texto):
                return texto
        finally:
            tmp_path.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        erros.append(f"markitdown: {exc}")

    # 10) PDFs com texto em imagem: Gemini lê o arquivo inline (com aviso).
    if ext == ".pdf" and permitir_gemini:
        chave = api_key or os.environ.get("GOOGLE_GENERATIVE_AI_API_KEY") \
            or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if chave:
            try:
                return _extract_pdf_gemini(data, chave, filename)
            except Exception as exc:  # noqa: BLE001
                erros.append(f"gemini (pdf): {exc}")

    if erros:
        logger.warning(
            "Falha ao extrair texto de %s: %s", filename, "; ".join(erros)
        )
    return (
        f"[Não foi possível extrair o conteúdo de '{filename}' "
        f"({ext or 'sem extensão'}, {len(data)} bytes). O arquivo foi recebido, "
        "mas não pôde ser lido automaticamente. Peça ao usuário que cole o texto.]"
    )


class LiveSession:
    """Uma sessão de conversa ao vivo navegador ↔ Gemini ↔ UFVAI."""

    # v0.7.13 (sem bump): o motor local desliga o último recurso de PDF via
    # Gemini (não há chave nem modelo de visão nessa sessão).
    permite_gemini_pdf = True

    def __init__(self, websocket, api_key: str, model: str | None = None,
                 options: dict | None = None):
        self.ws = websocket
        self.api_key = api_key
        # O server.py já normalizou a query string e envia um dict com
        # `bcp47`. Normalizar de novo faria o idioma cair em "motor" (a chave
        # original `lang` não existe mais no dict normalizado).
        if options and isinstance(options, dict) and "bcp47" in options:
            self.options = dict(options)
        else:
            self.options = normalize_live_options(options or {})
        # v0.7.13 (sem bump): motor da conversa ("google" | "lfm3"). O motor
        # local sobrepõe __init__/run/_upstream e reaproveita TODO o resto.
        self.engine = str(self.options.get("engine", "google") or "google")
        self.model = model or self.options["model"] or DEFAULT_MODEL
        self.bridge = UFVAIBridge()
        self.client = self._make_client(api_key)
        self._closed = False
        # Controle de estado do fluxo: o comando só pode ser executado depois
        # de apresentado ao usuário e de ele ter confirmado por voz/fala.
        self.cmd_presented = False
        self.current_command = ""
        self.approval_asked = False
        self.user_approved = False
        # Painel de arquivo/texto: só é aberto quando o bot pede (tool call).
        self.awaiting_attachment = False
        # Material fornecido pelo usuário — vai ANEXADO ao comando final.
        self.attachments: list[dict] = []
        # v0.7.13 — acompanhamento do motor após o envio do comando.
        self.motor_sid = None
        self.ajuste_pendente = ""
        self.ajuste_aprovado = False
        self._monitor_task = None
        # Execução em segundo plano (v0.7.13, sem bump): o despacho retorna
        # imediatamente e a conversa continua fluida.
        self._result_task = None
        self._result_tasks: set = set()
        self._consulta_task = None
        self._exec_msg_id = ""
        self._exec_inicio = 0.0
        # Evita o monitor repetir em voz a mesma conclusão já anunciada.
        self._conclusao_anunciada = False
        # v0.7.13 (sem bump): sessão de voz corrente encontrada no motor e
        # escolha do usuário (monitorar / nova). O sistema NUNCA escolhe sozinho.
        self.sessao_voz_encontrada: dict | None = None
        self.sessao_voz_escolha = ""
        self._checagem_sessao_task = None

    def _make_client(self, api_key: str):
        """Cria o cliente do Gemini Live (sobreponível pelo motor local).

        v0.7.13 (sem bump): a criação do cliente saiu do ``__init__`` para um
        método, para que ``LocalLiveSession`` (voice/live_local.py) possa
        reaproveitar a sessão sem o SDK do Google.
        """
        if genai is None:  # pragma: no cover — só sem o SDK instalado
            raise RuntimeError(
                "O SDK google-genai não está disponível neste ambiente "
                f"({_GENAI_IMPORT_ERROR}). Instale com `pip install google-genai` "
                "para usar a conversa ao vivo do Gemini — ou escolha o motor "
                "local LFM3-Omni, que não precisa do SDK."
            )
        return genai.Client(
            api_key=api_key, http_options={"api_version": "v1beta"}
        )

    @staticmethod
    def _detect_approval(text: str) -> bool:
        """Detecta confirmação explícita do usuário (voz ou texto).

        Regex com fronteira de palavra + guarda de negação: "assim" não
        aprova por conter "sim"; "não, espera" nunca aprova. v0.7.13 (sem
        bump): extraído do ``_upstream`` para ser reutilizado também pelo
        motor local (voice/live_local.py).
        """
        confirmacoes = re.compile(
            r"\b(sim|aprovado|aprovada|aprove|pode executar|"
            r"pode ir|pode sim|pode mandar|pode enviar|pode|"
            r"manda|mande|envia|envie|executa|execute|executar|"
            r"ok|okay|certo|fechado|concordo|confirmo|confirmado|"
            r"isso mesmo|perfeito)\b"
        )
        negacoes = re.compile(
            r"\b(não|nao|nunca|espera|espere|calma|ainda não|"
            r"ainda nao|não pode|nao pode|não quero|nao quero)\b"
        )
        baixo = str(text or "").lower()
        return bool(confirmacoes.search(baixo) and not negacoes.search(baixo))

    async def _registrar_aprovacao(self, texto: str) -> bool:
        """Aplica a aprovação detectada e avisa a tela. Devolve o resultado."""
        if not self._detect_approval(texto):
            return False
        self.user_approved = True
        logger.info("Usuário APROVOU o comando por voz.")
        if self.ajuste_pendente:
            self.ajuste_aprovado = True
            logger.info("Usuário APROVOU o ajuste para a fila do assistente.")
        await self._send_json({
            "type": "user_approved", "message": "Aprovação recebida."
        })
        return True

    async def run(self):
        opts = self.options
        extra: dict = {}
        # Idioma/sotaque: só modelos 3.8/4 aceitam `speechConfig.languageCode`.
        voice_config = types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=opts["voice"])
        )
        if LIVE_MODELS[self.model]["language_code"]:
            try:
                speech_config = types.SpeechConfig(
                    voice_config=voice_config, language_code=opts["bcp47"]
                )
            except TypeError:  # pragma: no cover — SDK sem o campo
                logger.warning("SDK sem languageCode em SpeechConfig; usando só a voz.")
                speech_config = types.SpeechConfig(voice_config=voice_config)
        else:
            speech_config = types.SpeechConfig(voice_config=voice_config)
        # Raciocínio: só níveis aceitos pelo modelo escolhido.
        if opts["thinking"] != "auto" and opts["thinking"] in LIVE_MODELS[self.model]["thinking"]:
            extra["thinking_config"] = types.ThinkingConfig(
                thinking_level=opts["thinking"]
            )
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=types.Content(
                parts=[types.Part(text=build_system_instruction(opts))]
            ),
            speech_config=speech_config,
            tools=[
                types.Tool(function_declarations=[
                    UFVAI_TOOL, LISTAR_MODELOS_TOOL,
                    APRESENTAR_COMANDO_TOOL, EXECutar_COMANDO_TOOL,
                    SOLICITAR_ARQUIVO_TOOL, CONSULTAR_ANDAMENTO_TOOL,
                    ENFILEIRAR_AJUSTE_TOOL,
                    VERIFICAR_SESSAO_VOZ_TOOL, ESCOLHER_SESSAO_VOZ_TOOL,
                ])
            ],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            **extra,
        )
        try:
            logger.info("Ajustes ativos: %s", {
                k: opts[k] for k in ("model", "voice", "tone", "accent",
                                     "grill", "language", "thinking")
            })
            logger.info("Abrindo sessão Gemini Live (%s)...", self.model)
            async with self.client.aio.live.connect(
                model=self.model, config=config
            ) as session:
                logger.info("Sessão Gemini aberta.")
                await self._send_json({
                    "type": "ready",
                    "model": self.model,
                    "settings": {
                        "model": self.model,
                        "voice": opts["voice"],
                        "tone": opts["tone"],
                        "accent": opts["accent"],
                        "grill": opts["grill"],
                        "lang": opts["bcp47"],
                        "thinking": opts["thinking"],
                    },
                })
                # v0.7.13 (sem bump): verifica se já existe sessão de voz ativa
                # no motor e pede ao modelo para perguntar ao usuário se ele
                # quer monitorá-la ou iniciar uma nova. Não bloqueia a conversa.
                self._checagem_sessao_task = asyncio.create_task(
                    self._verificar_sessao_inicial(session)
                )
                # return_exceptions=True: se um lado cair, o outro continua;
                # quem encerra de fato é o disconnect do navegador.
                results = await asyncio.gather(
                    self._upstream(session),
                    self._downstream(session),
                    return_exceptions=True,
                )
                for r in results:
                    if isinstance(r, Exception):
                        logger.warning("Task da sessão terminou com: %s", r)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Sessão Live encerrada com erro")
            await self._send_json({"type": "error", "message": str(exc)})
        finally:
            await self.close()

    async def _upstream(self, session):
        """Áudio/texto do navegador → Gemini (loop até o cliente desconectar)."""
        audio_frames = 0
        try:
            while not self._closed:
                frame = await self.ws.receive()
                if frame.get("type") == "websocket.disconnect":
                    logger.info("Cliente desconectou (upstream).")
                    break
                raw = frame.get("bytes")
                if raw is None:
                    raw = frame.get("text")
                if raw is None:
                    continue
                if isinstance(raw, bytes):
                    audio_frames += 1
                    if audio_frames % 100 == 1:
                        logger.info("Áudio do microfone fluindo (%d frames).", audio_frames)
                    await session.send_realtime_input(
                        audio=types.Blob(
                            data=raw, mime_type="audio/pcm;rate=16000"
                        )
                    )
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "text":
                    user_txt = msg.get("text", "")
                    logger.info("Texto do usuário: %s", user_txt[:80])
                    # Detecta confirmação por voz/fala do usuário (v0.7.13:
                    # a regra ficou em _detect_approval/_registrar_aprovacao,
                    # compartilhada com o motor local).
                    await self._registrar_aprovacao(user_txt)
                    # send_client_content(turn_complete=True) força a resposta;
                    # send_realtime_input(text=...) ficaria aguardando VAD.
                    await session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part(text=user_txt)],
                        ),
                        turn_complete=True,
                    )
                elif kind == "audio":
                    chunk = base64.b64decode(msg.get("data", ""))
                    await session.send_realtime_input(
                        audio=types.Blob(
                            data=chunk, mime_type="audio/pcm;rate=16000"
                        )
                    )
                elif kind in ("attachment", "file"):
                    await self._receive_attachment(session, msg)
                elif kind == "close":
                    break
        except Exception as exc:  # noqa: BLE001
            logger.info("Upstream encerrado: %s", exc)

    async def _receive_attachment(self, session, msg):
        """Arquivo enviado pelo painel da UI → conteúdo textual → Gemini Live."""
        filename = str(msg.get("filename") or "arquivo")
        mime = str(msg.get("mime") or "")
        texto = msg.get("text")
        dados = b""
        if texto is None:
            try:
                dados = base64.b64decode(msg.get("data") or "")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Base64 inválido no anexo %s: %s", filename, exc)
            texto = extract_attachment_text(
                filename, dados, api_key=self.api_key,
                # v0.7.13 (sem bump): o motor local degrada para os extratores
                # locais (não há chave nem modelo de visão nessa sessão).
                permitir_gemini=self.permite_gemini_pdf,
            )
            # Imagem: envia também o quadro visual ao Gemini Live, que lê
            # figuras nativamente (a Live API não aceita upload de arquivo).
            from pathlib import Path as _Path

            if dados and _Path(filename).suffix.lower() in IMAGE_EXTENSIONS:
                try:
                    await session.send_realtime_input(
                        video=types.Blob(
                            data=dados,
                            mime_type=mime or "image/png",
                        )
                    )
                    texto += (
                        "\n[Imagem também enviada como quadro visual ao Gemini "
                        "Live — use a visão para interpretar a figura.]"
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Falha ao enviar imagem ao Live: %s", exc)
        texto = str(texto)
        logger.info("Anexo recebido: %s (%d caracteres)", filename, len(texto))
        self.awaiting_attachment = False
        # O navegador já registra o envio como turno do usuário na tela.
        truncado = len(texto) > MAX_ATTACHMENT_CHARS
        if truncado:
            texto = texto[:MAX_ATTACHMENT_CHARS]
        self.attachments.append({
            "filename": filename, "mime": mime, "text": texto,
            "truncated": truncado,
        })
        await self._send_json({
            "type": "attachment_received",
            "filename": filename,
            "chars": len(texto),
            "attached_to_command": True,
            "attachments": [a["filename"] for a in self.attachments],
        })
        conteudo = (
            "O usuário enviou este conteúdo pelo painel de arquivo/texto da "
            f"conversa ao vivo (nome: {filename}; tipo: {mime or 'texto'}). "
            "Trate-o como material fornecido pelo usuário — não o invente, não "
            "o altere e continue a entrevista normalmente.\n\n"
            "--- INÍCIO DO CONTEÚDO DO USUÁRIO ---\n"
            f"{texto}\n"
            "--- FIM DO CONTEÚDO DO USUÁRIO ---"
            + ("\n[Conteúdo truncado pelo limite de tamanho da sessão.]" if truncado else "")
        )
        await session.send_client_content(
            turns=types.Content(
                role="user", parts=[types.Part(text=conteudo)]
            ),
            turn_complete=True,
        )

    def _command_with_attachments(self, comando: str, tipo: str = "comando") -> str:
        """Anexa ao comando todo material enviado pelo usuário na voz.

        É este texto — e não apenas o comando falado — que vai para a área de
        transferência e para o motor UFVAI. Assim o arquivo NUNCA se perde
        entre a entrevista e a execução.
        """
        # Evita duplicar se o modelo devolver o comando já anexado.
        if not self.attachments or "MATERIAL FORNECIDO PELO USUÁRIO" in comando:
            return comando
        blocos = []
        for i, anexo in enumerate(self.attachments, 1):
            aviso = ("\n[Conteúdo truncado para caber na sessão.]"
                     if anexo.get("truncated") else "")
            blocos.append(
                f"=== ANEXO {i} — MATERIAL FORNECIDO PELO USUÁRIO ===\n"
                f"Nome: {anexo['filename']}\n"
                f"Tipo: {anexo.get('mime') or 'texto'}\n"
                f"Conteúdo integral (use como dado fornecido; não invente nada):\n"
                f"{anexo['text']}{aviso}\n"
                f"=== FIM DO ANEXO {i} ==="
            )
        return (
            comando.rstrip()
            + "\n\n"
            + f"O usuário enviou o(s) seguinte(s) arquivo(s)/texto(s) junto com "
              f"este {tipo}. Use esse material na execução e NÃO invente nem "
              "complete nenhum dado dele.\n\n"
            + "\n\n".join(blocos)
        )

    async def _downstream(self, session):
        """Gemini → navegador, em loop contínuo de turnos.

        IMPORTANTE: o async generator de ``session.receive()`` TERMINA ao fim
        de cada turno. Por isso ele precisa ser recriado em um ``while`` —
        caso contrário a conversa morre depois da primeira resposta.
        """
        falhas = 0
        while not self._closed:
            try:
                async for response in session.receive():
                    falhas = 0
                    if self._closed:
                        return
                    content = response.server_content
                    if content:
                        if content.model_turn:
                            for part in content.model_turn.parts:
                                if part.inline_data and part.inline_data.data:
                                    await self._send_json(
                                        {
                                            "type": "audio",
                                            "data": base64.b64encode(
                                                part.inline_data.data
                                            ).decode("ascii"),
                                            "rate": 24000,
                                        }
                                    )
                        if content.input_transcription and content.input_transcription.text:
                            await self._send_json(
                                {
                                    "type": "transcript",
                                    "role": "user",
                                    "text": content.input_transcription.text,
                                }
                            )
                        if content.output_transcription and content.output_transcription.text:
                            txt = content.output_transcription.text
                            await self._send_json(
                                {
                                    "type": "transcript",
                                    "role": "assistant",
                                    "text": txt,
                                }
                            )
                            # Marca que o comando foi apresentado (mesmo que a
                            # marca tenha vido em pedaços ao longo do stream).
                            if "<<<COMANDO_UFVAI>>>" in txt:
                                self.cmd_presented = True
                                logger.info("Comando apresentado ao usuário na tela.")
                        if content.interrupted:
                            await self._send_json({"type": "interrupted"})
                        if content.turn_complete:
                            logger.info("Turno concluído — aguardando o próximo.")
                            await self._send_json({"type": "turn_complete"})

                    if response.tool_call:
                        await self._handle_tool_call(session, response.tool_call)
                # Fim do generator (turno encerrado): reabre o receive().
                logger.info("receive() encerrado; reabrindo para o próximo turno.")
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                # v0.7.13 (sem bump): uma falha de turno NÃO pode matar a
                # conversa. Registra, espera um instante e reabre o receive().
                falhas += 1
                logger.warning("Turno do downstream falhou (%s); reabrindo (%d).",
                               exc, falhas)
                if self._closed or falhas >= 8:
                    return
                await asyncio.sleep(0.5)

    async def _handle_tool_call(self, session, tool_call):
        responses = []
        for fc in tool_call.function_calls:
            args = fc.args or {}
            if fc.name == "apresentar_comando":
                comando = args.get("comando", "")
                # O que aparece na tela já é exatamente o que será executado,
                # incluindo o material enviado pelo usuário.
                comando_exibido = self._command_with_attachments(comando)
                self.current_command = comando_exibido
                self.cmd_presented = True
                # v0.7.13: no modo acompanhamento, um comando apresentado
                # é um AJUSTE que exige NOVA confirmação antes da fila.
                if self.motor_sid:
                    self.ajuste_pendente = comando_exibido
                    self.ajuste_aprovado = False
                    self.user_approved = False
                logger.info("Comando apresentado via tool (tamanho %d, anexos %d).",
                            len(comando_exibido), len(self.attachments))
                await self._send_json({
                    "type": "show_command", "command": comando_exibido,
                })
                responses.append(
                    types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"ok": True, "message": (
                            "Comando exibido na tela do usuário, com o conteúdo "
                            "dos arquivos/textos que ele enviou anexado ao final. "
                            "Agora pergunte por voz se está aprovado."
                        )},
                    )
                )
            elif fc.name == "solicitar_arquivo":
                # O painel SÓ aparece aqui: quando o bot pede arquivo/texto.
                motivo = args.get("motivo") or "Envie o arquivo ou cole o texto."
                self.awaiting_attachment = True
                logger.info("Painel de arquivo/texto solicitado pelo bot: %s", motivo)
                await self._send_json({
                    "type": "request_file", "message": str(motivo),
                })
                responses.append(
                    types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={
                            "ok": True,
                            "instrucao": (
                                "O painel 'Subir arquivo / Colar texto' foi aberto na "
                                "tela do usuário. AGUARDE o envio sem falar mais nada; "
                                "quando o conteúdo chegar, use-o e continue a entrevista."
                            ),
                        },
                    )
                )
            elif fc.name == "listar_modelos":
                loop = asyncio.get_running_loop()
                modelos = await loop.run_in_executor(None, self.bridge.list_models)
                await self._send_json({
                    "type": "models", "models": modelos,
                })
                resposta = {
                    "modelos": modelos,
                    "instrucao": "Pergunte por voz ao usuário qual modelo usar. "
                                 "Cite os gratuitos primeiro e diga quais são grátis.",
                }
                responses.append(
                    types.FunctionResponse(
                        name=fc.name, id=fc.id, response=resposta
                    )
                )
            elif fc.name == "executar_comando":
                # O material do usuário VAI JUNTO: é este texto que o navegador
                # copia e que o motor UFVAI recebe.
                comando = self._command_with_attachments(args.get("comando", ""))
                self.current_command = comando
                modelo = args.get("modelo") or {}
                # BLOQUEIO: exige que o comando tenha sido apresentado e que o
                # usuário tenha confirmado por voz antes de executar.
                if not self.cmd_presented or not self.user_approved:
                    logger.warning(
                        "executar_comando bloqueado (apresentado=%s, aprovado=%s)",
                        self.cmd_presented, self.user_approved,
                    )
                    await self._send_json({
                        "type": "tool", "name": fc.name, "status": "blocked",
                        "message": "Aguardando sua aprovação: apresente o comando e pergunte ao usuário antes de executar.",
                    })
                    responses.append(
                        types.FunctionResponse(
                            name=fc.name, id=fc.id,
                            response={
                                "erro": "Execução BLOQUEADA. Você DEVE primeiro apresentar o comando entre <<<COMANDO_UFVAI>>> e <<<FIM_COMANDO>>> e perguntar por voz se está aprovado. Só chame esta ferramenta DEPOIS que o usuário responder SIM. Não chame novamente agora."
                            },
                        )
                    )
                    continue
                loop = asyncio.get_running_loop()
                # 1) Abre/reaproveita a sessão real do motor (rápido).
                self.motor_sid = await loop.run_in_executor(
                    None, self.bridge.ensure_session
                )
                if not self.motor_sid:
                    await self._send_json({
                        "type": "tool", "name": fc.name, "status": "blocked",
                        "message": "O motor UFVAI não está acessível agora.",
                    })
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"erro": (
                            "Não foi possível abrir a sessão do motor UFVAI. "
                            "Explique em VOZ, sem inventar, que o envio falhou e "
                            "ofereça tentar de novo. NÃO diga que está em execução."
                        )},
                    ))
                    continue
                # 2) Despacha SEM esperar a resposta: a conversa continua.
                envio = await loop.run_in_executor(
                    None, self.bridge.dispatch, comando, self.motor_sid,
                    modelo or None,
                )
                if not envio.get("ok"):
                    erro = str(envio.get("erro") or "erro desconhecido")
                    logger.warning("Falha ao despachar comando: %s", erro)
                    await self._send_json({
                        "type": "tool", "name": fc.name, "status": "blocked",
                        "message": f"Não foi possível enviar ao UFVAI: {erro}",
                    })
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"erro": (
                            f"Falha ao enviar o comando ao UFVAI ({erro}). "
                            "Explique em VOZ, em uma frase, sem inventar, e "
                            "ofereça tentar novamente. NÃO diga que está em execução."
                        )},
                    ))
                    continue
                # Nova execução exige nova confirmação (modo acompanhamento).
                self.user_approved = False
                self._exec_msg_id = str(envio.get("msg_id") or "")
                self._exec_inicio = time.time()
                self._conclusao_anunciada = False
                # 3) Manda o navegador copiar o comando automaticamente.
                await self._send_json({
                    "type": "execute_command",
                    "command": comando,
                    "model": modelo,
                })
                nome_modelo = modelo.get("name") or modelo.get("id") or "padrão"
                await self._send_json({
                    "type": "tool", "name": fc.name, "status": "running",
                    "message": f"Executando no UFVAI com o modelo {nome_modelo}…",
                })
                # 4) Aviso imediato na tela (a fala vem na FunctionResponse).
                await self._send_json({
                    "type": "final_status",
                    "message": (
                        "Pronto — seu comando já está em execução no UFVAI. "
                        "Você pode fechar esta janela e acompanhar tudo direto "
                        "no UFVAI, ou continuar conversando comigo: vou seguir "
                        "te atualizando sobre o que está acontecendo no motor."
                    ),
                })
                # 5) Acompanhamento em segundo plano: NUNCA bloqueia a conversa.
                self._garantir_monitor(session)
                desde = self._exec_inicio
                self._result_task = asyncio.create_task(
                    self._coletar_resultado(session, self.motor_sid,
                                            self._exec_msg_id, desde)
                )
                self._result_tasks.add(self._result_task)
                self._result_task.add_done_callback(self._result_tasks.discard)
                # 6) Responde à tool AGORA para o modelo falar a regra 11 e
                #    seguir conversando enquanto o motor trabalha.
                responses.append(
                    types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={
                            "result": (
                                "Comando copiado e ENVIADO ao UFVAI"
                                + (f", com {len(self.attachments)} arquivo(s)/texto(s) "
                                   "anexado(s) pelo usuário" if self.attachments else "")
                                + ". "
                                "DIGA ao usuário em VOZ, AGORA, exatamente a "
                                "mensagem da regra 11 (sem ler o ✅): já em "
                                "execução; ele pode FECHAR A JANELA e acompanhar "
                                "no UFVAI OU continuar conversando recebendo "
                                "atualizações. NÃO encerre a conversa e NÃO diga "
                                "que terminou. Depois continue ouvindo e "
                                "respondendo normalmente."
                            ),
                            "detalhe_interno": "Prompt despachado; acompanhamento "
                                               "em segundo plano.",
                        },
                    )
                )
            elif fc.name == "consultar_andamento":
                sid = self.motor_sid
                loop = asyncio.get_running_loop()
                info = await loop.run_in_executor(None, self.bridge.andamento, sid)
                resumo = str(info.get("resumo") or "")
                await self._send_json({"type": "motor_update", "message": resumo})
                responses.append(types.FunctionResponse(
                    name=fc.name, id=fc.id,
                    response={
                        "ok": bool(info.get("ok")),
                        "resumo": resumo,
                        "instrucao": (
                            "Narre em VOZ, em UMA frase curta, APENAS este resumo. "
                            "Não invente progresso, arquivos, resultados ou números."
                        ),
                    },
                ))
            elif fc.name == "enfileirar_ajuste":
                ajuste = str(args.get("comando") or "")
                if not self.ajuste_pendente or not self.ajuste_aprovado or not ajuste:
                    logger.warning("enfileirar_ajuste BLOQUEADO (sem confirmação do usuário).")
                    await self._send_json({
                        "type": "tool", "name": fc.name, "status": "blocked",
                        "message": "Ajuste aguardando sua confirmação por voz.",
                    })
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"ok": False, "erro": (
                            "Envio BLOQUEADO. Antes de enfileirar, apresente o ajuste "
                            "com apresentar_comando, repita-o por voz e PERGUNTE se "
                            "está aprovado. Só chame esta ferramenta DEPOIS de ouvir "
                            "a confirmação explícita do usuário."
                        )},
                    ))
                    continue
                loop = asyncio.get_running_loop()
                res = await loop.run_in_executor(
                    None, self.bridge.enqueue, ajuste, self.motor_sid
                )
                ok = bool(res.get("ok"))
                queued = bool(res.get("queued"))
                await self._send_json({
                    "type": "tool", "name": fc.name,
                    "status": "done" if ok else "blocked",
                    "message": (
                        "Ajuste inserido na fila do assistente UFVAI."
                        + (" O assistente está ocupado; o ajuste será "
                           "executado ao fim do turno atual." if queued else "")
                        if ok else ("Não foi possível enfileirar: "
                                    + str(res.get("erro") or "erro desconhecido"))
                    ),
                })
                if ok:
                    self.ajuste_pendente = ""
                    self.ajuste_aprovado = False
                responses.append(types.FunctionResponse(
                    name=fc.name, id=fc.id,
                    response={
                        "ok": ok,
                        "erro": res.get("erro") or "",
                        "instrucao": (
                            "Diga em VOZ, em uma frase curta, que o ajuste foi "
                            "inserido na fila do assistente UFVAI"
                            + (" e que será executado ao fim do turno atual"
                               if queued else "")
                            + ", e que você continua acompanhando. Não invente nada."
                            if ok else "Explique em VOZ, sem inventar, que não foi "
                                       "possível enfileirar e ofereça tentar de novo."
                        ),
                    },
                ))
            elif fc.name == "consultar_ufvai":
                pergunta = self._command_with_attachments(
                    args.get("pergunta", ""), tipo="pedido"
                )
                await self._send_json(
                    {"type": "tool", "name": fc.name, "status": "running"}
                )
                loop = asyncio.get_running_loop()
                # Também não bloqueia a conversa: despacha e entrega depois.
                self.motor_sid = await loop.run_in_executor(
                    None, self.bridge.ensure_session
                )
                envio = await loop.run_in_executor(
                    None, self.bridge.dispatch, pergunta, self.motor_sid, None
                )
                if not envio.get("ok"):
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"erro": (
                            "Não foi possível consultar o UFVAI agora. "
                            "Explique em VOZ, sem inventar."
                        )},
                    ))
                else:
                    inicio = time.time()
                    if self._consulta_task is None or self._consulta_task.done():
                        self._consulta_task = asyncio.create_task(
                            self._entregar_consulta(
                                session, str(envio.get("sid") or self.motor_sid),
                                str(envio.get("msg_id") or ""), inicio,
                            )
                        )
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"result": (
                            "Consulta ENVIADA ao UFVAI; a resposta chegará em "
                            "instantes. Diga ao usuário, em VOZ, que está "
                            "consultando e que avisa assim que a resposta "
                            "chegar. NÃO invente a resposta e NÃO encerre a "
                            "conversa."
                        )},
                    ))
            elif fc.name == "verificar_sessao_voz":
                loop = asyncio.get_running_loop()
                info = await loop.run_in_executor(None, self.bridge.verificar_sessao_voz)
                if info.get("ok") and info.get("encontrada"):
                    self.sessao_voz_encontrada = info
                resumo = str(info.get("resumo") or
                             "Não foi possível consultar as sessões do motor UFVAI agora.")
                await self._send_json({
                    "type": "sessao_voz",
                    "titulo": str(info.get("titulo") or ""),
                    "sid": str(info.get("sid") or ""),
                    "ativa": bool(info.get("ativa")),
                    "resumo": resumo,
                })
                instrucao = (
                    "Narre em VOZ, em UMA frase curta, APENAS este resumo, "
                    "sem inventar nada."
                )
                if info.get("ok") and info.get("ativa") and not self.sessao_voz_escolha:
                    instrucao += (
                        " Depois pergunte ao usuário, em UMA pergunta e esperando "
                        "a resposta: quer MONITORAR a sessão corrente ou INICIAR "
                        "UMA NOVA? Ao ouvir a resposta, chame escolher_sessao_voz."
                    )
                responses.append(types.FunctionResponse(
                    name=fc.name, id=fc.id,
                    response={"ok": bool(info.get("ok")), "resumo": resumo,
                              "instrucao": instrucao},
                ))
            elif fc.name == "escolher_sessao_voz":
                acao = str(args.get("acao") or "").strip().lower()
                if acao not in ("monitorar", "nova"):
                    await self._send_json({
                        "type": "tool", "name": fc.name, "status": "blocked",
                        "message": "Escolha inválida — pergunte ao usuário e repita.",
                    })
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"erro": (
                            "Escolha inválida. Pergunte NOVAMENTE por VOZ ao "
                            "usuário se quer monitorar a sessão corrente ou "
                            "iniciar uma nova. Só chame esta ferramenta depois "
                            "da resposta, com 'monitorar' ou 'nova'."
                        )},
                    ))
                    continue
                loop = asyncio.get_running_loop()
                if acao == "monitorar":
                    sid = str((self.sessao_voz_encontrada or {}).get("sid") or "")
                    res = await loop.run_in_executor(
                        None, self.bridge.monitorar_sessao, sid
                    )
                else:
                    res = await loop.run_in_executor(
                        None, self.bridge.criar_sessao_voz
                    )
                if not res.get("ok"):
                    erro = str(res.get("erro") or "erro desconhecido")
                    await self._send_json({
                        "type": "tool", "name": fc.name, "status": "blocked",
                        "message": f"Não foi possível aplicar a escolha: {erro}",
                    })
                    responses.append(types.FunctionResponse(
                        name=fc.name, id=fc.id,
                        response={"ok": False, "erro": (
                            "Não foi possível aplicar a escolha (" + erro + "). "
                            "Explique em VOZ, sem inventar, e ofereça tentar "
                            "de novo. Não diga que está monitorando."
                        )},
                    ))
                    continue
                self.motor_sid = str(res.get("sid") or "")
                self.sessao_voz_escolha = acao
                self._conclusao_anunciada = False
                await self._send_json({
                    "type": "sessao_voz_escolhida", "acao": acao,
                    "titulo": str(res.get("titulo") or ""),
                    "sid": self.motor_sid,
                })
                if acao == "monitorar":
                    self._garantir_monitor(session)
                    andamento = await loop.run_in_executor(
                        None, self.bridge.andamento, self.motor_sid
                    )
                    resumo = str(andamento.get("resumo") or "")
                    historico = await loop.run_in_executor(
                        None, self.bridge.resumir_sessao, self.motor_sid
                    )
                    texto_hist = str(historico.get("resumo") or "")
                    if resumo:
                        await self._send_json({
                            "type": "motor_update", "message": resumo,
                        })
                    if texto_hist:
                        await self._send_json({
                            "type": "sessao_resumo", "sid": self.motor_sid,
                            "resumo": texto_hist,
                            "ok": bool(historico.get("ok")),
                        })
                    partes = [
                        "Diga em VOZ, em UMA frase curta, que vai acompanhar a "
                        "sessão corrente. Depois OFFEREÇA ao usuário, em até "
                        "DUAS frases curtas, um RESUMO do que já aconteceu na "
                        "sessão, usando SOMENTE os dados abaixo e sem inventar "
                        "nada."
                    ]
                    if texto_hist:
                        partes.append("DADOS REAIS DA SESSÃO: " + texto_hist)
                    else:
                        partes.append(
                            "Não foi possível ler resultados registrados: diga "
                            "isso com clareza e não invente nada."
                        )
                    if resumo:
                        partes.append("Estado atual: " + resumo)
                    partes.append(
                        "No fim, pergunte se ele quer detalhar algum ponto e "
                        "continue conversando normalmente."
                    )
                    instrucao = " | ".join(partes)
                else:
                    instrucao = (
                        "Diga em VOZ, em UMA frase curta, que uma NOVA sessão "
                        "de voz foi iniciada"
                        + (" (" + str(res.get("titulo") or "") + ")"
                           if res.get("titulo") else "")
                        + ". Os próximos comandos irão para essa nova sessão. "
                          "Não invente nada e continue conversando."
                    )
                responses.append(types.FunctionResponse(
                    name=fc.name, id=fc.id,
                    response={"ok": True, "acao": acao, "sid": self.motor_sid,
                              "instrucao": instrucao},
                ))
        if responses:
            await session.send_tool_response(function_responses=responses)

    async def _verificar_sessao_inicial(self, session):
        """No início da conversa, procura sessão 'Assistente de voz (...)'.

        Se ela estiver ativa, a tela recebe os dados reais e o modelo é
        instruído a PERGUNTAR ao usuário (por voz, uma frase) se prefere
        monitorar a sessão corrente ou iniciar uma nova. A escolha é dele:
        o código apenas aplica o que o modelo informar via ferramenta.
        """
        try:
            loop = asyncio.get_running_loop()
            info = await loop.run_in_executor(None, self.bridge.verificar_sessao_voz)
            if self._closed or not info.get("ok"):
                return
            if not info.get("encontrada") or not info.get("ativa"):
                return
            self.sessao_voz_encontrada = info
            await self._send_json({
                "type": "sessao_voz",
                "titulo": str(info.get("titulo") or ""),
                "sid": str(info.get("sid") or ""),
                "ativa": True,
                "resumo": str(info.get("resumo") or ""),
            })
            await self._narrar(session, (
                "[VERIFICAÇÃO AUTOMÁTICA DO UFVAI — não é fala do usuário] "
                + str(info.get("resumo") or "")
                + " | Pergunte em VOZ, em UMA frase curta, se o usuário quer "
                  "MONITORAR esta sessão corrente ou INICIAR UMA NOVA sessão. "
                  "Espere a resposta dele; só depois chame escolher_sessao_voz "
                  "com 'monitorar' ou 'nova' conforme o que ele responder. "
                  "Não escolha por ele e não invente nenhum dado."
            ))
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Verificação inicial de sessão de voz falhou: %s", exc)

    def _garantir_monitor(self, session):
        """Garante UM monitor de andamento por sessão (não duplica tarefas)."""
        if self.motor_sid and (
            self._monitor_task is None or self._monitor_task.done()
        ):
            self._monitor_task = asyncio.create_task(
                self._monitor_motor(session, self.motor_sid)
            )

    async def _narrar(self, session, texto: str):
        """Injeta no modelo um texto factual para ser falado (sem inventar)."""
        if self._closed:
            return
        try:
            await session.send_client_content(
                turns=types.Content(
                    role="user", parts=[types.Part(text=texto)]
                ),
                turn_complete=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Nao foi possível narrar atualização: %s", exc)

    async def _aguardar_texto(self, sid: str, msg_id: str, desde: float) -> str:
        """Aguarda o texto final em fatias curtas (cancelável ao fechar)."""
        loop = asyncio.get_running_loop()
        for _ in range(30):  # ~1 h no total
            if self._closed:
                return ""
            texto = await loop.run_in_executor(
                None, self.bridge.wait_result, sid, msg_id, 120, 2.0, desde,
            )
            if self._closed:
                return ""
            if texto:
                return texto
        return ""

    async def _coletar_resultado(self, session, sid: str, msg_id: str,
                                 desde: float):
        """Espera a conclusão em segundo plano e avisa a tela e a voz.

        Não reenvia o prompt nem bloqueia `_downstream`: enquanto isto roda,
        o usuário continua conversando normalmente.
        """
        try:
            texto = await self._aguardar_texto(sid, msg_id, desde)
            if not texto or self._closed:
                if not self._closed:
                    await self._send_json({
                        "type": "motor_update",
                        "message": "O motor ainda está trabalhando; sigo acompanhando.",
                    })
                return
            await self._send_json({
                "type": "command_result", "result": texto,
            })
            await self._send_json({
                "type": "tool", "name": "executar_comando",
                "status": "done",
                "message": "O motor concluiu o comando.",
            })
            self._conclusao_anunciada = True
            # Dá tempo de o modelo terminar de falar a mensagem da regra 11
            # antes de narrar a conclusão (evita atropelar a fala).
            espera = 12.0 - (time.time() - desde)
            if espera > 0:
                await asyncio.sleep(espera)
            if self._closed:
                return
            trecho = " ".join(texto.split())[:600]
            await self._narrar(session, (
                "[ATUALIZAÇÃO AUTOMÁTICA DO MOTOR UFVAI — não é fala "
                "do usuário] O comando terminou. Resposta final "
                f"registrada: {trecho} | Avise em VOZ, em UMA frase "
                "curta, que o comando foi concluído e resuma apenas o "
                "que está escrito acima. Não invente nada e não faça "
                "perguntas."
            ))
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Coleta do resultado encerrada: %s", exc)

    async def _entregar_consulta(self, session, sid: str, msg_id: str,
                                 desde: float):
        """Entrega, em segundo plano, a resposta de ``consultar_ufvai``."""
        try:
            texto = await self._aguardar_texto(sid, msg_id, desde)
            if not texto or self._closed:
                if not self._closed:
                    await self._send_json({
                        "type": "motor_update",
                        "message": "A consulta ao UFVAI continua em andamento.",
                    })
                return
            await self._send_json({
                "type": "motor_update",
                "message": "A consulta ao UFVAI terminou.",
            })
            trecho = " ".join(texto.split())[:600]
            await self._narrar(session, (
                "[ATUALIZAÇÃO AUTOMÁTICA DO MOTOR UFVAI — não é fala do "
                f"usuário] A consulta terminou. Resposta: {trecho} | Narre em "
                "VOZ, em UMA frase curta, apenas o que está escrito acima. "
                "Não invente nada."
            ))
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Entrega da consulta encerrada: %s", exc)

    async def _monitor_motor(self, session, sid: str):
        """v0.7.13 item 2: narra em voz o andamento REAL do motor.

        Nao inventa nada: so repassa o resumo factual de UFVAIBridge.andamento().
        Envia sempre o resumo para a tela (motor_update) e so injeta no modelo,
        para ser FALADO, quando ha mudanca real e respeitando um intervalo
        minimo — evita falas repetitivas e nao encerra a conversa.
        """
        intervalo = max(10, int(os.environ.get("UFVAI_LIVE_MONITOR_INTERVAL", "20")))
        ultimo = ""
        ultimo_ui = ""
        # Não fala em cima da mensagem da regra 11: a primeira narração só é
        # permitida depois de ~45 s de acompanhamento.
        falou_em = asyncio.get_running_loop().time()
        try:
            while not self._closed:
                await asyncio.sleep(intervalo)
                if self._closed or not sid:
                    return
                loop = asyncio.get_running_loop()
                info = await loop.run_in_executor(None, self.bridge.andamento, sid)
                resumo = str(info.get("resumo") or "")
                if not resumo:
                    continue
                if resumo != ultimo_ui:
                    ultimo_ui = resumo
                    await self._send_json({"type": "motor_update", "message": resumo})
                agora = loop.time()
                if self._conclusao_anunciada:
                    # A conclusão já foi narrada por _coletar_resultado.
                    ultimo = resumo
                    continue
                if resumo != ultimo and (agora - falou_em) >= max(45, intervalo * 2):
                    falou_em = agora
                    ultimo = resumo
                    await self._narrar(session, (
                        "[ATUALIZAÇÃO AUTOMÁTICA DO MOTOR UFVAI — "
                        "não é fala do usuário] " + resumo
                        + " | Narre APENAS isso em UMA frase curta, "
                          "em português, sem inventar nada e sem "
                          "fazer perguntas. Se não houver novidade, diga "
                          "apenas que segue acompanhando."
                    ))
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Monitor do motor encerrado: %s", exc)

    async def _send_json(self, payload: dict):
        if self._closed:
            return
        try:
            await self.ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Falha ao enviar ao cliente: %s", exc)
            self._closed = True

    async def close(self):
        self._closed = True
        tarefas = {self._monitor_task, self._consulta_task, self._result_task}
        tarefas.update(self._result_tasks)
        for tarefa in tarefas:
            if tarefa and not tarefa.done():
                tarefa.cancel()
        try:
            await self.ws.close()
        except Exception:  # noqa: BLE001
            pass
