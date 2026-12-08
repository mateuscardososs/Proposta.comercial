import { bootstrapAssistantChat } from "./assistant_chat.js";
import { createAssistantSession, normalizePageContext } from "./assistant_session.js";
import { bootstrapAssistantVoice } from "./assistant_voice_bootstrap.js";

const panel = document.getElementById("assistant-panel");
const launcher = document.getElementById("assistant-launcher");
const close = document.getElementById("assistant-close");
const contextRow = document.getElementById("assistant-context");
const contextLabel = document.getElementById("assistant-context-label");
const clear = document.getElementById("assistant-clear-context");
const session = createAssistantSession(Number(panel.dataset.actorId));

const rendered = document.querySelector("[data-assistant-page-context]")?.dataset || {};
const pageContext = normalizePageContext(Object.fromEntries(
  Object.entries(rendered).filter(([key]) => key !== "assistantPageContext").map(([key, value]) =>
    [key.replace(/[A-Z]/g, (letter) => "_" + letter.toLowerCase()), Number(value)]),
));

const contextLabels = {
  client_id: "Cliente",
  service_call_id: "Serviço",
  lancamento_id: "Lançamento",
  proposal_id: "Proposta",
  email_id: "E-mail",
};

let context = pageContext;
let opener = launcher;
let voiceStartup;
let voice;
const chat = bootstrapAssistantChat(document, {
  session,
  getPageContext: () => context,
  isOpen: () => panel.open,
});

function setContext(value) {
  context = normalizePageContext(value);
  contextLabel.textContent = Object.keys(context).map((key) => contextLabels[key]).join(" · ");
  contextRow.hidden = !Object.keys(context).length;
}

function open({ page_context, trigger } = {}) {
  setContext(page_context ?? pageContext);
  if (!panel.open) {
    opener = trigger instanceof HTMLElement ? trigger : document.activeElement;
    if (document.querySelector(".sidebar.is-open")) document.getElementById("closeMenu")?.click();
    panel.showModal();
    launcher.setAttribute("aria-expanded", "true");
    close.focus({ preventScroll: true });
  }
  chat.loadHistory();
  if (!voiceStartup) {
    voiceStartup = bootstrapAssistantVoice(document, chat, () => panel.open).then((controller) => {
      voice = controller;
    });
  }
}

function releasePanel() {
  voice?.stop();
  launcher.setAttribute("aria-expanded", "false");
  setContext(pageContext);
}

function closePanel() {
  if (!panel.open) return;
  releasePanel();
  panel.close();
  const restore = opener instanceof HTMLElement && opener.isConnected && opener !== document.body
    ? opener : launcher;
  restore.focus({ preventScroll: true });
}

launcher.addEventListener("click", () => open({ trigger: launcher }));
close.addEventListener("click", closePanel);
panel.addEventListener("cancel", (event) => {
  event.preventDefault();
  closePanel();
});
clear.addEventListener("click", () => {
  setContext({});
  document.getElementById("assistant-message").focus();
});
window.addEventListener("pagehide", () => {
  releasePanel();
  if (panel.open) panel.close();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) chat.loadHistory({ refresh: true });
});
document.querySelectorAll('form[action="/logout"]').forEach((form) => {
  form.addEventListener("submit", () => {
    releasePanel();
    session.clear();
  });
});

// Opens the same conversation on an explicitly selected e-mail or record.
window.ADassistant = { open };
if (document.querySelector("[data-assistant-auto-open]")) open({ trigger: launcher });
