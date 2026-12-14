// SPDX-License-Identifier: MIT
// index.js — UFVAI Retry (v0.7.10 → v0.7.13, sem bump)
//
// Política de retry + CADEIA DE FALLBACK de modelos.
//
// v0.7.10: o plano gratuito do Google limita a cota POR MINUTO (ex.: 250k
// tokens de entrada/min). O retry padrão do motor recomeça em segundos e bate
// na mesma janela; este plugin intercepta o hook `retry` e, para 429/503 ou
// mensagens de cota, espera a janela do provedor antes da próxima tentativa.
//
// v0.7.13 (sem bump): o pedido do autor passou a ser "o modelo padrão quando
// abre, se o usuário não selecionar um modelo preferido, deve ser o big pickle
// com fallback para o gemini-flash-lite-latest e depois os gratuitos que
// tiverem disponíveis". Aqui isso vira a CADEIA de fallback em tempo de
// execução: quando o modelo da sessão falha, o plugin troca para o próximo da
// cadeia (nunca para um que já falhou na mesma sessão) e repete a requisição.
//
// Ordem dos candidatos: modelo atual → cadeia do arquivo
// `~/.config/opencode/ufvai-model-chain.json` (escrito por
// `pesquisai/model_policy.py`; pode ser trocado por `UFVAI_MODEL_CHAIN_FILE`)
// → modelos gratuitos do catálogo do motor (`ctx.model.list()`, custo zero).
//
// Opções (entrada de `plugins` ou ambiente):
//   delayMs       — espera padrão quando a mensagem não informa (62 s)
//   maxAttempts   — tentativa máxima antes de desistir (8)
//   switchAfter   — tentativas no modelo atual antes do fallback (5)
//   maxSwitches   — trocas de modelo por sessão (6)
//   chain         — lista de modelos (provedor/modelo) para o fallback
//   fallbackModel — modelo extra de reserva (compatibilidade v0.7.10)
//
// Ambiente: UFVAI_RETRY_DELAY_MS, UFVAI_RETRY_MAX_ATTEMPTS,
//           UFVAI_RETRY_SWITCH_AFTER, UFVAI_RETRY_MAX_SWITCHES,
//           UFVAI_RETRY_CHAIN, UFVAI_RETRY_FALLBACK, UFVAI_MODEL_CHAIN_FILE.

export const PLUGIN_ID = "ufvai.retry"

// Cadeia padrão quando não há arquivo nem opção (espelha AUTO_HEAD de
// `pesquisai/model_policy.py`).
export const DEFAULT_CHAIN = ["opencode/big-pickle", "google/gemini-flash-lite-latest"]

// Só a mensagem de cota/limite por minuto merece a espera de 1 minuto.
// Outros 429/503 (ex.: "Too many requests", "overloaded") seguem o retry
// padrão do motor — este plugin não os atrasa.
const QUOTA_RE =
  /quota|RESOURCE_EXHAUSTED|exceeded your current quota|rate.?limit|free_tier|per.?minute/i

// Sobrecarga momentânea (503/"high demand") não é cota: espera curta.
const DEMAND_RE =
  /high demand|overload|temporarily|try again later|service unavailable|capacity/i

// Falhas que NÃO melhoram esperando no mesmo modelo: autenticação, créditos,
// modelo indisponível ou capacidade não suportada → troca imediata.
const HARD_RE =
  /unauthori[sz]ed|invalid api key|api key not valid|permission denied|forbidden|insufficient|credit|balance|payment|billing|model unavailable|not found|does not exist|unknown model|unsupported|no such model/i
const HARD_STATUS = new Set([401, 402, 403, 404])

const RETRY_IN_RE =
  /(?:retry|try again)[^0-9]{0,48}?([0-9]+(?:\.[0-9]+)?)\s*(ms|s|sec|secs|seconds|m|min)\b/i

const PROVIDER_ORDER = ["opencode", "opencode-go", "openrouter", "nvidia", "google"]

function clamp(value, lo, hi) {
  return Math.min(Math.max(value, lo), hi)
}

