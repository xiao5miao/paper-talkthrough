/* Speech shared by the desktop and mobile call players. */
const CallSpeech = (() => {
  const segmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter(undefined, {granularity:'word'}) : null;
  function words(text){
    const value = text.normalize('NFKC').toLowerCase();
    return segmenter ? Array.from(segmenter.segment(value)).filter(s => s.isWordLike).map(s => s.segment)
      : value.match(/\p{Script=Han}|[\p{L}\p{N}][\p{L}\p{N}\p{M}']*/gu) || [];
  }
  function isUserSpeech(text, reference){
    const user = words(text);
    if (!user.length) return false;
    if (!reference) return true;
    if (/^(wait|stop|hold on|hang on|等一下|等等|停|打断一下|不对)/i.test(text)) return true;
    const spoken = new Set(words(reference));
    return user.filter(word => spoken.has(word)).length / user.length < .5;
  }

  function sentenceCut(text, final, first){
    if (final) return text.length;
    const complete = text.match(/^[\s\S]*(?:[.!?](?=["”’')\]]*\s)|[。！？؟।॥။።｡])["”’')\]」』】]*/u);
    if (complete) return complete[0].length;
    const clause = text.match(first ? /^[\s\S]{25,}?[,;:，；：،؛、—]/u : /^[\s\S]{70,}?[,;:，；：،؛、—]/u);
    return clause ? clause[0].length : 0;
  }

  function voiceLanguage(tag){
    const lang = (tag || '').toLowerCase().replaceAll('_','-');
    if (/^(yue\b|zh-(?:hant-)?hk\b|zh-yue\b)/.test(lang)) return 'yue';
    const base = lang.split('-')[0];
    return ({jw:'jv',tl:'fil',no:'nb',cmn:'zh'})[base] || base;
  }
  function configureVoice(select, config){
    let wanted = config.voice || 'af_heart';
    try{ wanted = localStorage.getItem('ra.voice') || localStorage.getItem('ram.voice') || wanted; }catch{}
    const available = config.voices?.length ? config.voices : [wanted];
    select.replaceChildren(...available.map(name => new Option(name, name)));
    if (available.includes(wanted)) select.value = wanted;
    else if (available.includes(config.voice)) select.value = config.voice;
    select.addEventListener('change', () => {
      try{ localStorage.setItem('ra.voice', select.value); }catch{}
    });
  }
  const confirmations = {
    en:{resume:"I'll continue reading.", repeat:'Sure, here it is again.', back:'Going back one sentence.'},
    zh:{resume:'好的，继续朗读。', repeat:'好的，再读一遍。', back:'好的，回到上一句。'},
    yue:{resume:'好，继续读。', repeat:'好，再读一次。', back:'好，返去上一句。'},
  };
  function confirmation(intent, language){ return confirmations[voiceLanguage(language || 'en')]?.[intent] || ''; }
  function legacyLanguage(text, hint){
    // Older chat streams only provide the question language. Don't feed Han to an English voice.
    if (/[\p{Script=Hiragana}\p{Script=Katakana}]/u.test(text)) return 'ja';
    if (/\p{Script=Hangul}/u.test(text)) return 'ko';
    if (/\p{Script=Han}/u.test(text) && !['zh','yue','ja','ko'].includes(voiceLanguage(hint))) return 'zh';
    return hint;
  }
  let cancelDevice = null;
  function deviceGender(voice){
    const name = [voice.gender, voice.name, voice.voiceURI].filter(Boolean).join(' ').toLowerCase();
    if (/\b(female|grandma|flo|shelley|sandy|samantha|tingting|ting-ting|meijia|xiaoxiao|xiaoyi)(?:neural)?\b|女声|晓晓|晓伊/.test(name)) return 'female';
    if (/\b(male|grandpa|eddy|reed|rocko|daniel|michael|yunxi|yunjian|yunyang|yunxia)(?:neural)?\b|男声|云希|云健|云扬/.test(name)) return 'male';
    return '';
  }
  async function deviceVoice(language, selected){
    const synth = window.speechSynthesis;
    if (!synth || !language || language === 'auto') return null;
    if (!synth.getVoices().length){
      await new Promise(resolve => {
        const finish = () => { clearTimeout(timer); synth.removeEventListener('voiceschanged', finish); resolve(); };
        const timer = setTimeout(finish, 500);
        synth.addEventListener('voiceschanged', finish);
      });
    }
    const [, marker, name] = /^[a-z]([fm])_(\w+)$/.exec(selected) || [];
    const gender = ({m:'male', f:'female'})[marker];
    const matches = synth.getVoices().filter(v => v.localService && voiceLanguage(v.lang) === voiceLanguage(language));
    const score = v => {
      const names = [v.name, v.voiceURI].filter(Boolean).join(' ').toLowerCase().split(/[^a-z0-9]+/);
      const profile = deviceGender(v);
      if (gender && profile && gender !== profile) return -1;
      return (name && names.includes(name) ? 8 : 0) + (profile && gender === profile ? 4 : 0)
        + (v.lang.toLowerCase() === language.toLowerCase() ? 1 : 0);
    };
    return matches.map(voice => ({voice, score:score(voice)})).filter(v => v.score >= 0)
      .sort((a,b) => b.score - a.score)[0]?.voice;
  }
  function speakOnDevice(text, voice, speed){
    cancelDevice?.();
    return new Promise(resolve => {
      const synth = window.speechSynthesis, utterance = new SpeechSynthesisUtterance(text);
      utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = speed;
      const finish = ok => {
        clearTimeout(timer); utterance.onstart = utterance.onend = utterance.onerror = null;
        if (cancelDevice === cancel) cancelDevice = null;
        resolve(ok);
      };
      const cancel = () => { finish(false); synth.cancel(); };
      let timer = setTimeout(cancel, 5000);
      utterance.onstart = () => {
        clearTimeout(timer);
        timer = setTimeout(cancel, 15000 + 330 * Array.from(text).length / speed);
      };
      utterance.onend = () => finish(true); utterance.onerror = () => finish(false);
      cancelDevice = cancel;
      try{ synth.speak(utterance); }catch(error){ finish(false); }
    });
  }

  function replyAudio({tts, play, speed, selectedVoice, current, chunks, onSpeaking, onError, onEnd}){
    const queue = [];
    let playing = false, finished = false, reported = false;
    let pending = '', fallbackLanguage = '', started = false;
    async function pump(){
      if (playing) return;
      playing = true;
      while (queue.length && current()){
        const {text, language, speaker, audio} = queue.shift();
        const url = await audio;
        if (!current()) break;
        await onSpeaking();
        if (!current()) break;
        if (url){
          try{ if (await play(url)) continue; }catch(error){}
        }
        if (!current()) break;
        try{
          const voice = await deviceVoice(language, speaker);
          if (!current()) break;
          if (voice && await speakOnDevice(text, voice, speed())) continue;
        }catch(error){}
        if (current() && !reported){
          reported = true;
          let name = language;
          try{ name = new Intl.DisplayNames(['en'], {type:'language'}).of(language); }catch(error){}
          onError('Couldn’t play the reply in ' + name + '. Its text is shown above.');
        }
      }
      playing = false;
      if (current() && finished) onEnd();
    }
    function enqueue(phrase, language){
      for (const text of chunks(phrase)){
        queue.push({text, language, speaker:selectedVoice(), audio:tts(text, 0, language).catch(() => null)});
        started = true;
      }
      if (queue.length) pump();
    }
    return {
      push(delta, languageHint, segments){
        if (Array.isArray(segments)){
          for (const part of segments) enqueue(part.text, part.language);
          return;
        }
        // Older servers stream plain text without speech segments.
        pending += delta; fallbackLanguage = languageHint;
        const cut = sentenceCut(pending, false, !started);
        if (cut){
          const phrase = pending.slice(0, cut);
          enqueue(phrase, legacyLanguage(phrase, fallbackLanguage));
          pending = pending.slice(cut);
        }
      },
      finish(){
        if (pending) enqueue(pending, legacyLanguage(pending, fallbackLanguage));
        pending = ''; finished = true; pump();
      },
    };
  }
  return {words, isUserSpeech, configureVoice, confirmation, replyAudio, cancel:() => cancelDevice?.()};
})();
