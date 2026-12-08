import assert from "node:assert/strict";
import test from "node:test";

import { AssistantChatController, bootstrapAssistantChat } from "../../app/static/assistant_chat.js";
import { createAssistantSession } from "../../app/static/assistant_session.js";


function response(payload, { ok = true, status = 200 } = {}) {
  return {
    ok,
    status,
    async text() { return typeof payload === "string" ? payload : JSON.stringify(payload); },
  };
}


function harness(overrides = {}) {
  const events = [];
  const requests = [];
  let conversationId = null;
  const controller = new AssistantChatController({
    fetchImpl: async (_url, options) => {
      requests.push(JSON.parse(options.body));
      return response({ conversation_id: 7, kind: "text", message: "Resposta natural" });
    },
    makeRequestId: () => "request-fixed",
    getConversationId: () => conversationId,
    setConversationId: (id) => { conversationId = id; },
    onUserMessage: (message) => events.push(["user", message]),
    onAssistantMessage: (payload) => events.push(["assistant", payload.message, payload.kind]),
    onBusy: (busy) => events.push(["busy", busy]),
    onRetryAvailable: (available) => events.push(["retry", available]),
    timeoutMs: 100,
    ...overrides,
  });
  return { controller, events, requests, getConversationId: () => conversationId };
}


test("send gives immediate feedback and always clears busy state", async () => {
  let release;
  const waiting = new Promise((resolve) => { release = resolve; });
  const sample = harness({
    fetchImpl: async () => {
      await waiting;
      return response({ conversation_id: 9, kind: "text", message: "Olá!" });
    },
  });

  const sending = sample.controller.send("Oi");
  assert.deepEqual(sample.events.slice(0, 3), [
    ["user", "Oi"],
    ["retry", false],
    ["busy", true],
  ]);
  release();
  const reply = await sending;

  assert.equal(reply.message, "Olá!");
  assert.equal(sample.getConversationId(), 9);
  assert.deepEqual(sample.events.at(-1), ["busy", false]);
});


test("reviewed voice messages appear as one normal user bubble", async () => {
  const sample = harness();
  await sample.controller.send("frase reconhecida de teste", { source: "voice" });

  assert.deepEqual(sample.events.filter((event) => event[0] === "user"), [
    ["user", "frase reconhecida de teste"],
  ]);
  assert.equal(sample.requests[0].message, "frase reconhecida de teste");
  assert.equal(sample.requests[0].source, "voice");
});


test("retrying a voice request retains its id and transcript without duplicating the bubble", async () => {
  let calls = 0;
  const sample = harness({
    fetchImpl: async (_url, options) => {
      const body = JSON.parse(options.body);
      calls += 1;
      sample.requests.push(body);
      return calls === 1
        ? response({ conversation_id: 7, kind: "error", retryable: true, message: "Tente novamente." })
        : response({ conversation_id: 7, kind: "text", message: "Pronto." });
    },
  });
  await sample.controller.send("frase de voz sintética", { source: "voice" });
  await sample.controller.retry();

  assert.equal(sample.requests[0].request_id, sample.requests[1].request_id);
  assert.equal(sample.requests[1].source, "voice");
  assert.deepEqual(sample.events.filter((event) => event[0] === "user"), [
    ["user", "frase de voz sintética"],
  ]);
});


test("a retry keeps the initial page context and a new request reads the current page", async () => {
  let context = { client_id: 9, service_call_id: "3", email_id: 0, proposal_id: 4, extra: 7 };
  const sample = harness({
    getPageContext: () => context,
    fetchImpl: async (_url, options) => {
      sample.requests.push(JSON.parse(options.body));
      return sample.requests.length === 1
        ? response({ conversation_id: 7, kind: "error", retryable: true, message: "Tente novamente." })
        : response({ conversation_id: 7, kind: "text", message: "Pronto." });
    },
  });
  await sample.controller.send("Confira este cliente");
  context = { email_id: 11 };
  await sample.controller.retry();
  await sample.controller.send("Confira este e-mail");
  assert.deepEqual(sample.requests.map((request) => request.page_context), [
    { client_id: 9, proposal_id: 4 },
    { client_id: 9, proposal_id: 4 },
    { email_id: 11 },
  ]);
});


