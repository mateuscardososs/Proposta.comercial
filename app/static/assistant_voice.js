export class VoiceSessionController {
  constructor(options) {
    this.options = options;
    const minimumSilenceMs = options.minimumSilenceMs ?? 2500;
    this.silenceMs = Math.max(options.silenceMs ?? minimumSilenceMs, minimumSilenceMs);
    this.speechThreshold = options.speechThreshold ?? 0.018;
    this.maxUtteranceMs = options.maxUtteranceMs ?? 30000;
    this.resumeDelayMs = options.resumeDelayMs ?? 450;
    this.active = false;
    this.state = "idle";
    this.generation = 0;
    this.stream = null;
    this.capture = null;
    this.currentAudio = null;
    this.lastReply = null;
    this.lastAudioBlob = null;
    this.reviewContext = null;
    this.heardSpeech = false;
    this.lastSpeechAt = 0;
    this._inFlight = Promise.resolve();
    this._utteranceTimer = 0;
    this._resumeTimer = 0;
    this._recoveryTimer = 0;
  }

  _setState(state) {
    if (state !== "listening") this._clearListeningTimers();
    this.state = state;
    this.options.onState?.(state);
  }

  _isCurrent(generation) {
    return this.active && generation === this.generation;
  }

  async start() {
    if (this.active) return;
    const generation = ++this.generation;
    this.active = true;
    this._setState("requesting");
    try {
      const stream = await this.options.getStream();
      if (!this._isCurrent(generation)) {
        releaseStream(stream);
        return;
      }
      this.stream = stream;
      this._beginListening(generation);
    } catch (error) {
      if (generation !== this.generation) return;
      const microphoneWasGranted = Boolean(this.stream);
      this.capture?.cancel();
      this.capture = null;
      releaseStream(this.stream);
      this.stream = null;
      this.active = false;
      this._setState("idle");
      this.options.onError?.(new Error(microphoneErrorMessage(error, microphoneWasGranted)));
    }
  }

  _beginListening(generation) {
    if (!this._isCurrent(generation) || !this.stream) return;
    this.heardSpeech = false;
    this.lastSpeechAt = 0;
    this.reviewContext = this.options.getReviewContext?.();
    this.capture = this.options.captureFactory(
      this.stream,
      (level, now) => this.observeLevel(level, now),
    );
    this.capture.start();
    this._setState("listening");
    this._utteranceTimer = setTimeout(() => this._finishUtterance(), this.maxUtteranceMs);
  }

  observeLevel(level, now = performance.now()) {
    if (!this.active || this.state !== "listening") return;
    this.options.onLevel?.(level);
    if (level >= this.speechThreshold) {
      this.heardSpeech = true;
      this.lastSpeechAt = now;
      return;
    }
    if (this.heardSpeech && now - this.lastSpeechAt >= this.silenceMs) {
      this._inFlight = this._finishUtterance();
    }
  }

  _finishUtterance() {
    if (!this.active || this.state !== "listening" || !this.capture) {
      return Promise.resolve();
    }
    const generation = this.generation;
    const capture = this.capture;
    this.capture = null;
    this.lastAudioBlob = null;
    this.lastReply = null;
    this._setState("transcribing");
    const work = this._processUtterance(capture, generation);
    this._inFlight = work;
    return work;
  }

  async _processUtterance(capture, generation) {
    try {
      const blob = await capture.stop();
      if (!this._isCurrent(generation)) return;
      const transcript = await this.options.transcribe(blob);
      if (!this._isCurrent(generation)) return;
      const text = String(transcript?.text || "").trim();
      if (!text) throw new Error("Não foi possível reconhecer uma fala. Tente novamente.");
      if (this.options.requireReview !== false) {
        this._setState("reviewing");
        this.options.onTranscript?.(text);
        return;
      }
      await this._sendReviewed(text, generation);
    } catch (error) {
      if (!this._isCurrent(generation)) return;
      this._recoverSession(error instanceof Error ? error : new Error(String(error)), generation);
    }
  }

  submitTranscript(text) {
    if (!this.active || this.state !== "reviewing") return Promise.resolve();
    const reviewed = String(text || "").trim();
    if (!reviewed) return Promise.resolve();
    this._inFlight = this._sendReviewed(reviewed, this.generation);
    return this._inFlight;
  }

  discardTranscript() {
    if (!this.active || this.state !== "reviewing") return;
    this._setState("waiting");
    this._scheduleListeningResume(this.generation);
  }

  async _sendReviewed(text, generation) {
    this._setState("processing");
    try {
      const reply = await this.options.sendText(text, this.reviewContext);
      if (!this._isCurrent(generation)) return;
      this.lastReply = reply;
      this.lastAudioBlob = null;
      this.options.onReply?.(reply);
      await this._requestSpeech(reply, generation);
    } catch (error) {
      if (!this._isCurrent(generation)) return;
      this._recoverSession(error instanceof Error ? error : new Error(String(error)), generation);
    }
  }

  async _requestSpeech(reply, generation) {
    clearTimeout(this._recoveryTimer);
    this._recoveryTimer = 0;
    this._setState("synthesizing");
    try {
      const blob = await this.options.synthesize(reply);
      if (!this._isCurrent(generation)) return;
      this.lastAudioBlob = blob;
      this._startPlayback(blob, generation);
    } catch (error) {
      if (!this._isCurrent(generation)) return;
      this._recoverSession(new Error(
        `A resposta foi concluida, mas o audio falhou: ${error.message || error}`,
      ), generation);
    }
  }

  _startPlayback(blob, generation) {
    if (!this._isCurrent(generation)) return;
    this.currentAudio?.stop();
    const audio = this.options.audioFactory(blob);
    this.currentAudio = audio;
    this._setState("speaking");
    Promise.resolve(audio.play()).then(
      () => this._afterPlayback(audio, generation),
      (error) => {
        if (!this._isCurrent(generation) || this.currentAudio !== audio) return;
        this.currentAudio = null;
        this._recoverSession(error instanceof Error ? error : new Error(String(error)), generation);
      },
    );
  }

  _afterPlayback(audio, generation) {
    if (!this._isCurrent(generation) || this.currentAudio !== audio) return;
    this.currentAudio = null;
    this._scheduleListeningResume(generation);
  }

  stopPlayback() {
    if (!this.currentAudio) return;
    const audio = this.currentAudio;
    this.currentAudio = null;
    audio.stop();
    if (this.active) this._scheduleListeningResume(this.generation);
  }

  async repeatSpeech() {
    if (!this.active || !this.lastAudioBlob || !["listening", "speaking", "error"].includes(this.state)) return;
    if (this.capture) {
      this.capture.cancel();
      this.capture = null;
    }
    this._startPlayback(this.lastAudioBlob, this.generation);
  }

  async retrySpeech() {
    if (!this.active || !this.lastReply || !["listening", "error"].includes(this.state)) return;
    this.capture?.cancel();
    this.capture = null;
    await this._requestSpeech(this.lastReply, this.generation);
  }

  stop() {
    ++this.generation;
    this.active = false;
    this._clearSessionTimers();
    this.capture?.cancel();
    this.capture = null;
    this.currentAudio?.stop();
    this.currentAudio = null;
    releaseStream(this.stream);
    this.stream = null;
    this.reviewContext = null;
    this.lastAudioBlob = null;
    this.lastReply = null;
    this.options.onLevel?.(0);
    this._setState("idle");
  }

  _failSession(error) {
    ++this.generation;
    this.active = false;
    this._clearSessionTimers();
    this.capture?.cancel();
    this.capture = null;
    this.currentAudio?.stop();
    this.currentAudio = null;
    releaseStream(this.stream);
    this.stream = null;
    this.options.onLevel?.(0);
    this._setState("error");
    this.options.onError?.(error);
  }

  _clearListeningTimers() {
    clearTimeout(this._utteranceTimer);
    this._utteranceTimer = 0;
  }

  _clearSessionTimers() {
    this._clearListeningTimers();
    clearTimeout(this._resumeTimer);
    clearTimeout(this._recoveryTimer);
    this._resumeTimer = 0;
    this._recoveryTimer = 0;
  }

  _scheduleListeningResume(generation) {
    if (!this._isCurrent(generation)) return;
    clearTimeout(this._resumeTimer);
    this._resumeTimer = setTimeout(() => {
      this._resumeTimer = 0;
      if (!this._isCurrent(generation)) return;
      try {
        this._beginListening(generation);
      } catch (error) {
        this._recoverSession(error instanceof Error ? error : new Error(String(error)), generation);
      }
    }, this.resumeDelayMs);
  }

  _recoverSession(error, generation) {
    if (!this._isCurrent(generation)) return;
    this.capture?.cancel();
    this.capture = null;
    this.currentAudio?.stop();
    this.currentAudio = null;
    this.options.onLevel?.(0);
    this._setState("error");
    this.options.onError?.(error);
    clearTimeout(this._recoveryTimer);
    this._recoveryTimer = setTimeout(() => {
      this._recoveryTimer = 0;
      this._scheduleListeningResume(generation);
    }, this.options.errorRecoveryDelayMs ?? 1400);
  }

  whenSettled() {
    return this._inFlight;
  }
}


