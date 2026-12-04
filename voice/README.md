# 🎙️ UFVAI Voz — Assistente Local LFM3-Omni-2B

Este módulo adiciona capacidades de **voz** ao UFVAI usando o modelo omni-modal
[LiquidAI/LFM3-Omni-2B](https://huggingface.co/LiquidAI/LFM3-Omni-2B).
Ele roda **localmente** (CPU ou GPU), sem enviar seu áudio para APIs de nuvem.

## O que foi implementado

1. **Motor de Voz (`engine.py`)** — carrega o LFM3-Omni-2B via Hugging Face Transformers.
   Suporta ASR (transcrição), TTS (síntese 24 kHz) e chat local.
2. **Ponte UFVAI (`bridge.py`)** — conecta o assistente ao motor OpenCode do UFVAI,
   permitindo que comandos de voz acionem pesquisas reais (IBGE, DataSUS, papers).
3. **Servidor Web (`server.py`)** — API FastAPI na porta **8010**, com CORS habilitado
   para integração direta com a interface principal do UFVAI.
4. **Interface Integrada** — a web UI do UFVAI (`pesquisai/webui/`) ganhou um botão
   de microfone 🎤 na caixa de texto. O áudio é transcrito localmente e inserido no chat.
5. **Fine-tuning LoRA (`finetune/`)** — script de SFT para alinhar o modelo ao papel
   de assistente científico rigoroso (sem inventar dados ou referências).

## Como usar

### 1. Inicie o servidor de voz
```bash
cd agentes/lfm3-voz
python3 server.py
```
*Na primeira execução, o modelo (4 GB) é baixado automaticamente para `./model`.*

### 2. Abra a interface do UFVAI
Acesse a interface web normal do UFVAI (porta 8001/8002). Um ícone de **microfone**
aparecerá ao lado do campo de texto. Clique nele (ou pressione `Ctrl+M`), fale
sua pergunta e clique em parar. O texto será transcrito e preenchido no chat.

### 3. Interface dedicada (opcional)
Se preferir uma interface só de voz, acesse `http://127.0.0.1:8010`.

### Instalação via `.deb` (offline)

O pacote já inclui `voice/`, mas **não** inclui as bibliotecas Python de voz
(em especial `torch`, que é grande). Se ao clicar no microfone aparecer
"O servidor de voz não pôde ser iniciado automaticamente", instale as
dependências **uma vez**, com rede disponível:

```bash
python3 -m pip install -r /opt/pesquisai/voice/requirements.txt
ufvai --doctor
```

O `ufvai --doctor` agora verifica também `fastapi`, `uvicorn`, `numpy`,
`soundfile`, `torch` e `google-genai`. A causa real da falha é devolvida pela
interface e gravada em `~/PesquisAI/logs/voice-server.log`.

## Conversa ao vivo (grill-me)

A página `/voz/live` conduz uma entrevista falada: uma pergunta por vez, até
montar um **comando** completo para o UFVAI (nunca use a palavra "prompt").
Ao final, a assistente pergunta por voz qual modelo usar e se o comando está
aprovado; com a confirmação, ele é copiado e executado automaticamente.

Após o envio, a assistente **sempre** encerra dizendo em voz alta que o comando
já está em execução e que basta aguardar e conferir os resultados na pasta
**PesquisAI do Google Drive**. O mesmo aviso aparece na tela via evento
`final_status`, mesmo que a fala seja interrompida.

### Envio de arquivo ou texto (quando a assistente pedir)

Se a entrevista exigir um material que não pode ser falado (planilha,
documento, tabela, lista de dados, código), a assistente chama a ferramenta
`solicitar_arquivo`. Só então aparece, na tela, o painel **"Envie seu arquivo
ou cole o texto"**, com os botões **📎 Subir arquivo** e **📝 Colar texto**.
O painel **nunca** aparece espontaneamente — ele depende do pedido explícito
do bot (evento `request_file`).

- Arquivos até **5 MB**: o navegador lê o conteúdo e o envia pelo WebSocket;
  o servidor extrai texto de `.txt/.csv/.json/.md`, `.pdf`, `.docx` e
  `.xlsx/.xlsm` (extratores opcionais) e repassa ao Gemini como material do
  usuário. Se a extração falhar, a assistente pede para colar o texto — nunca
  inventa conteúdo.
- Texto colado: enviado diretamente como `texto-colar.txt`.
- O conteúdo é truncado em 60.000 caracteres para caber na sessão ao vivo.
- **O material vai junto com o comando:** ao apresentar/executar o comando, o
  servidor anexa cada arquivo/texto em um bloco
  `=== ANEXO n — MATERIAL FORNECIDO PELO USUÁRIO ===`. Esse texto é o que
  aparece no cartão, o que é copiado para a área de transferência e o que é
  enviado ao motor UFVAI (`bridge.ask`) — inclusive em `consultar_ufvai`.
  O anexo nunca fica restrito à conversa com a assistente de voz.
- O botão *Cancelar* apenas fecha o painel e avisa a assistente, sem enviar
  nenhum dado.

## Fine-tuning

O script `finetune/train.py` aplica adaptadores **LoRA** no backbone de linguagem.
O dataset (`finetune/dataset.jsonl`) ensina o modelo a:
- Identificar-se como assistente do UFVAI.
- Recusar a invenção de referências ou dados (política zero-fabricação).
- Explicar como acionar as skills do UFVAI.

Para retreinar:
```bash
cd finetune
python3 train.py --max-steps 16
```
O adaptador é salvo em `./adapter` e carregado automaticamente pelo `engine.py`
na próxima inicialização do servidor.

## Limitações técnicas

- **Hardware:** em CPU (float32), o modelo exige ~9 GB de RAM. Recomenda-se GPU
  para inferência em tempo real mais fluida.
- **Licença:** LFM Open License v1.0 (Liquid AI).
- **Integridade:** o assistente de voz **não substitui** a validação humana.
  Todas as respostas científicas devem ser conferidas na interface principal.

---

## v0.7.13 — conversa ao vivo (04/12/2026)

Itens implementados sobre a base 0.7.12 (GitHub `32901d8`):

1. **Anti-eco independente de navegador** (`static/live.html`): além de
   `echoCancellation`/`noiseSuppression`/`autoGainControl` (com `applyConstraints`
   e verificação via `getSettings()`), o microfone é **desligado** enquanto o
   assistente fala e por mais 300 ms após o último chunk de TTS. Isso cobre os
   navegadores em que o cancelamento de eco nativo falha e interrompia a conversa.
2. **Acompanhamento após o comando** (`live.py` + `bridge.py`): a conversa **não
   é encerrada**. O despacho é **não bloqueante** (`dispatch` retorna na hora;
   `wait_result` roda em segundo plano), então a `FunctionResponse` chega ao
   modelo imediatamente e ele fala a mensagem de envio. Um monitor consulta
   `webapi.session`/`messages`/`pending_permissions` e envia `motor_update` à
   tela; quando há mudança real, injeta no modelo um resumo **factual** para ser
   narrado em voz. Nova tool `consultar_andamento` para quando o usuário perguntar.
3. **Aviso no envio** (`live.py`, regra 11): a voz diz, **exatamente**, que o
   usuário pode **fechar a janela e acompanhar no UFVAI** ou **continuar
   conversando recebendo atualizações** — e a conversa segue fluida.
4. **Ajustes com confirmação** (`live.py`, regra 13 + tool `enfileirar_ajuste`):
   se o usuário detectar algo durante o acompanhamento, o agente repete o ajuste,
   pergunta se está aprovado e **somente após confirmação** insere o prompt na
   **fila do assistente UFVAI** via `webapi.send_prompt`. Se o assistente estiver
   ocupado, o próprio motor guarda o prompt no inbox (`session.inbox.enqueued`) e
   o executa ao fim do turno, sem interromper o que já está rodando.

> ✅ **Validação segura (04/12/2026):** `py_compile` OK; `pytest` focado
> **31 passed** (`test_v0713_voice`, `test_voice_file_request`,
> `test_v0712_voice`, `test_version_sync`); `validar_seguro.py` **61/61**;
> simulação de `executar_comando` com bridge falso que demora 5 s retornou em
> **0,036 s**. Nada do Colab foi encerrado ou reiniciado. O teste funcional
> real com o Gemini Live no navegador segue pendente.