test("voice history shows the stored transcript as a normal user message", async () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  const makeElement = (tagName = "div") => ({
    tagName, children: [], classList: { toggle() {} }, listeners: {}, dataset: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); },
    replaceChildren() { this.children = []; },
    remove() { this.removed = true; },
    focus() {}, requestSubmit() {},
    querySelectorAll() { return []; },
  });
  const elements = new Map([
    ["assistant-form", makeElement("form")], ["assistant-message", makeElement("textarea")],
    ["assistant-send", makeElement("button")], ["assistant-history", makeElement("main")],
    ["assistant-empty", makeElement("div")], ["assistant-status", makeElement("div")],
    ["assistant-retry", makeElement("button")],
  ]);
  globalThis.window = {
    location: { href: "http://127.0.0.1:8013/web/assistente?conversation_id=22", search: "?conversation_id=22" },
    history: { replaceState() {} }, crypto: { randomUUID: () => "voice-history" },
    fetch: async () => response({ conversation_id: 22, messages: [
      { role: "user", kind: "text", content: "frase reconhecida no histórico", details: { source: "voice" } },
      { role: "assistant", kind: "text", content: "Resposta audível" },
    ] }),
  };
  globalThis.document = { createElement: makeElement };
  try {
    const controller = bootstrapAssistantChat({ getElementById: (id) => elements.get(id) }, {
      session: { conversationId: 22, clearPreview() {} },
    });
    await controller.loadHistory();
    const rendered = [];
    const walk = (element) => {
      if (element.textContent) rendered.push(element.textContent);
      for (const child of element.children || []) walk(child);
    };
    walk(elements.get("assistant-history"));
    assert.ok(rendered.includes("Resposta audível"));
    assert.ok(rendered.includes("frase reconhecida no histórico"));
  } finally {
    globalThis.window = oldWindow;
    globalThis.document = oldDocument;
  }
});

function previewPanelHarness(t, fetch) {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  t.after(() => {
    globalThis.window = oldWindow;
    globalThis.document = oldDocument;
  });
  const storage = new Map();
  const sessionStorage = { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value) };
  const makeElement = () => ({
    children: [], classList: { toggle() {} }, listeners: {}, dataset: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); },
    replaceChildren() { this.children = []; },
    remove() {}, focus() {}, querySelectorAll() { return []; },
  });
  globalThis.window = {
    sessionStorage,
    crypto: { randomUUID: () => "preview-request" },
    fetch,
  };
  globalThis.document = { createElement: makeElement };
  return function openPanel() {
    const elements = Object.fromEntries(["form", "message", "send", "history", "empty", "status", "retry"]
      .map((part) => [`assistant-${part}`, makeElement()]));
    const session = createAssistantSession(17);
    const chat = bootstrapAssistantChat({ getElementById: (id) => elements[id] }, { session });
    const controls = (articleIndex) => elements["assistant-history"].children[articleIndex].children
      .find((child) => child.className === "assistant-confirm-actions");
    return { chat, controls, session };
  };
}

test("cancelling one of two previews leaves the other usable after navigation", async (t) => {
  const messages = [];
  const controls = [];
  const openPanel = previewPanelHarness(t, async (url, options) => {
    if (url === "/api/assistant/conversations/9") return response({ messages });
    if (url === "/api/assistant/messages") {
      const action_id = messages.length + 1;
      const payload = { conversation_id: 9, action_id, action_type: "create_task",
        kind: "confirmation", message: `Prévia ${action_id}`, confirmation_token: `token-${action_id}` };
      messages.push({ role: "assistant", kind: "confirmation", content: payload.message,
        details: { action_id, action_type: payload.action_type, action_pending: true } });
      return response(payload);
    }
    const [, id, action] = url.match(/actions\/(\d+)\/(confirm|cancel)$/);
    controls.push([action, JSON.parse(options.body).confirmation_token]);
    messages[Number(id) - 1].details.action_pending = false;
    const payload = { conversation_id: 9, action_id: Number(id), kind: "success", message: action };
    messages.push({ role: "assistant", kind: "success", content: action, details: payload });
    return response(payload);
  });
  const initial = openPanel();
  await initial.chat.send("Prepare uma tarefa");
  await initial.chat.send("Prepare outra tarefa");
  const ambiguous = await initial.chat.sendReviewed("Confirmo");
  assert.match(ambiguous.message, /mais de uma prévia/);
  assert.deepEqual(controls, []);
  await initial.controls(1).children[1].listeners.click();
  assert.deepEqual(controls, [["cancel", "token-2"]]);
  const reopened = openPanel();
  await reopened.chat.loadHistory();
  assert.equal(reopened.chat.currentAction().actionId, 1);
  await reopened.controls(0).children[0].listeners.click();
  assert.deepEqual(controls, [["cancel", "token-2"], ["confirm", "token-1"]]);
});


