import { fetchWithTimeout, responseJson } from "./assistant_chat.js";
import {
  VoiceSessionController,
  createBrowserAudio,
  createBrowserCapture,
  voiceInputConstraints,
} from "./assistant_voice.js";

export async function bootstrapAssistantVoice(root, chat, isOpen) {
  const voiceStart = root.getElementById("voice-start");
  const voiceStop = root.getElementById("voice-stop");
  const voiceRepeat = root.getElementById("voice-repeat");
  const voiceEnd = root.getElementById("voice-end");
  const voiceState = root.getElementById("voice-state");
  const voiceLevel = root.getElementById("voice-level");
  const review = root.getElementById("voice-transcript-review");
  const transcript = root.getElementById("voice-transcript");
  const reviewDiscard = root.getElementById("voice-transcript-discard");
  const form = root.getElementById("assistant-form");
  let controller;
  let voiceReady = false;

  const labels = {
    idle: "",
    requesting: "Aguardando permissão do microfone…",
    listening: "Ouvindo…",
    transcribing: "Transcrevendo sua fala…",
    reviewing: "",
    waiting: "Preparando o microfone…",
    processing: "Processando o pedido…",
    synthesizing: "Preparando o áudio…",
    speaking: "Falando…",
    error: "A voz encontrou um problema. Você pode continuar por texto.",
  };

  function renderState(state) {
    const active = controller.active;
    voiceState.dataset.state = state;
    voiceState.textContent = labels[state];
    voiceStart.hidden = active;
    voiceStart.disabled = !voiceReady;
    voiceStop.hidden = state !== "speaking";
    voiceRepeat.hidden = !active || (!controller.lastAudioBlob && !controller.lastReply)
      || !["listening", "error"].includes(state);
    voiceEnd.hidden = !active;
    const reviewing = state === "reviewing";
    review.hidden = !reviewing;
    form.hidden = reviewing;
    if (!reviewing) transcript.value = "";
    voiceLevel.hidden = state !== "listening";
    if (voiceLevel.hidden) voiceLevel.value = 0;
  }

  async function transcribe(blob) {
    const body = new FormData();
    body.append("audio", blob, "fala.webm");
    const response = await fetchWithTimeout(window.fetch.bind(window), "/api/assistant/voice/transcriptions", {
      method: "POST",
      body,
    }, 70000);
    return responseJson(response);
  }

  async function synthesize(reply) {
    const response = await fetchWithTimeout(window.fetch.bind(window), "/api/assistant/voice/speech", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: reply.spoken_message || reply.message, kind: reply.kind }),
    }, 40000);
    if (!response.ok) await responseJson(response);
    return response.blob();
  }

  function unavailable(message) {
    voiceState.textContent = message;
    voiceState.dataset.state = "error";
    return null;
  }

  if (!window.isSecureContext) {
    return unavailable("O microfone precisa de um endereço HTTPS ou do acesso local. Você pode digitar sua mensagem.");
  }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !(window.AudioContext || window.webkitAudioContext)) {
    return unavailable("O microfone não está disponível neste navegador. Você pode digitar sua mensagem.");
  }

  voiceState.textContent = "Verificando o microfone…";
  try {
    const response = await fetchWithTimeout(
      window.fetch.bind(window), "/api/assistant/voice/status", { cache: "no-store" }, 15000,
    );
    const configuration = await responseJson(response);
    voiceReady = configuration.enabled && configuration.transcription_available;
    if (!voiceReady) return unavailable("A transcrição está indisponível. Você pode digitar sua mensagem.");
    controller = new VoiceSessionController({
      getStream: () => navigator.mediaDevices.getUserMedia(voiceInputConstraints()),
      captureFactory: createBrowserCapture,
      transcribe,
      sendText: (text, preview) => chat.sendReviewed(text, { source: "voice", preview }),
      getReviewContext: () => chat.currentAction(),
      synthesize: configuration.synthesis_available
        ? synthesize
        : async () => { throw new Error("Leia a resposta no painel."); },
      audioFactory: createBrowserAudio,
      silenceMs: Math.max(configuration.silence_ms || 0, 2500),
      maxUtteranceMs: configuration.max_duration_seconds * 1000,
      resumeDelayMs: 500,
      onState: renderState,
      onLevel: (level) => { voiceLevel.value = Math.min(1, level * 8); },
      onTranscript: (text) => {
        transcript.value = text;
        if (isOpen()) transcript.focus();
      },
      onError: (error) => {
        renderState("error");
        voiceState.textContent = error.message;
      },
    });
    renderState("idle");
  } catch (_error) {
    return unavailable("Não foi possível verificar o microfone. Você pode digitar sua mensagem.");
  }

  voiceStart.addEventListener("click", () => {
    if (chat.busy) return;
    controller.start();
    if (isOpen()) voiceEnd.focus();
  });
  voiceStop.addEventListener("click", () => {
    controller.stopPlayback();
    if (!voiceEnd.hidden) voiceEnd.focus();
  });
  voiceRepeat.addEventListener("click", () => {
    if (controller.lastAudioBlob) controller.repeatSpeech();
    else controller.retrySpeech();
    if (!voiceEnd.hidden) voiceEnd.focus();
  });
  voiceEnd.addEventListener("click", () => {
    controller.stop();
    if (isOpen()) voiceStart.focus();
  });
  review.addEventListener("submit", (event) => {
    event.preventDefault();
    if (chat.busy) return;
    const text = transcript.value.trim();
    if (text) controller.submitTranscript(text);
    if (!voiceEnd.hidden) voiceEnd.focus();
  });
  reviewDiscard.addEventListener("click", () => {
    controller.discardTranscript();
    if (!voiceEnd.hidden) voiceEnd.focus();
  });
  return controller;
}
