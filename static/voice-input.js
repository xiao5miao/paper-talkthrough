/* Capture complete utterances so Whisper can detect the language of each one.
   Push-to-talk: a turn ends when the caller calls endTurn() (the Space key), not after a silence. */
const LocalVoiceInput = (() => {
  function create({paused = () => false, audioContext, referenceText = () => '', onStatus, onText, onError, onEmpty = () => {}}){
    let active = false, generation = 0, starting = null, endTurnNow = null;
    let stream = null, context = null, timer = null, recorder = null;
    const requests = new Set();

    function unlock(){
      try{
        const AudioContext = window.AudioContext || window.webkitAudioContext;
        if (AudioContext && (!context || context.state === 'closed')) context = audioContext ? audioContext() : new AudioContext();
        context?.resume().catch(() => {});
      }catch(error){ context = null; }
    }

    function stop(){
      active = false; generation++; starting = null;
      clearInterval(timer); timer = null; endTurnNow = null;
      if (recorder && recorder.state !== 'inactive') recorder.stop();
      recorder = null;
      stream?.getTracks().forEach(track => track.stop()); stream = null;
      if (!audioContext) context?.close().catch(() => {}); context = null;
      requests.forEach(controller => controller.abort()); requests.clear();
    }

    async function request(path, options){
      const controller = new AbortController(); requests.add(controller);
      const deadline = setTimeout(() => controller.abort(), 180000);
      try{
        const response = await fetch(path, {...options, cache:'no-store', signal:controller.signal});
        const result = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(result.detail || 'Voice recognition is unavailable. Try Call again.');
        return result;
      } finally { clearTimeout(deadline); requests.delete(controller); }
    }

    function message(error){
      if (['NotAllowedError','SecurityError'].includes(error.name)) return 'Microphone access is blocked. Allow the microphone for this site, then try Call again.';
      if (['NotFoundError','DevicesNotFoundError'].includes(error.name)) return 'No microphone was found. Connect or select a microphone, then try Call again.';
      if (['NotReadableError','TrackStartError'].includes(error.name)) return 'The microphone could not be opened. Check your system microphone access, then try Call again.';
      if (error.name === 'AbortError') return 'Voice recognition timed out. Check the server and try Call again.';
      return error.message || 'Voice input could not start. Try Call again.';
    }

    function fail(error, my){
      if (!active || my !== generation) return;
      stop(); onError(message(error));
    }

    async function begin(my){
      let acquired = null;
      try{
        if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder){
          throw new Error('Microphone capture is unavailable here. Open the localhost or HTTPS address in a browser that allows microphone access.');
        }
        onStatus('Connecting microphone…');
        acquired = await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true, noiseSuppression:true, autoGainControl:true}});
        if (!active || my !== generation){ acquired.getTracks().forEach(track => track.stop()); return; }
        stream = acquired;
        unlock();
        if (!context) throw new Error('Audio capture is unavailable in this browser. Try Call in Chrome or Safari.');
        let resumeDeadline;
        try{
          await Promise.race([context.resume(), new Promise((_, reject) => {
            resumeDeadline = setTimeout(() => reject(new Error('Audio capture did not start. Tap Call again to enable it.')), 10000);
          })]);
        }finally { clearTimeout(resumeDeadline); }
        if (!active || my !== generation) return;
        if (context.state !== 'running') throw new Error('Audio capture did not start. Tap Call again to enable it.');
        const analyser = context.createAnalyser(); analyser.fftSize = 1024;
        context.createMediaStreamSource(stream).connect(analyser);
        const samples = new Float32Array(analyser.fftSize);
        const type = ['audio/webm;codecs=opus','audio/mp4','audio/webm','audio/ogg;codecs=opus']
          .find(value => MediaRecorder.isTypeSupported(value));
        let clip = null, noise = .003, transcriptions = Promise.resolve();

        function capture(){
          if (!active || my !== generation || paused() || recorder) return;
          const current = new MediaRecorder(stream, type ? {mimeType:type} : undefined);
          const state = {started:Date.now(), lastVoice:0, voiced:0, speech:false, discard:false, ended:false, reference:'', chunks:[]};
          clip = state; recorder = current;
          current.ondataavailable = event => { if (event.data.size) state.chunks.push(event.data); };
          current.onerror = event => fail(event.error || new Error('The microphone recording stopped. Try Call again.'), my);
          current.onstop = () => {
            if (!active || my !== generation) return;
            if (recorder === current){ recorder = null; clip = null; }
            capture();
            if (state.discard) return;
            if (!state.speech || state.voiced < 150){ if (state.ended) onEmpty(); return; }
            const blob = new Blob(state.chunks, {type:current.mimeType});
            if (!blob.size) return;
            // Capture can continue through a slow transcription. Deliver turns in recording order.
            transcriptions = transcriptions.then(async () => {
              if (!active || my !== generation) return;
              onStatus('Recognizing your question…');
              await prepared;
              if (!active || my !== generation) return;
              const body = new FormData(); body.append('file', blob, 'question');
              const result = await request('/api/speech/transcribe', {method:'POST', body});
              if (!active || my !== generation) return;
              onStatus('Listening');
              if (result.text?.trim()) onText(result.text.trim(), {language:result.language, reference:state.reference});
            }).catch(error => fail(error, my));
          };
          current.start();
        }

        function finish(discard = false){
          if (!recorder || recorder.state === 'inactive') return;
          clip.discard = discard; recorder.stop();
        }
        endTurnNow = () => {
          if (!recorder || recorder.state === 'inactive'){ onEmpty(); return; }
          clip.ended = true; finish();
        };
        timer = setInterval(() => {
          if (!active || my !== generation) return;
          if (stream.getAudioTracks().every(track => track.readyState === 'ended')){
            return fail(new Error('The microphone was disconnected. Try Call again.'), my);
          }
          if (paused()){ finish(true); return; }
          capture();
          if (!clip || recorder.state !== 'recording') return;
          analyser.getFloatTimeDomainData(samples);
          let sum = 0; for (const sample of samples) sum += sample * sample;
          const rms = Math.sqrt(sum / samples.length), now = Date.now();
          if (!clip.speech && rms < noise * 2) noise = noise * .97 + rms * .03;
          if (rms > Math.max(.008, noise * 3)){
            clip.lastVoice = now; clip.voiced += 50;
            clip.reference = referenceText() || clip.reference;
            if (clip.voiced >= 150 && !clip.speech){ clip.speech = true; onStatus('Hearing you…'); }
          }
          // No waiting for silence: the turn ends when you press Space. Very long recordings are still sent.
          if (clip.speech && now - clip.started >= 120000) finish();
          else if (!clip.speech && now - clip.started >= 60000) finish(true);
        }, 50);
        // Keep the first question even when the model is still warming up.
        const prepared = request('/api/speech/prepare', {method:'POST'});
        capture(); onStatus('Listening');
        await prepared;
      }catch(error){
        if (acquired && acquired !== stream) acquired.getTracks().forEach(track => track.stop());
        fail(error, my);
      }
    }

    function start(){
      if (active) return starting || Promise.resolve();
      active = true; const my = ++generation;
      starting = begin(my).finally(() => { if (my === generation) starting = null; });
      return starting;
    }
    // Send what you've said so far (the Space key)
    function endTurn(){ if (endTurnNow) endTurnNow(); else onEmpty(); }
    return {start, stop, unlock, endTurn, get active(){ return active; }};
  }
  return {create};
})();