test("a pending preview without a local token prevents generic text and voice confirmation", async (t) => {
  const confirmation = (action_id) => ({
    role: "assistant", kind: "confirmation", content: `Prévia ${action_id}`,
    details: { action_id, action_pending: true },
  });
  const messages = [confirmation(1)];
  const posts = [];
  const openPanel = previewPanelHarness(t, async (url, options) => {
    if (url === "/api/assistant/conversations/9") return response({ messages });
    posts.push([url, JSON.parse(options.body)]);
    return response({ conversation_id: 9, action_id: 1, kind: "success", message: "Confirmada." });
  });
  const original = openPanel();
  original.session.setConversation(9);
  original.session.setPreview({ action_id: 1, confirmation_token: "token-1" });
  const reopened = openPanel();
  await reopened.chat.loadHistory();

  const voiceContext = reopened.chat.currentAction();
  assert.equal(voiceContext.actionId, 1);
  messages.push(confirmation(2)); // Another tab prepares this action after the panel loads.
  const text = await reopened.chat.sendReviewed("Confirmo");
  const voice = await reopened.chat.sendReviewed("Cancelar", { source: "voice", preview: voiceContext });
  assert.deepEqual(posts, []);
  assert.match(text.message, /mais de uma prévia/);
  assert.match(voice.message, /mais de uma prévia/);
  assert.equal(reopened.chat.currentAction(), null);
  assert.equal(reopened.controls(1).hidden, true);
  assert.equal(reopened.controls(0).hidden, false);
  await reopened.controls(0).children[0].listeners.click();
  assert.deepEqual(posts, [["/api/assistant/actions/1/confirm", { confirmation_token: "token-1" }]]);
});


test("asking again about a pending agenda keeps its token and controls after navigation", async (t) => {
  const messages = [];
  const posts = [];
  const openPanel = previewPanelHarness(t, async (url, options) => {
    if (url === "/api/assistant/conversations/9") return response({ messages });
    if (url === "/api/assistant/messages") {
      const payload = messages.length ? {
        conversation_id: 9, kind: "clarification", action_id: 1, message: "Já existe uma prévia de agenda.",
      } : {
        conversation_id: 9, kind: "confirmation", action_id: 1, message: "Revise a agenda.",
        confirmation_token: "agenda-token",
      };
      const details = { action_id: 1, ...(messages.length ? {} : { action_pending: true }) };
      messages.push({ role: "assistant", kind: payload.kind, content: payload.message, details });
      return response(payload);
    }
    posts.push([url, JSON.parse(options.body)]);
    messages[0].details.action_pending = false;
    const payload = { kind: "text", action_id: 1, message: "Agenda cancelada." };
    messages.push({ role: "assistant", kind: payload.kind, content: payload.message, details: payload });
    return response(payload);
  });

  const initial = openPanel();
  await initial.chat.sendReviewed("Salve a agenda");
  await initial.chat.sendReviewed("Gere e salve novamente a agenda");
  assert.equal(initial.chat.currentAction()?.token, "agenda-token");
  assert.equal(initial.controls(1).hidden, false);

  const reopened = openPanel();
  await reopened.chat.loadHistory();
  assert.equal(reopened.chat.currentAction()?.token, "agenda-token");
  assert.equal(reopened.controls(0).hidden, false);
  await reopened.controls(0).children[1].listeners.click();
  assert.deepEqual(posts, [["/api/assistant/actions/1/cancel", { confirmation_token: "agenda-token" }]]);

  const afterCancel = openPanel();
  await afterCancel.chat.loadHistory();
  assert.equal(afterCancel.chat.currentAction(), null);
  assert.equal(afterCancel.session.getPreview(1), null);
});