function selector(ref) {
  const text = String(ref || "").trim()
  const cut = text.indexOf("/")
  if (cut <= 0) return undefined
  const id = text.slice(cut + 1).split("#")[0]
  if (!id) return undefined
  return { providerID: text.slice(0, cut), id }
}

function refOf(model) {
  if (!model) return ""
  return `${model.providerID}/${model.id}`
}

function delayFor(message, fallbackMs) {
  const match = String(message || "").match(RETRY_IN_RE)
  if (!match) return clamp(fallbackMs, 5_000, 180_000)
  const n = Number(match[1])
  const unit = String(match[2] || "s").toLowerCase()
  const ms = unit === "ms" ? n : unit.startsWith("m") ? n * 60_000 : n * 1_000
  // +3 s de folga para a janela virar de fato.
  return clamp(ms + 3_000, 5_000, 180_000)
}

function parseList(value) {
  if (Array.isArray(value)) return value.map((item) => String(item || "").trim()).filter(Boolean)
  return String(value || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean)
}

function dedupe(list) {
  const seen = new Set()
  const out = []
  for (const item of list) {
    const ref = String(item || "").split("#")[0].trim()
    if (!ref || ref.indexOf("/") <= 0 || seen.has(ref)) continue
    seen.add(ref)
    out.push(ref)
  }
  return out
}

function isFreeModel(model) {
  if (!model || model.enabled === false) return false
  if (model.status && model.status !== "active") return false
  const cost = model.cost
  if (!Array.isArray(cost) || cost.length === 0) return false
  return cost.every((tier) => Number(tier?.input || 0) === 0 && Number(tier?.output || 0) === 0)
}

function freeRank(ref) {
  const provider = ref.slice(0, ref.indexOf("/"))
  const rank = PROVIDER_ORDER.indexOf(provider)
  return [rank === -1 ? PROVIDER_ORDER.length : rank, ref]
}

