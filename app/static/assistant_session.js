const CONTEXT_KEYS = ["client_id", "service_call_id", "lancamento_id", "proposal_id", "email_id"];
const SESSION_PREFIX = "adbalancas-assistant:";
const FINANCE_PREVIEW_MS = 15 * 60 * 1000;

export function positiveId(value) {
  return Number.isSafeInteger(value) && value > 0;
}

export function normalizePageContext(context) {
  return Object.fromEntries(
    CONTEXT_KEYS.filter((key) => positiveId(context?.[key])).map((key) => [key, context[key]]),
  );
}

export function controlIntent(message) {
  const normalized = message.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();
  const words = normalized.replace(/[^a-z0-9 ]+/g, " ").replace(/\s+/g, " ").trim();
  const confirm = new Set([
    "pode criar", "pode confirmar", "confirmo", "sim pode criar",
    "pode registrar", "sim pode registrar", "pode salvar",
  ]);
  const cancel = new Set(["cancela", "cancelar"]);
  if (words === "nao cancela") return "ambiguous";
  if (!confirm.has(words) && !cancel.has(words)) return null;

  // Match the legacy control vocabulary without accepting questions, combined
  // commands or normalization that removes meaningful punctuation.
  const exact = normalized.replace(/[.!]+$/, "").trim().replace(/\s+/g, " ");
  if (exact !== words && !/^sim, (?:pode criar|pode registrar)[.!]*$/.test(normalized)) {
    return "ambiguous";
  }
  return confirm.has(words) ? "confirm" : "cancel";
}

export function createAssistantSession(actorId, getStorage = () => window.sessionStorage) {
  const key = positiveId(actorId) ? SESSION_PREFIX + actorId : null;
  let state = {};
  try {
    if (key) state = JSON.parse(getStorage().getItem(key) || "{}") ?? {};
  } catch (_error) { /* The panel can run without browser storage. */ }

  function save() {
    try {
      if (key) getStorage().setItem(key, JSON.stringify(state));
    } catch (_error) { /* Keep the current page's conversation in memory. */ }
  }

  return {
    get conversationId() {
      return positiveId(state.conversationId) ? state.conversationId : null;
    },
    setConversation(id) {
      if (id === state.conversationId) return;
      state = { conversationId: id };
      save();
    },
    get preview() {
      const preview = state.preview;
      if (!preview || preview.conversationId !== this.conversationId ||
          !positiveId(preview.actionId) || typeof preview.token !== "string" ||
          (preview.expiresAt !== null && !(preview.expiresAt > Date.now()))) return null;
      return preview;
    },
    setPreview(payload, receivedAt = Date.now()) {
      const actionType = payload.action_type || null;
      const finance = ["create_lancamento", "settle_lancamento"].includes(actionType);
      const prior = state.preview?.actionId === payload.action_id ? state.preview.expiresAt : null;
      state.preview = {
        conversationId: this.conversationId,
        actionId: payload.action_id,
        actionType,
        token: payload.confirmation_token,
        expiresAt: finance ? Math.min(prior ?? Infinity, receivedAt + FINANCE_PREVIEW_MS) : null,
      };
      save();
    },
    clearPreview() {
      delete state.preview;
      save();
    },
    clear() {
      state = {};
      try {
        if (key) getStorage().removeItem(key);
      } catch (_error) { /* Best effort when storage is unavailable. */ }
    },
  };
}

export function historyPreviewToken(message, preview) {
  return message?.kind === "confirmation" && preview?.actionId === message.details?.action_id &&
    preview.actionType === (message.details.action_type || null) ? preview.token : null;
}