test("service and reminder links returned after confirmation are rendered in history", async () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  const makeElement = (tagName = "div") => ({
    tagName, children: [], classList: { toggle() {} }, listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); },
    remove() { this.removed = true; },
    focus() {}, requestSubmit() {},
    querySelectorAll(selector) {
      const matches = [];
      const walk = (item) => {
        if (selector === "button" && item.tagName === "button") matches.push(item);
        for (const child of item.children || []) walk(child);
      };
      walk(this);
      return matches;
    },
  });
  const elements = new Map([
    ["assistant-form", makeElement("form")],
    ["assistant-message", makeElement("textarea")],
    ["assistant-send", makeElement("button")],
    ["assistant-history", makeElement("main")],
    ["assistant-empty", makeElement("div")],
    ["assistant-status", makeElement("div")],
    ["assistant-retry", makeElement("button")],
  ]);
  globalThis.window = {
    location: { href: "http://127.0.0.1:8011/web/assistant" },
    history: { replaceState() {} }, crypto: { randomUUID: () => "ui-test" },
    fetch: async () => response({ conversation_id: 8, kind: "success", message: "Pronto.",
      service_call_id: 7, service_url: "/web/services/7", proposal_url: "/web/proposals/new?client_id=3",
      task_urls: ["/web/board/21/edit", "/web/board/22/edit"] }),
  };
  globalThis.document = { createElement: makeElement };
  try {
    const controller = bootstrapAssistantChat({ getElementById: (id) => elements.get(id) });
    await controller.send("Crie os lembretes");
    const anchors = [];
    const walk = (item) => {
      if (item.tagName === "a") anchors.push([item.textContent, item.href]);
      for (const child of item.children || []) walk(child);
    };
    walk(elements.get("assistant-history"));
    assert.deepEqual(anchors, [
      ["Abrir chamado", "/web/services/7"],
      ["Preparar proposta", "/web/proposals/new?client_id=3"],
      ["Abrir lembrete 1", "/web/board/21/edit"],
      ["Abrir lembrete 2", "/web/board/22/edit"],
    ]);
  } finally {
    globalThis.window = oldWindow;
    globalThis.document = oldDocument;
  }
});


test("confirmed technical report displays DOCX and PDF downloads in chat", async () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  const makeElement = (tagName = "div") => ({
    tagName, children: [], classList: { toggle() {} }, listeners: {}, dataset: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); },
    remove() {}, focus() {}, requestSubmit() {}, setAttribute() {},
  });
  const elements = new Map([
    ["assistant-form", makeElement("form")], ["assistant-message", makeElement("textarea")],
    ["assistant-send", makeElement("button")], ["assistant-history", makeElement("main")],
    ["assistant-empty", makeElement("div")], ["assistant-status", makeElement("div")],
    ["assistant-retry", makeElement("button")],
  ]);
  globalThis.window = {
    location: { href: "http://127.0.0.1:8013/web/assistente" },
    history: { replaceState() {} }, crypto: { randomUUID: () => "report-links" },
    fetch: async () => response({ conversation_id: 7, kind: "success", message: "Relatório pronto.",
      report_id: 5, report_docx_url: "/web/services/relatorios/5/docx", report_pdf_url: "/web/services/relatorios/5/pdf" }),
  };
  globalThis.document = { createElement: makeElement };
  try {
    const controller = bootstrapAssistantChat({ getElementById: (id) => elements.get(id) });
    await controller.send("Gere o relatório técnico");
    const anchors = [];
    const walk = (item) => {
      if (item.tagName === "a") anchors.push([item.textContent, item.href]);
      for (const child of item.children || []) walk(child);
    };
    walk(elements.get("assistant-history"));
    assert.deepEqual(anchors, [
      ["Baixar relatório DOCX", "/web/services/relatorios/5/docx"],
      ["Baixar relatório PDF", "/web/services/relatorios/5/pdf"],
    ]);
  } finally {
    globalThis.window = oldWindow;
    globalThis.document = oldDocument;
  }
});