export function voiceInputConstraints() {
  return {
    audio: {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  };
}


export function microphoneErrorMessage(error, microphoneWasGranted = false) {
  if (microphoneWasGranted) {
    return "O navegador permitiu o microfone, mas não conseguiu gravar neste formato.";
  }
  if (error?.name === "NotAllowedError" || error?.name === "SecurityError") {
    return "A permissão do microfone foi negada. Libere o microfone para este endereço nas configurações do navegador.";
  }
  if (error?.name === "NotFoundError" || error?.name === "DevicesNotFoundError") {
    return "Nenhum microfone foi encontrado. Conecte ou selecione um microfone e tente novamente.";
  }
  if (error?.name === "NotReadableError" || error?.name === "TrackStartError") {
    return "O microfone está em uso por outro aplicativo ou não pôde ser iniciado. Feche o outro aplicativo e tente novamente.";
  }
  return "Não foi possível acessar o microfone. Verifique a permissão do navegador.";
}


export function createBrowserCapture(stream, onLevel) {
  const mimeType = selectMimeType();
  const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
  const chunks = [];
  let stopped = false;
  let resolveStop;
  const stoppedPromise = new Promise((resolve) => { resolveStop = resolve; });
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  const context = new AudioContextClass();
  const source = context.createMediaStreamSource(stream);
  const analyser = context.createAnalyser();
  analyser.fftSize = 1024;
  const samples = new Uint8Array(analyser.fftSize);
  source.connect(analyser);
  let animationFrame = 0;
  let contextClosed = false;

  function closeContext() {
    if (contextClosed) return;
    contextClosed = true;
    Promise.resolve(context.close()).catch(() => {});
  }

  recorder.addEventListener("dataavailable", (event) => {
    if (event.data?.size) chunks.push(event.data);
  });
  recorder.addEventListener("stop", () => {
    stopped = true;
    cancelAnimationFrame(animationFrame);
    closeContext();
    resolveStop(new Blob(chunks, { type: recorder.mimeType || mimeType || "audio/webm" }));
  });

  function sample() {
    if (stopped) return;
    analyser.getByteTimeDomainData(samples);
    let squared = 0;
    for (const value of samples) {
      const normalized = (value - 128) / 128;
      squared += normalized * normalized;
    }
    onLevel(Math.sqrt(squared / samples.length), performance.now());
    animationFrame = requestAnimationFrame(sample);
  }

  return {
    start() {
      recorder.start(250);
      animationFrame = requestAnimationFrame(sample);
    },
    stop() {
      if (recorder.state !== "inactive") recorder.stop();
      return stoppedPromise;
    },
    cancel() {
      if (recorder.state !== "inactive") recorder.stop();
      stopped = true;
      cancelAnimationFrame(animationFrame);
      closeContext();
    },
  };
}


export function createBrowserAudio(blob) {
  const url = URL.createObjectURL(blob);
  const element = new Audio(url);
  let settled = false;
  let resolvePlayback;
  let rejectPlayback;
  const playback = new Promise((resolve, reject) => {
    resolvePlayback = resolve;
    rejectPlayback = reject;
  });
  const finish = () => {
    if (settled) return;
    settled = true;
    URL.revokeObjectURL(url);
    resolvePlayback();
  };
  element.addEventListener("ended", finish, { once: true });
  element.addEventListener("error", () => {
    if (settled) return;
    settled = true;
    URL.revokeObjectURL(url);
    rejectPlayback(new Error("Nao foi possivel reproduzir a resposta."));
  }, { once: true });
  return {
    async play() {
      try {
        await element.play();
      } catch (error) {
        if (!settled) {
          settled = true;
          URL.revokeObjectURL(url);
        }
        throw error;
      }
      return playback;
    },
    stop() {
      element.pause();
      element.currentTime = 0;
      finish();
    },
  };
}


function selectMimeType() {
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
  return candidates.find((type) => MediaRecorder.isTypeSupported(type)) || "";
}


function releaseStream(stream) {
  stream?.getTracks?.().forEach((track) => track.stop());
}
