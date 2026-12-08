import {
  controlIntent, createAssistantSession, historyPreviewToken, normalizePageContext, positiveId,
} from "./assistant_session.js";

export class AssistantChatController {
  constructor(options) {
    this.options = options;
    this.timeoutMs = options.timeoutMs ?? 95000;
    this.busy = false;
    this.pending = null;
  }

  async send(message, { retry = false, source = "text" } = {}) {
    const cleanMessage = String(message || "").trim();
    if (!cleanMessage) throw new Error("Digite uma mensagem antes de enviar.");
    if (this.busy) throw new Error("O assistente ainda está processando a solicitação anterior.");

    const attempt = retry && this.pending
      ? this.pending
      : {
          message: cleanMessage,
          requestId: this.options.makeRequestId(),
          source,
          conversationId: this.options.getConversationId?.() ?? null,
          context: normalizePageContext(this.options.getPageContext?.()),
          startedAt: Date.now(),
        };
    if (!retry) this.options.onUserMessage?.(attempt.message);
    this.pending = attempt;
    this.options.onRetryAvailable?.(false);
    this._setBusy(true);

    const abortController = new AbortController();
    const timeout = setTimeout(() => abortController.abort(), this.timeoutMs);
    try {
      const response = await this.options.fetchImpl("/api/assistant/messages", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: attempt.message,
          request_id: attempt.requestId,
          conversation_id: attempt.conversationId,
          page_context: Object.keys(attempt.context).length ? attempt.context : null,
          retry: Boolean(retry),
          source: attempt.source,
        }),
        signal: abortController.signal,
      });
      const payload = await responseJson(response);
      if (!payload || typeof payload.message !== "string" || !payload.message.trim()) {
        throw new Error("O assistente retornou uma resposta vazia.");
      }
      if (!Number.isInteger(payload.conversation_id) || payload.conversation_id < 1) {
        throw new Error("O assistente retornou uma conversa inválida.");
      }
      attempt.conversationId = payload.conversation_id;
      this.options.setConversationId?.(payload.conversation_id);
      const retryable = payload.kind === "error" && payload.retryable === true;
      this.pending = retryable ? attempt : null;
      await this.options.onAssistantMessage?.(payload, attempt.startedAt);
      this.options.onRetryAvailable?.(retryable);
      return payload;
    } catch (error) {
      const safeError = error?.name === "AbortError"
        ? new Error("O assistente demorou para responder. Use Tentar novamente para verificar a mesma solicitação.")
        : error instanceof Error ? error : new Error(String(error));
      this.options.onAssistantMessage?.({ kind: "error", message: safeError.message });
      this.options.onRetryAvailable?.(true);
      throw safeError;
    } finally {
      clearTimeout(timeout);
      this._setBusy(false);
    }
  }

  retry() {
    if (!this.pending) throw new Error("Não há uma solicitação para tentar novamente.");
    return this.send(this.pending.message, { retry: true, source: this.pending.source });
  }

  _setBusy(value) {
    this.busy = value;
    this.options.onBusy?.(value);
  }
}


export async function responseJson(response) {
  let payload;
  try {
    const raw = await response.text();
    payload = raw ? JSON.parse(raw) : null;
  } catch (_error) {
    throw new Error("O servidor retornou uma resposta inválida.");
  }
  if (!response.ok) {
    const error = new Error(typeof payload?.detail === "string" ? payload.detail : "A operação não foi concluída.");
    error.status = response.status;
    throw error;
  }
  return payload;
}