test("technical report preview renders editable fields and sends edit before reconfirmation", async () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  const requests = [];
  const makeElement = (tagName = "div") => ({
    tagName, children: [], classList: { toggle() {} }, listeners: {}, dataset: {}, value: "",
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); },
    remove() {}, focus() {}, requestSubmit() {}, setAttribute() {},
    querySelectorAll(selector) {
      const results = [];
      const walk = (item) => {
        if (selector === "[data-report-field]" && item.dataset?.reportField) results.push(item);
        for (const child of item.children || []) walk(child);
      };
      walk(this);
      return results;
    },
  });
  const fields = {
    client_name: "Cliente sintético", client_cnpj: "", client_phone: "", client_address: "",
    equipment: "Balança original", completion_date: "2026-10-02", reported_problem: "",
    analysis: "", work_performed: "Reparo sintético", verification_result: "",
  };
  const reply = (confirmation_token) => ({ conversation_id: 7, kind: "confirmation",
    action_id: 33, confirmation_token, service_call_id: 4, message: "Revise a prévia.",
    report_fields: fields, report_field_labels: Object.fromEntries(Object.keys(fields).map((key) => [key, key])),
    report_missing_fields: ["client_cnpj", "client_phone", "client_address", "reported_problem", "analysis", "verification_result"] });
  const elements = new Map([
    ["assistant-form", makeElement("form")], ["assistant-message", makeElement("textarea")],
    ["assistant-send", makeElement("button")], ["assistant-history", makeElement("main")],
    ["assistant-empty", makeElement("div")], ["assistant-status", makeElement("div")],
    ["assistant-retry", makeElement("button")],
  ]);
  globalThis.window = {
    location: { href: "http://127.0.0.1:8013/web/assistente" }, history: { replaceState() {} },
    crypto: { randomUUID: () => "report-edit" },
    fetch: async (url, options) => {
      requests.push([url, options ? JSON.parse(options.body) : null]);
      return requests.length === 1
        ? response(reply("token-before"))
        : response(reply("token-after"));
    },
  };
  globalThis.document = { createElement: makeElement };
  try {
    const controller = bootstrapAssistantChat({ getElementById: (id) => elements.get(id) });
    await controller.send("Gere relatório do chamado #4");
    const forms = [];
    const walk = (item) => {
      if (item.tagName === "form" && item.className === "assistant-report-preview") forms.push(item);
      for (const child of item.children || []) walk(child);
    };
    walk(elements.get("assistant-history"));
    assert.equal(forms.length, 1);
    const equipment = forms[0].querySelectorAll("[data-report-field]").find((input) => input.dataset.reportField === "equipment");
    equipment.value = "Balança revisada";
    forms[0].listeners.submit({ preventDefault() {} });
    await new Promise((resolve) => setTimeout(resolve, 0));

    assert.equal(requests[1][0], "/api/assistant/actions/33/report-preview");
    assert.equal(requests[1][1].confirmation_token, "token-before");
    assert.equal(requests[1][1].fields.equipment, "Balança revisada");
  } finally {
    globalThis.window = oldWindow;
    globalThis.document = oldDocument;
  }
});


