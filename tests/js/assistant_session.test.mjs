import assert from "node:assert/strict";
import test from "node:test";
import { controlIntent, createAssistantSession, historyPreviewToken } from "../../app/static/assistant_session.js";

function storage() {
  const entries = new Map();
  return {
    entries,
    getItem: (key) => entries.get(key),
    setItem: (key, value) => entries.set(key, value),
    removeItem: (key) => entries.delete(key),
  };
}

const action = { action_id: 32, action_type: "settle_lancamento", confirmation_token: "fake-token", amount: 500 };

test("reload reuses only the signed-in user's conversation and action metadata", () => {
  const store = storage();
  const current = createAssistantSession(7, () => store);
  current.setConversation(24);
  current.setPreview(action);
  const reloaded = createAssistantSession(7, () => store);
  assert.equal(reloaded.conversationId, 24);
  assert.equal(reloaded.getPreview(32).token, "fake-token");
  assert.doesNotMatch([...store.entries.values()][0], /amount|500/);
  assert.equal(createAssistantSession(8, () => store).conversationId, null);
  current.clear();
  assert.equal(createAssistantSession(7, () => store).getPreview(32), null);
});

test("a swapped token cannot extend the finance preview and history must match the action", () => {
  const current = createAssistantSession(null);
  current.setConversation(24);
  current.setPreview(action, Date.now() - 120000);
  const deadline = current.getPreview(32).expiresAt;
  current.setPreview({ ...action, confirmation_token: "rotated" });
  assert.equal(current.getPreview(32).expiresAt, deadline);
  assert.equal(historyPreviewToken({ kind: "success", details: action }, current.getPreview(32)), null);
  assert.equal(historyPreviewToken({ kind: "confirmation", details: { ...action, action_id: 33 } }, current.getPreview(32)), null);
  assert.equal(historyPreviewToken({ kind: "confirmation", details: action }, current.getPreview(32)), "rotated");
  current.setPreview({ ...action, action_id: 34 }, Date.now() - 16 * 60 * 1000);
  assert.equal(current.getPreview(34), null);
});

test("browser storage failure keeps a usable in-memory session", () => {
  const current = createAssistantSession(7, () => { throw new Error("blocked"); });
  current.setConversation(24);
  current.setPreview(action);
  assert.equal(current.conversationId, 24);
  assert.equal(current.getPreview(32).token, "fake-token");
  current.clear();
  assert.equal(current.getPreview(32), null);
});

test("only unambiguous, whole control phrases can affect a visible preview", () => {
  assert.equal(controlIntent("Confirmo!"), "confirm");
  assert.equal(controlIntent("Sim, pode criar."), "confirm");
  assert.equal(controlIntent("cancelar."), "cancel");
  assert.equal(controlIntent("pode salvar?"), "ambiguous");
  assert.equal(controlIntent("não cancela"), "ambiguous");
  assert.equal(controlIntent("conﬁrmo?"), "ambiguous");
  assert.equal(controlIntent("ｎão cancela"), "ambiguous");
  assert.equal(controlIntent("Ｃａｎｃｅｌａｒ？"), "ambiguous");
  assert.equal(controlIntent("não pode salvar"), null);
  assert.equal(controlIntent("quando posso cancelar?"), null);
  assert.equal(controlIntent("pode salvar e depois verificar"), null);
});

test("each pending preview keeps its token when another preview is resolved", () => {
  const store = storage();
  const current = createAssistantSession(7, () => store);
  current.setConversation(24);
  current.setPreview(action);
  current.setPreview({ action_id: 33, action_type: "create_task", confirmation_token: "second-token" });
  const reloaded = createAssistantSession(7, () => store);
  assert.equal(reloaded.getPreview(32).token, "fake-token");
  assert.equal(reloaded.getPreview(33).token, "second-token");
  reloaded.clearPreview(33);
  assert.equal(reloaded.getPreview(32).token, "fake-token");
  assert.equal(reloaded.getPreview(33), null);
});