export default {
  id: PLUGIN_ID,
  async setup(ctx) {
    const options = ctx?.options && typeof ctx.options === "object" ? ctx.options : {}
    const fallbackMs = Number(options.delayMs || process.env.UFVAI_RETRY_DELAY_MS || 62_000)
    const maxAttempts = Number(options.maxAttempts || process.env.UFVAI_RETRY_MAX_ATTEMPTS || 8)
    const switchAfter = Number(options.switchAfter || process.env.UFVAI_RETRY_SWITCH_AFTER || 5)
    const maxSwitches = Number(options.maxSwitches || process.env.UFVAI_RETRY_MAX_SWITCHES || 6)
    const demandMs = Number(options.demandDelayMs || process.env.UFVAI_RETRY_DEMAND_MS || 5_000)
    const legacyFallback = String(
      options.fallbackModel || process.env.UFVAI_RETRY_FALLBACK || "",
    ).trim()

    // Leitura do arquivo da cadeia (escrito pelo Python). Sem `node:fs` o
    // plugin segue só com opções/ambiente e com o catálogo do motor.
    let readFileSync = null
    try {
      ({ readFileSync } = await import("node:fs"))
    } catch {
      readFileSync = null
    }
    const chainFile = String(
      options.chainFile ||
        process.env.UFVAI_MODEL_CHAIN_FILE ||
        `${process.env.HOME || process.env.USERPROFILE || ""}/.config/opencode/ufvai-model-chain.json`,
    )
    let chainCache = { ts: 0, list: [] }
    function fileChain() {
      const now = Date.now()
      if (now - chainCache.ts < 5_000) return chainCache.list
      let list = []
      if (readFileSync && chainFile) {
        try {
          const data = JSON.parse(readFileSync(chainFile, "utf8"))
          if (Array.isArray(data?.chain)) list = data.chain.map((item) => String(item))
        } catch {
          list = []
        }
      }
      chainCache = { ts: now, list }
      return list
    }

    let freeCache = { ts: 0, list: [] }
    async function freeModels() {
      const now = Date.now()
      if (now - freeCache.ts < 60_000) return freeCache.list
      let list = []
      try {
        const models = (await ctx?.model?.list?.()) || []
        list = models
          .filter(isFreeModel)
          .map((model) => `${model.providerID}/${model.id}`)
          .sort((a, b) => {
            const ra = freeRank(a)
            const rb = freeRank(b)
            return ra[0] - rb[0] || (ra[1] < rb[1] ? -1 : ra[1] > rb[1] ? 1 : 0)
          })
      } catch {
        list = []
      }
      freeCache = { ts: now, list }
      return list
    }

    // Estado por sessão: modelos que já falharam e quantas trocas houve.
    const failed = new Map() // sessionID -> Set(ref)
    const switches = new Map() // sessionID -> total de trocas
    const switchedAt = new Map() // sessionID -> timestamp da última troca
    // Depois de uma troca, falhas de cota/sobrecarga ESPERAM no modelo novo
    // antes de trocar de novo (evita cascata instantânea pela cadeia). Falhas
    // duras (auth/créditos/indisponível) não respeitam esta janela.
    const COOLDOWN_MS = 90_000
    const cooled = (sessionID) => Date.now() - (switchedAt.get(sessionID) || 0) >= COOLDOWN_MS

    async function nextCandidate(sessionID, current) {
      const bad = failed.get(sessionID) || new Set()
      const order = dedupe([
        current,
        ...parseList(options.chain),
        ...parseList(process.env.UFVAI_RETRY_CHAIN),
        ...fileChain(),
        ...DEFAULT_CHAIN,
        ...(await freeModels()),
        legacyFallback,
      ])
      for (const ref of order) {
        if (ref === current || bad.has(ref)) continue
        const model = selector(ref)
        if (model) return { ref, model }
      }
      return null
    }

    async function switchModel(event, current) {
      const sessionID = event.sessionID
      const count = switches.get(sessionID) || 0
      if (count >= maxSwitches) return false
      const next = await nextCandidate(sessionID, current)
      if (!next) return false
      try {
        await ctx.session.switchModel({ sessionID, model: next.model })
      } catch {
        return false // se a troca falhar, segue o fluxo normal (espera/desiste)
      }
      const bad = failed.get(sessionID) || new Set()
      bad.add(current)
      failed.set(sessionID, bad)
      switches.set(sessionID, count + 1)
      switchedAt.set(sessionID, Date.now())
      event.decision = { retry: true, delay: 1_500 }
      console.error(
        `[ufvai-retry] sessão ${sessionID}: ${current} falhou → ${next.ref} (tentativa ${event.attempt})`,
      )
      return true
    }

    await ctx.session.hook("retry", async (event) => {
      const message = String((event.error && event.error.message) || "")
      const status = Number((event.error && event.error.status) || 0)
      const current = refOf(event.model)
      const isQuota = QUOTA_RE.test(message)
      const isHard = !isQuota && (HARD_STATUS.has(status) || HARD_RE.test(message))

      if (isHard) {
        // Falha que não melhora esperando: troca já (se houver próximo).
        if (event.attempt >= maxAttempts) {
          event.decision = { retry: false }
          return
        }
        if (await switchModel(event, current)) return
        // Sem próximo modelo: não insiste em um modelo inutilizável.
        event.decision = { retry: false }
        return
      }

      if (!isQuota) {
        // v0.7.10: "high demand"/"overloaded" → espera curta (5 s padrão),
        // nunca os 62 s da cota.
        if (DEMAND_RE.test(message)) {
          if (event.attempt >= switchAfter && cooled(event.sessionID) && (await switchModel(event, current))) return
          event.decision =
            event.attempt >= maxAttempts
              ? { retry: false }
              : { retry: true, delay: clamp(demandMs, 1_000, 30_000) }
          return
        }
        // 429/5xx genéricos: o motor decide; depois de switchAfter
        // tentativas, a cadeia assume.
        if (event.attempt >= switchAfter && (status === 429 || status >= 500)) {
          if (cooled(event.sessionID) && (await switchModel(event, current))) return
        }
        return
      }

      if (event.attempt >= switchAfter && cooled(event.sessionID) && (await switchModel(event, current))) return

      if (event.attempt >= maxAttempts) {
        event.decision = { retry: false }
        return
      }
      event.decision = { retry: true, delay: delayFor(message, fallbackMs) }
    })
  },
}