test("email result cards show category evidence and mark uncertain classification for review", async () => {
  const oldWindow = globalThis.window;
  const oldDocument = globalThis.document;
  const makeElement = (tagName = "div") => ({
    tagName, children: [], classList: { toggle() {} }, listeners: {}, textContent: "",
    addEventListener(name, callback) { this.listeners[name] = callback; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); },
    remove() {}, focus() {}, requestSubmit() {},
  });
  const elements = new Map([
    ["assistant-form", makeElement("form")], ["assistant-message", makeElement("textarea")],
    ["assistant-send", makeElement("button")], ["assistant-history", makeElement("main")],
    ["assistant-empty", makeElement("div")], ["assistant-status", makeElement("div")],
    ["assistant-retry", makeElement("button")],
  ]);
  globalThis.window = {
    location: { href: "http://127.0.0.1:8011/web/assistente" },
    history: { replaceState() {} }, crypto: { randomUUID: () => "category-ui" },
    fetch: async () => response({ conversation_id: 8, kind: "text", message: "Há uma mensagem para revisar.",
      email_items: [{ subject: "Consulta comercial", sender: "Cliente sintético", received_at: "2026-10-02T10:00:00-03:00",
        seen: false, summary: "Texto sintético", priority: "normal", priority_reason: "Sem prazo confirmado.",
        category: "customer_quote_request", confidence_band: "low", classification_reason: "Menção genérica a orçamento." }] }),
  };
  globalThis.document = { createElement: makeElement };
  try {
    const controller = bootstrapAssistantChat({ getElementById: (id) => elements.get(id) });
    await controller.send("Me mostre esta mensagem");
    const labels = [];
    const walk = (element) => {
      if (element.textContent) labels.push(element.textContent);
      for (const child of element.children) walk(child);
    };
    walk(elements.get("assistant-history"));
    assert.ok(labels.some((text) => text.includes("Pedido de orçamento de cliente")));
    assert.ok(labels.some((text) => text.includes("revisar")));
    assert.ok(labels.some((text) => text.includes("Menção genérica a orçamento.")));
  } finally {
    globalThis.window = oldWindow;
    globalThis.document = oldDocument;
  }
});


test("timeout is visible and retry reuses request id without duplicating user message", async () => {
  let calls = 0;
  const sample = harness({
    timeoutMs: 5,
    fetchImpl: async (_url, options) => {
      calls += 1;
      const body = JSON.parse(options.body);
      sample.requests.push(body);
      if (calls === 1) {
        return new Promise((_resolve, reject) => {
          options.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        });
      }
      return response({ conversation_id: 3, kind: "text", message: "Recuperado" });
    },
  });

  await assert.rejects(sample.controller.send("Consulta"), /demorou/i);
  const reply = await sample.controller.retry();

  assert.equal(reply.message, "Recuperado");
  assert.equal(sample.requests[0].request_id, sample.requests[1].request_id);
  assert.equal(sample.events.filter(([type]) => type === "user").length, 1);
  assert.deepEqual(sample.events.at(-1), ["busy", false]);
});


test("retryable assistant errors keep the same request and do not duplicate the user bubble", async () => {
  let calls = 0;
  const sample = harness({
    fetchImpl: async (_url, options) => {
      calls += 1;
      const payload = JSON.parse(options.body);
      sample.requests.push(payload);
      return calls === 1
        ? response({ conversation_id: 7, kind: "error", retryable: true, message: "Ollama offline." })
        : response({ conversation_id: 7, kind: "text", message: "Consulta retomada." });
    },
  });

  await sample.controller.send("Quais e-mails chegaram?");
  const reply = await sample.controller.retry();

  assert.equal(reply.message, "Consulta retomada.");
  assert.equal(sample.requests[0].request_id, sample.requests[1].request_id);
  assert.equal(sample.requests[1].retry, true);
  assert.equal(sample.events.filter(([type]) => type === "user").length, 1);
});


for (const [name, fetchImpl, pattern] of [
  ["HTTP error", async () => response({ detail: "Ollama indisponível" }, { ok: false, status: 503 }), /Ollama/],
  ["invalid JSON", async () => response("not json"), /resposta inválida/i],
  ["empty payload", async () => response({ conversation_id: 1, kind: "text", message: "" }), /resposta vazia/i],
]) {
  test(`${name} is shown and leaves chat recoverable`, async () => {
    const sample = harness({ fetchImpl });

    await assert.rejects(sample.controller.send("Oi"), pattern);

    assert.equal(sample.controller.busy, false);
    assert.deepEqual(sample.events.at(-1), ["busy", false]);
    assert.ok(sample.events.some((event) => event[0] === "retry" && event[1] === true));
  });
}