export async function fetchWithTimeout(fetchImpl, url, options = {}, timeoutMs = 95000) {
  const abortController = new AbortController();
  const timeout = setTimeout(() => abortController.abort(), timeoutMs);
  try {
    return await fetchImpl(url, { ...options, signal: abortController.signal });
  } catch (error) {
    if (error?.name === "AbortError") {
      throw new Error("A operação demorou demais. Tente novamente.");
    }
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}


export function bootstrapAssistantChat(root = document, options = {}) {
  const form = root.getElementById("assistant-form");
  if (!form) return null;
  const input = root.getElementById("assistant-message");
  const send = root.getElementById("assistant-send");
  const history = root.getElementById("assistant-history");
  const empty = root.getElementById("assistant-empty");
  const status = root.getElementById("assistant-status");
  const retryButton = root.getElementById("assistant-retry");
  const session = options.session ?? createAssistantSession(null);
  const previews = new Map();
  let historyLoaded = !session.conversationId;
  let previewTimer = 0;

  function makeRequestId() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `assistant-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function setBusy(value, text = "") {
    input.disabled = value;
    send.disabled = value;
    status.textContent = value ? (text || "Processando solicitação…") : "";
    status.classList.toggle("is-busy", value);
    refreshPreview();
    options.onBusy?.(value);
  }

  function focusInput() {
    if (options.isOpen?.() !== false) input.focus();
  }

  function previewCredential(actionId) {
    if (!historyLoaded || controller.pending) return null;
    const preview = previews.get(actionId);
    const credential = session.getPreview(actionId);
    return preview && credential && credential.token === preview.details.confirmation_token ? credential : null;
  }

  function currentAction() {
    if (previews.size !== 1) return null;
    return previewCredential(previews.keys().next().value);
  }

  function refreshPreview() {
    clearTimeout(previewTimer);
    let nextExpiry = Infinity;
    for (const [id, preview] of previews) {
      const credential = previewCredential(id);
      preview.controls.hidden = !credential;
      if (preview.form) preview.form.hidden = !credential;
      preview.notice.hidden = Boolean(credential);
      preview.notice.textContent = controller.pending
        ? "Para conferir a situação da prévia, use Tentar novamente."
        : "Peça uma nova prévia para continuar.";
      preview.controls.querySelectorAll("button").forEach((button) => { button.disabled = controller.busy; });
      if (credential?.expiresAt) nextExpiry = Math.min(nextExpiry, credential.expiresAt);
    }
    if (Number.isFinite(nextExpiry)) {
      previewTimer = setTimeout(() => {
        for (const id of previews.keys()) if (!session.getPreview(id)) session.clearPreview(id);
        refreshPreview();
      }, Math.max(0, nextExpiry - Date.now()) + 1);
    }
  }

  function retirePreview(actionId) {
    const preview = previews.get(actionId);
    if (!preview) return;
    preview.controls.hidden = true;
    if (preview.form) preview.form.hidden = true;
    preview.notice.hidden = true;
    previews.delete(actionId);
  }

  function addLink(container, url, label, download = false) {
    if (typeof url !== "string" || !/^\/(?![\\/])[^\s\\]*$/.test(url)) return;
    const link = document.createElement("a");
    link.className = "btn btn-ghost";
    link.href = url;
    link.textContent = label;
    if (download) link.setAttribute("download", "");
    container.appendChild(link);
  }

  function appendMessage(role, content, kind = "text", details = {}) {
    empty?.remove();
    const article = document.createElement("article");
    article.className = `assistant-message ${role}${kind === "error" || kind === "success" ? ` ${kind}` : ""}`;
    if (!article.dataset) article.dataset = {};
    article.dataset.messageRole = role;
    article.dataset.responseKind = kind;
    const label = document.createElement("span");
    label.className = "assistant-message-label";
    label.textContent = role === "user" ? "Você" : "Assistente";
    const text = document.createElement("span");
    text.className = "assistant-message-text";
    text.textContent = content;
    article.appendChild(label);
    if (role === "assistant" && kind === "text" && !details.action_id &&
        !details.limitations?.length && content.length > 620) {
      article.appendChild(expandable("Ver resposta completa", text));
    } else {
      article.appendChild(text);
    }

    if (kind === "confirmation" && positiveId(details.action_id) && details.action_pending !== false) {
      retirePreview(details.action_id);
      const controls = document.createElement("div");
      controls.className = "assistant-confirm-actions";
      const confirm = document.createElement("button");
      confirm.type = "button";
      confirm.className = "btn btn-primary";
      confirm.textContent = Object.keys(details.report_fields || {}).length ? "Confirmar e gerar relatório"
        : details.action_type === "create_lancamento" ? "Salvar lançamento"
        : details.action_type === "settle_lancamento" ? "Confirmar baixa"
        : "Confirmar";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "btn btn-ghost";
      cancel.textContent = "Cancelar";
      confirm.addEventListener("click", () => runAction("confirm", details));
      cancel.addEventListener("click", () => runAction("cancel", details));
      controls.append(confirm, cancel);
      const notice = document.createElement("small");
      previews.set(details.action_id, { details, controls, notice });
      article.append(controls, notice);
    }

    if (Array.isArray(details.report_candidates) && details.report_candidates.length) {
      const list = document.createElement("div");
      list.className = "assistant-confirm-actions";
      for (const candidate of details.report_candidates) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn-ghost";
        button.textContent = `Preparar chamado #${candidate.id} · ${candidate.client || "Cliente não informado"} · ${candidate.summary || "Sem resumo"}`;
        button.addEventListener("click", async () => {
          if (controller.busy) return;
          try { await sendReviewed(`Prepare o relatório técnico do chamado #${candidate.id}`); }
          catch (_error) { /* see the conversation */ }
        });
        list.appendChild(button);
      }
      article.appendChild(list);
    }
    const preview = previews.get(details.action_id);
    if (preview?.details === details && Object.keys(details.report_fields || {}).length) {
      const form = document.createElement("form");
      form.className = "assistant-report-preview";
      const missing = new Set(details.report_missing_fields || []);
      for (const [field, value] of Object.entries(details.report_fields)) {
        const label = document.createElement("label");
        label.className = missing.has(field) ? "assistant-report-missing" : "";
        const caption = document.createElement("span");
        caption.textContent = `${details.report_field_labels?.[field] || field}${missing.has(field) ? " · revisar (sem informação registrada)" : ""}`;
        const input = document.createElement("textarea");
        input.name = field;
        input.dataset.reportField = field;
        input.value = value || "";
        input.rows = field === "client_address" || ["reported_problem", "analysis", "work_performed", "verification_result"].includes(field) ? 3 : 1;
        label.append(caption, input);
        form.appendChild(label);
      }
      const update = document.createElement("button");
      update.type = "submit";
      update.className = "btn btn-ghost";
      update.textContent = "Atualizar prévia e pedir nova confirmação";
      form.appendChild(update);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        runReportPreviewEdit(details, form, update);
      });
      preview.form = form;
      article.appendChild(form);
    }
    const links = document.createElement("div");
    links.className = "assistant-confirm-actions";
    addLink(links, details.task_url, "Abrir tarefa no quadro");
    addLink(links, details.service_url, "Abrir chamado");
    addLink(links, details.proposal_url, "Preparar proposta");
    addLink(links, details.lancamento_url, "Abrir lançamento");
    for (const [index, url] of (details.task_urls || []).entries()) {
      addLink(links, url, details.task_urls.length > 1 ? `Abrir lembrete ${index + 1}` : "Abrir tarefa no quadro");
    }
    addLink(links, details.report_docx_url, "Baixar relatório DOCX", true);
    addLink(links, details.report_pdf_url, "Baixar relatório PDF", true);
    if (links.childElementCount || links.children?.length) article.appendChild(links);
    if (Array.isArray(details.email_items) && details.email_items.length) {
      const list = document.createElement("div");
      list.className = "assistant-email-list";
      for (const item of details.email_items) {
        const card = document.createElement("section");
        card.className = "assistant-email-card";
        const heading = document.createElement("strong");
        heading.textContent = item.subject || "(sem assunto)";
        const meta = document.createElement("span");
        const readState = item.seen ? "Lido no servidor" : "Não lido no servidor";
        const date = item.received_at ? new Date(item.received_at).toLocaleString("pt-BR") : "data indisponível";
        meta.textContent = `${item.sender || "Remetente desconhecido"} · ${date} · ${readState}`;
        const summary = document.createElement("p");
        summary.textContent = item.summary || "Sem trecho disponível.";
        const priority = document.createElement("p");
        priority.textContent = `Prioridade sugerida: ${item.priority || "normal"}. ${item.priority_reason || ""}`;
        const categoryLabels = {
          customer_quote_request: "Pedido de orçamento de cliente",
          vendor_quotation: "Cotação de fornecedor",
          purchase_order: "Pedido/ordem de compra",
          invoice_request: "Solicitação de nota fiscal",
          invoice_received: "Nota fiscal recebida",
          accounts_payable: "Conta a pagar",
          accounts_receivable: "Cobrança/conta a receber",
          payment_proof: "Comprovante de pagamento",
          service_request: "Chamado/serviço",
          pending_reply: "Possível resposta pendente",
          informational: "Informativo",
          other_review: "Triagem necessária",
        };
        const category = document.createElement("p");
        const uncertain = item.confidence_band === "low";
        category.textContent = `Categoria: ${categoryLabels[item.category] || "Triagem necessária"} · confiança ${item.confidence_band || "baixa"}${uncertain ? " · revisar" : ""}. ${item.classification_reason || ""}`;
        card.append(heading, meta, summary, priority, category);
        if (item.action_suggested) {
          const action = document.createElement("p");
          action.textContent = `Ação sugerida: ${item.action_suggested}`;
          card.appendChild(action);
        }
        list.appendChild(card);
      }
      if (details.consulted_interval) {
        const interval = document.createElement("small");
        interval.textContent = `Período consultado: ${details.consulted_interval}`;
        list.appendChild(interval);
      }
      article.appendChild(details.email_items.length > 3 ? expandable("Ver e-mails encontrados", list) : list);
    }
    if (details.daily_brief && Array.isArray(details.daily_brief.sources)) {
      const brief = document.createElement("div");
      brief.className = "assistant-email-list assistant-daily-brief";
      const heading = document.createElement("strong");
      const appTimezone = details.daily_brief.timezone || undefined;
      const queriedAt = details.daily_brief.queried_at
        ? new Date(details.daily_brief.queried_at).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short", timeZone: appTimezone })
        : "horário indisponível";
      heading.textContent = `Detalhamento consultado em ${queriedAt}`;
      brief.appendChild(heading);
      const items = Array.isArray(details.daily_brief.items) ? details.daily_brief.items : [];
      if (items.length) {
        const ordered = document.createElement("section");
        ordered.className = "assistant-email-card";
        const orderedTitle = document.createElement("strong");
        orderedTitle.textContent = "Itens priorizados por prazo e status";
        ordered.appendChild(orderedTitle);
        const sourceNames = {
          tasks: "Tarefa",
          services: "Serviço",
          schedule: "Agenda",
          payables: "Conta a pagar",
          receivables: "Conta a receber",
        };
        for (const item of items) {
          const row = document.createElement("p");
          const link = document.createElement("a");
          link.href = item.href || "/";
          link.textContent = `${sourceNames[item.source] || "Item"}: ${item.title || "Sem título"}`;
          row.appendChild(link);
          const metadata = [item.status, item.priority, item.due_date, item.client, item.supplier_or_client]
            .filter(Boolean).join(" · ");
          if (metadata) row.append(` — ${metadata}`);
          ordered.appendChild(row);
          if (item.start && item.end) {
            const block = document.createElement("small");
            const start = new Date(item.start).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", timeZone: appTimezone });
            const end = new Date(item.end).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", timeZone: appTimezone });
            const duration = item.duration_minutes ? ` · ${item.duration_minutes} min` : "";
            const estimate = item.duration_is_estimate ? " · duração estimada" : "";
            block.textContent = `${start}–${end}${duration}${estimate}`;
            ordered.appendChild(block);
          }
          if (item.reason) {
            const reason = document.createElement("small");
            reason.textContent = item.reason;
            ordered.appendChild(reason);
          }
        }
        brief.appendChild(items.length > 3 ? expandable("Ver todos os itens", ordered) : ordered);
      }
      for (const source of details.daily_brief.sources) {
        const card = document.createElement("section");
        card.className = "assistant-email-card";
        const title = document.createElement("strong");
        const sourceLink = document.createElement("a");
        sourceLink.href = source.href || "/";
        sourceLink.textContent = `${source.label || "Fonte"} · ${source.count ?? 0}`;
        title.appendChild(sourceLink);
        card.appendChild(title);
        const state = document.createElement("p");
        const stateLabel = {
          success: "Atualizada",
          empty: "Consulta concluída, sem itens",
          partial: "Parcial ou possivelmente desatualizada",
          failed: "Falha na consulta",
          unavailable: "Indisponível",
          not_configured: "Disponibilidade não configurada",
        }[source.state] || source.state || "Estado desconhecido";
        state.textContent = `${stateLabel}. ${source.detail || ""}`;
        card.appendChild(state);
        brief.appendChild(card);
      }
      // Source failures and coverage remain visible even when the records are collapsed.
      article.appendChild(brief);
    }
    for (const limitation of details.limitations || []) {
      const note = document.createElement("small");
      note.textContent = limitation;
      article.appendChild(note);
    }
    history.appendChild(article);
    refreshPreview();
    history.scrollTop = history.scrollHeight;
  }

  function expandable(caption, content) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = caption;
    details.append(summary, content);
    return details;
  }

  async function applyReply(payload, receivedAt, { fromMessage = false } = {}) {
    const checkOtherPreviews = payload.action_id && session.previews.some(
      (credential) => credential.actionId !== payload.action_id,
    );
    if (payload.kind === "confirmation" && payload.action_id && payload.confirmation_token) {
      session.setPreview(payload, receivedAt);
    } else if (payload.action_id && !(fromMessage && payload.kind === "clarification")) {
      session.clearPreview(payload.action_id);
      retirePreview(payload.action_id);
    }
    appendMessage("assistant", payload.message, payload.kind, payload);
    if (checkOtherPreviews) await reconcileHistory();
  }

  const controller = new AssistantChatController({
    fetchImpl: window.fetch.bind(window),
    makeRequestId,
    getConversationId: () => session.conversationId,
    getPageContext: options.getPageContext,
    setConversationId: (id) => session.setConversation(id),
    onUserMessage: (message) => appendMessage("user", message),
    onAssistantMessage: (payload, receivedAt) => applyReply(payload, receivedAt, { fromMessage: true }),
    onBusy: (value) => setBusy(value),
    onRetryAvailable: (available) => { retryButton.hidden = !available; },
  });

  async function runAction(action, details) {
    const credential = previewCredential(details.action_id);
    if (controller.busy || !credential || previews.get(details.action_id)?.details !== details) {
      return showControlHelp("Revise a prévia atual ou peça uma nova.");
    }
    controller._setBusy(true);
    setBusy(true, action === "cancel" ? "Cancelando prévia…"
      : details.action_type ? "Registrando no financeiro…"
      : "Salvando a ação confirmada…");
    try {
      const response = await fetchWithTimeout(window.fetch.bind(window), `/api/assistant/actions/${credential.actionId}/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirmation_token: credential.token }),
      });
      const payload = await responseJson(response);
      await applyReply(payload);
      return payload;
    } catch (error) {
      if ([400, 403, 404, 409].includes(error.status)) {
        session.clearPreview(details.action_id);
        await reconcileHistory();
      }
      return showControlHelp(error.message, "error");
    } finally {
      controller._setBusy(false);
      focusInput();
    }
  }

  async function runReportPreviewEdit(details, form, submitButton) {
    const credential = previewCredential(details.action_id);
    if (controller.busy || !credential || previews.get(details.action_id)?.details !== details) return;
    const fields = {};
    form.querySelectorAll("[data-report-field]").forEach((field) => {
      fields[field.dataset.reportField] = field.value;
    });
    submitButton.disabled = true;
    controller._setBusy(true);
    setBusy(true, "Atualizando prévia do relatório…");
    try {
      const response = await fetchWithTimeout(window.fetch.bind(window),
        `/api/assistant/actions/${credential.actionId}/report-preview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirmation_token: credential.token, fields }),
        });
      const payload = await responseJson(response);
      await applyReply(payload);
    } catch (error) {
      // An unacknowledged edit can still have replaced the server-side token.
      session.clearPreview(details.action_id);
      await reconcileHistory();
      showControlHelp(error.message, "error");
    } finally {
      controller._setBusy(false);
      submitButton.disabled = false;
      focusInput();
    }
  }

  async function reconcileHistory() {
    const id = session.conversationId;
    if (!id) return;
    historyLoaded = false;
    try {
      const response = await fetchWithTimeout(
        window.fetch.bind(window),
        `/api/assistant/conversations/${id}`,
        { cache: "no-store" },
        30000,
      );
      const payload = await responseJson(response);
      const messages = Array.isArray(payload.messages) ? payload.messages : [];
      const latestById = new Map();
      for (const message of messages) {
        // A clarification can refer to a preview without updating its state.
        if (message.role === "assistant" && message.kind !== "clarification" &&
            positiveId(message.details?.action_id)) {
          latestById.set(message.details.action_id, message);
        }
      }
      for (const credential of session.previews || []) {
        const latest = latestById.get(credential.actionId);
        const token = historyPreviewToken(latest, credential);
        if (!token) {
          session.clearPreview(credential.actionId);
          continue;
        }
        const rawTime = latest.created_at || "";
        const createdAt = Date.parse(/(?:Z|[+-]\d\d:\d\d)$/.test(rawTime) ? rawTime : rawTime + "Z");
        if (Number.isFinite(createdAt)) {
          session.setPreview({ ...latest.details, confirmation_token: token }, createdAt);
        }
      }
      previews.clear();
      history.replaceChildren();
      historyLoaded = true;
      if (!messages.length && empty) history.appendChild(empty);
      for (const message of messages) {
        const details = { ...message.details };
        if (positiveId(details.action_id)) {
          if (message === latestById.get(details.action_id)) {
            const token = historyPreviewToken(message, session.getPreview(details.action_id));
            if (token) details.confirmation_token = token;
          } else {
            details.action_pending = false;
          }
        }
        appendMessage(message.role, message.content, message.kind, details);
      }
    } catch (error) {
      if ([401, 403, 404].includes(error.status)) {
        session.clear();
        previews.clear();
        history.replaceChildren();
        if (empty) history.appendChild(empty);
        historyLoaded = true;
      }
      appendMessage("assistant", error.message, "error");
    }
  }

  async function loadHistory({ refresh = false } = {}) {
    if (controller.busy || (historyLoaded && !refresh)) return;
    if (!session.conversationId) {
      historyLoaded = true;
      return;
    }
    controller._setBusy(true);
    setBusy(true, "Carregando conversa…");
    try { await reconcileHistory(); } finally { controller._setBusy(false); }
  }

  function showControlHelp(message, kind = "clarification") {
    appendMessage("assistant", message, kind);
    return { kind, message };
  }

  async function sendReviewed(message, { source = "text", preview } = {}) {
    if (controller.busy) throw new Error("Aguarde a solicitação anterior.");
    const intent = controlIntent(message);
    const refreshBeforeControl = intent === "confirm" || intent === "cancel";
    if (session.conversationId && (!historyLoaded || refreshBeforeControl)) {
      // Another tab can add a pending preview after this panel loaded.
      await loadHistory({ refresh: refreshBeforeControl });
      if (!historyLoaded) return showControlHelp("Aguarde a conversa carregar. Feche e abra o assistente para tentar novamente.");
    }
    if (intent === "ambiguous") {
      return showControlHelp("Use a prévia para confirmar ou cancelar uma ação.");
    }
    if (intent) {
      if (previews.size > 1) {
        return showControlHelp("Há mais de uma prévia. Use os controles da prévia que você deseja confirmar ou cancelar.");
      }
      const credential = currentAction();
      if (!credential || (source === "voice" && (
        preview?.conversationId !== credential.conversationId ||
        preview.actionId !== credential.actionId || preview.token !== credential.token
      ))) return showControlHelp("Confira a prévia atual ou peça uma nova antes de confirmar ou cancelar.");
      return runAction(intent, previews.get(credential.actionId).details);
    }
    historyLoaded = true;
    return controller.send(message, { source });
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message || controller.busy) return;
    try { await sendReviewed(message); } catch (_error) { /* see the conversation */ }
    if (input.value.trim() === message) input.value = "";
    focusInput();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  retryButton.addEventListener("click", async () => {
    if (controller.busy) return;
    retryButton.hidden = true;
    try { await controller.retry(); } catch (_error) { /* see the conversation */ }
    focusInput();
  });

  return Object.assign(controller, { appendMessage, loadHistory, sendReviewed, currentAction });
}
