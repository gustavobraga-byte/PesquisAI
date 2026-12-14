# UFVAI Retry

Plugin do servidor (OpenCode V2) que intercepta o hook `retry` e decide o que
fazer quando um modelo falha.

- **Cota/limite de taxa** (HTTP 429/503, `quota`, `rate limit`,
  `RESOURCE_EXHAUSTED`): espera a janela do provedor (~62 s, ou o
  `retry in …` da mensagem) antes de tentar de novo; desiste após
  `maxAttempts` (padrão 8).
- **Sobrecarga momentânea** (`high demand`, `overloaded`): espera curta (5 s).
- **Falha dura** (401/402/403/404, `unauthorized`, `insufficient credits`,
  `model unavailable`, `unsupported`): troca de modelo na hora.
- **Cadeia de fallback (v0.7.13, sem bump)**: depois de `switchAfter`
  tentativas (padrão 5) no mesmo modelo — ou imediatamente, em falha dura —,
  troca o modelo da sessão para o próximo da cadeia e repete a requisição.
  Ordem: modelo atual → cadeia de `~/.config/opencode/ufvai-model-chain.json`
  (escrito por `pesquisai/model_policy.py`; pode ser trocado por
  `UFVAI_MODEL_CHAIN_FILE`) → `opencode/big-pickle` →
  `google/gemini-flash-lite-latest` → modelos gratuitos do catálogo do motor
  (`ctx.model.list()`, custo zero). Um modelo que já falhou na sessão não é
  escolhido de novo; depois de uma troca, falhas de cota/sobrecarga esperam
  90 s antes de trocar outra vez; no máximo `maxSwitches` (6) trocas por sessão.
- Opções: `{ "delayMs": 62000, "maxAttempts": 8, "switchAfter": 5,
  "maxSwitches": 6, "chain": ["opencode/big-pickle", "google/gemini-flash-lite-latest"],
  "chainFile": "/caminho/ufvai-model-chain.json" }` na entrada de `plugins`, ou
  `UFVAI_RETRY_DELAY_MS`, `UFVAI_RETRY_MAX_ATTEMPTS`,
  `UFVAI_RETRY_SWITCH_AFTER`, `UFVAI_RETRY_MAX_SWITCHES`, `UFVAI_RETRY_CHAIN`,
  `UFVAI_MODEL_CHAIN_FILE`.
- Erros que não são de cota, sobrecarga nem falha dura: o motor decide.
