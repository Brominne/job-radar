(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => (window.CloudMarkdown ? window.CloudMarkdown.esc(s) : String(s ?? ''));
  const icon = (name, size = 16, cls = '') => (window.CCIcon ? window.CCIcon(name, size, cls) : '');

  const MAX_RECORD_SEC = 180;
  const MIN_RECORD_MS = 350;
  const WARMUP_REFRESH_MS = 20000;

  let mode = 'idle'; // 'idle' | 'recording' | 'transcribing' | 'error'
  let mediaStream = null;
  let recorder = null;
  let chunks = [];
  let chosenMime = '';
  let startedAt = 0;
  let lastWarmupAt = 0;
  let durationSec = 0;
  let timerId = 0;
  let audioCtx = null;
  let analyser = null;
  let meterRaf = 0;
  let discarded = false;
  let lastPayload = null; // { data_base64, mime, filename, durationSec }
  let lastErrorShort = '';
  let lastErrorDetail = '';

  function fmtDur(sec) {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${r < 10 ? '0' : ''}${r}`;
  }

  function pickMimeType() {
    if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
      return '';
    }
    const candidates = [
      'audio/webm;codecs=opus',
      'audio/webm',
      'audio/mp4',
      'audio/ogg;codecs=opus',
    ];
    for (const c of candidates) {
      try {
        if (MediaRecorder.isTypeSupported(c)) return c;
      } catch {}
    }
    return '';
  }

  function extForMime(mime) {
    const m = String(mime || '').toLowerCase();
    if (m.includes('mp4') || m.includes('aac') || m.includes('m4a')) return 'm4a';
    if (m.includes('ogg')) return 'ogg';
    if (m.includes('wav')) return 'wav';
    return 'webm';
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || '');
        const idx = res.indexOf(',');
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(new Error('录音读取失败'));
      reader.readAsDataURL(blob);
    });
  }

  function releaseMedia() {
    clearInterval(timerId);
    timerId = 0;
    if (meterRaf) {
      cancelAnimationFrame(meterRaf);
      meterRaf = 0;
    }
    if (audioCtx) {
      try { audioCtx.close(); } catch {}
      audioCtx = null;
      analyser = null;
    }
    if (mediaStream) {
      try {
        mediaStream.getTracks().forEach((t) => t.stop());
      } catch {}
      mediaStream = null;
    }
    recorder = null;
  }

  function updateButton() {
    const btn = $('voiceBtn');
    if (!btn) return;
    btn.classList.toggle('recording', mode === 'recording');
    btn.classList.toggle('busy', mode === 'transcribing');
    btn.disabled = mode === 'transcribing';
    if (mode === 'recording') {
      btn.title = '完成录音';
      btn.setAttribute('aria-label', '完成录音');
      btn.innerHTML = icon('stop', 15);
    } else {
      btn.title = '语音输入';
      btn.setAttribute('aria-label', '语音输入');
      btn.innerHTML = icon('mic', 16);
    }
  }

  function renderBar() {
    const bar = $('voiceBar');
    if (!bar) return;
    updateButton();

    if (mode === 'idle') {
      bar.classList.add('hidden');
      bar.classList.remove('recording', 'transcribing', 'error');
      bar.innerHTML = '';
      return;
    }

    bar.classList.remove('hidden', 'recording', 'transcribing', 'error');
    bar.classList.add(mode);

    if (mode === 'recording') {
      bar.innerHTML = `
        <div class="voice-status">
          <span class="voice-dot" aria-hidden="true"></span>
          <div class="voice-meter" id="voiceMeter" aria-hidden="true">
            <span class="voice-meter-bar" data-lvl="1"></span>
            <span class="voice-meter-bar" data-lvl="2"></span>
            <span class="voice-meter-bar" data-lvl="1"></span>
            <span class="voice-meter-bar" data-lvl="2"></span>
            <span class="voice-meter-bar" data-lvl="1"></span>
          </div>
          <span class="voice-time" id="voiceTime">${fmtDur(durationSec)}</span>
        </div>
        <div class="voice-actions">
          <button type="button" class="voice-act-btn" data-voice-act="cancel">取消</button>
          <button type="button" class="voice-act-btn primary" data-voice-act="finish">${icon('check', 13)}完成</button>
        </div>
      `;
      return;
    }

    if (mode === 'transcribing') {
      const durText = durationSec >= 1 ? ` · ${fmtDur(durationSec)}` : '';
      bar.innerHTML = `
        <div class="voice-status">
          <span class="load-spinner" aria-hidden="true"></span>
          <span class="voice-label">识别中…${esc(durText)}</span>
        </div>
      `;
      return;
    }

    if (mode === 'error') {
      const retryBtn = lastPayload
        ? '<button type="button" class="voice-act-btn primary" data-voice-act="retry">重试</button>'
        : '';
      bar.innerHTML = `
        <div class="voice-status" title="${esc(lastErrorDetail || lastErrorShort)}">
          <span class="voice-err-text">${esc(lastErrorShort || '语音识别失败')}</span>
        </div>
        <div class="voice-actions">
          ${retryBtn}
          <button type="button" class="voice-act-btn" data-voice-act="dismiss">关闭</button>
        </div>
      `;
    }
  }

  function startMeter(stream) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    try {
      audioCtx = new AudioCtx();
      const src = audioCtx.createMediaStreamSource(stream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      const buf = new Uint8Array(analyser.frequencyBinCount);
      const weights = [0.75, 1.0, 1.2, 0.95, 0.7];
      let lastTick = 0;

      const tick = (now) => {
        if (mode !== 'recording' || !analyser) return;
        meterRaf = requestAnimationFrame(tick);
        if (now - lastTick < 90) return;
        lastTick = now;
        analyser.getByteTimeDomainData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i++) {
          const d = (buf[i] - 128) / 128;
          sum += d * d;
        }
        const rms = Math.sqrt(sum / buf.length);
        const norm = Math.min(1, rms * 5.2);
        const meter = $('voiceMeter');
        if (!meter) return;
        const bars = meter.children;
        for (let i = 0; i < bars.length; i++) {
          const jitter = 0.85 + 0.3 * Math.sin(now * 0.015 + i * 1.4);
          const v = norm * weights[i % weights.length] * jitter;
          const lvl = v > 0.65 ? 4 : v > 0.4 ? 3 : v > 0.18 ? 2 : v > 0.05 ? 1 : 0;
          bars[i].dataset.lvl = String(lvl);
        }
      };
      meterRaf = requestAnimationFrame(tick);
    } catch {
      // AudioContext meter is optional; recording still works without it
    }
  }

  function insertTranscript(text) {
    const clean = String(text || '').trim();
    if (!clean) return;
    const ta = $('promptInput');
    if (!ta) return;

    const val = ta.value;
    const hasSel = typeof ta.selectionStart === 'number' && typeof ta.selectionEnd === 'number';
    const start = hasSel ? ta.selectionStart : val.length;
    const end = hasSel ? ta.selectionEnd : val.length;
    const before = val.slice(0, start);
    const after = val.slice(end);

    // Add a space only when joining two ASCII/alphanumeric words directly
    const needLeadSpace = before.length > 0 && /[A-Za-z0-9]$/.test(before) && /^[A-Za-z0-9]/.test(clean);
    const needTrailSpace = after.length > 0 && /[A-Za-z0-9]$/.test(clean) && /^[A-Za-z0-9]/.test(after);
    const inserted = `${needLeadSpace ? ' ' : ''}${clean}${needTrailSpace ? ' ' : ''}`;

    ta.value = before + inserted + after;
    const nextPos = before.length + inserted.length;
    try {
      ta.setSelectionRange(nextPos, nextPos);
    } catch {}
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    try {
      ta.focus({ preventScroll: true });
    } catch {}
  }

  async function sendPayload(payload) {
    mode = 'transcribing';
    durationSec = payload.durationSec || durationSec;
    lastPayload = payload;
    lastErrorShort = '';
    lastErrorDetail = '';
    renderBar();

    try {
      const api = window.CCApp?.apiJson;
      if (!api) throw new Error('客户端未就绪');
      const data = await api('./api/voice/transcribe', {
        method: 'POST',
        timeoutMs: 45000,
        body: JSON.stringify({
          data_base64: payload.data_base64,
          mime: payload.mime,
          filename: payload.filename,
        }),
      });
      const text = String(data?.text || '').trim();
      lastPayload = null;
      mode = 'idle';
      renderBar();
      if (text) {
        insertTranscript(text);
      } else {
        window.CCApp?.showToast?.('未识别到语音');
      }
    } catch (err) {
      const detail = err?.message || String(err || '语音识别失败');
      lastErrorDetail = detail;
      if (detail.includes('暂不可用') || detail.includes('在线')) {
        lastErrorShort = '语音服务离线';
      } else if (detail.includes('超时')) {
        lastErrorShort = '识别超时';
      } else if (detail.includes('网络')) {
        lastErrorShort = '网络中断';
      } else {
        lastErrorShort = '识别失败';
      }
      mode = 'error';
      renderBar();
    }
  }

  function triggerWarmup() {
    lastWarmupAt = Date.now();
    const api = window.CCApp?.apiJson;
    if (!api) return;
    api('./api/voice/warmup', {
      method: 'POST',
      timeoutMs: 4000,
      body: '{}',
    }).catch(() => {});
  }

  async function startRecording() {
    if (mode === 'recording' || mode === 'transcribing') return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === 'undefined') {
      lastPayload = null;
      lastErrorShort = '浏览器不支持录音';
      lastErrorDetail = '需要 HTTPS 环境且浏览器支持 MediaRecorder';
      mode = 'error';
      renderBar();
      return;
    }

    // Pre-load Qwen3-ASR from RAM into VRAM immediately so it is already hot when user finishes speaking.
    triggerWarmup();

    discarded = false;
    chunks = [];
    lastPayload = null;
    lastErrorShort = '';
    lastErrorDetail = '';

    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (err) {
      const name = err?.name || '';
      lastErrorDetail = err?.message || name || '麦克风权限被拒绝';
      lastErrorShort = name === 'NotAllowedError' || name === 'PermissionDeniedError'
        ? '未授权麦克风'
        : '无法打开麦克风';
      mode = 'error';
      renderBar();
      return;
    }

    chosenMime = pickMimeType();
    try {
      recorder = chosenMime
        ? new MediaRecorder(mediaStream, { mimeType: chosenMime })
        : new MediaRecorder(mediaStream);
    } catch {
      try {
        chosenMime = '';
        recorder = new MediaRecorder(mediaStream);
      } catch (err) {
        releaseMedia();
        lastErrorShort = '无法启动录音';
        lastErrorDetail = err?.message || String(err);
        mode = 'error';
        renderBar();
        return;
      }
    }

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };

    recorder.onstop = async () => {
      const elapsedMs = Date.now() - startedAt;
      const mime = recorder?.mimeType || chosenMime || 'audio/webm';
      const localChunks = chunks.slice();
      chunks = [];
      releaseMedia();

      if (discarded) {
        mode = 'idle';
        renderBar();
        return;
      }

      if (elapsedMs < MIN_RECORD_MS || !localChunks.length) {
        mode = 'idle';
        renderBar();
        window.CCApp?.showToast?.('录音时间太短');
        return;
      }

      const blob = new Blob(localChunks, { type: mime });
      if (!blob.size) {
        mode = 'idle';
        renderBar();
        window.CCApp?.showToast?.('未录到音频');
        return;
      }

      try {
        const b64 = await blobToBase64(blob);
        await sendPayload({
          data_base64: b64,
          mime,
          filename: `voice.${extForMime(mime)}`,
          durationSec: Math.max(1, Math.round(elapsedMs / 1000)),
        });
      } catch (err) {
        lastErrorShort = '录音处理失败';
        lastErrorDetail = err?.message || String(err);
        mode = 'error';
        renderBar();
      }
    };

    recorder.onerror = () => {
      releaseMedia();
      lastErrorShort = '录音中断';
      lastErrorDetail = 'MediaRecorder 发生错误';
      mode = 'error';
      renderBar();
    };

    startedAt = Date.now();
    durationSec = 0;
    mode = 'recording';
    renderBar();
    startMeter(mediaStream);

    try {
      recorder.start(250);
    } catch {
      recorder.start();
    }

    timerId = setInterval(() => {
      if (mode !== 'recording') return;
      durationSec = (Date.now() - startedAt) / 1000;
      const tEl = $('voiceTime');
      if (tEl) tEl.textContent = fmtDur(durationSec);
      if (Date.now() - lastWarmupAt >= WARMUP_REFRESH_MS) {
        triggerWarmup();
      }
      if (durationSec >= MAX_RECORD_SEC) {
        finishRecording();
      }
    }, 250);
  }

  function finishRecording() {
    if (mode !== 'recording') return;
    discarded = false;
    if (recorder && recorder.state !== 'inactive') {
      try {
        recorder.stop();
      } catch {
        releaseMedia();
        mode = 'idle';
        renderBar();
      }
    } else {
      releaseMedia();
      mode = 'idle';
      renderBar();
    }
  }

  function cancelRecording() {
    if (mode === 'recording') {
      discarded = true;
      if (recorder && recorder.state !== 'inactive') {
        try {
          recorder.stop();
          return;
        } catch {}
      }
      releaseMedia();
    }
    lastPayload = null;
    mode = 'idle';
    renderBar();
  }

  function init() {
    const btn = $('voiceBtn');
    const bar = $('voiceBar');
    if (!btn || !bar) return;

    updateButton();

    btn.addEventListener('click', () => {
      if (mode === 'recording') {
        finishRecording();
      } else if (mode === 'idle' || mode === 'error') {
        startRecording();
      }
    });

    bar.addEventListener('click', (e) => {
      const actBtn = e.target.closest('[data-voice-act]');
      if (!actBtn) return;
      const act = actBtn.dataset.voiceAct;
      if (act === 'cancel' || act === 'dismiss') {
        cancelRecording();
      } else if (act === 'finish') {
        finishRecording();
      } else if (act === 'retry' && lastPayload) {
        sendPayload(lastPayload);
      }
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && mode === 'recording') {
        e.preventDefault();
        cancelRecording();
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (document.hidden && mode === 'recording') {
        finishRecording();
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
