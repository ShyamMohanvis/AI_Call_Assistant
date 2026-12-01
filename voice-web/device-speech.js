// Device playback is for browser announcements and inbox briefs only (female English voices only).
const FEMALE_NAME_RE = /\b(zira|aria|jenny|michelle|sonia|libby|samantha|victoria|karen|moira|tessa|serena|fiona|kate|natasha|neerja|heera|hazel|susan|catherine|clara|emma|amy|joanna|salli|kimberly|kendra|ivy|female|woman)\b/i;
const MALE_NAME_RE = /\b(david|mark|george|daniel|ravi|alex|fred|arthur|james|thomas|oliver|paul|ryan|guy|andrew|brian|christopher|eric|steffan|troy|austin|richard|sean|male|man)\b/i;

let liveCallAudioActive = false;

export function setLiveCallAudioActive(active) {
  liveCallAudioActive = Boolean(active);
  if (liveCallAudioActive && 'speechSynthesis' in window) {
    window.speechSynthesis.cancel();
  }
}

export function isLiveCallAudioActive() {
  return liveCallAudioActive;
}

export function selectFemaleEnglishVoice(voices) {
  const english = (voices || []).filter((voice) => (voice.lang || '').toLowerCase().startsWith('en'));
  const explicit = english.find((voice) => FEMALE_NAME_RE.test(voice.name || '') && !MALE_NAME_RE.test(voice.name || ''));
  return explicit || null;
}

export function speakOnDevice(text, onStatus) {
  if (liveCallAudioActive) {
    if ('speechSynthesis' in window) window.speechSynthesis.cancel();
    onStatus('Device voice paused during live call.');
    return;
  }
  if (!('speechSynthesis' in window) || !('SpeechSynthesisUtterance' in window)) {
    onStatus('Device voice is unavailable.');
    return;
  }
  const engine = window.speechSynthesis;
  engine.cancel();
  const female = selectFemaleEnglishVoice(engine.getVoices());
  if (!female) {
    onStatus('Verified English female device voice unavailable.');
    return;
  }
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.voice = female;
  utterance.lang = female.lang || 'en-US';
  utterance.onstart = () => onStatus('Playing device voice');
  utterance.onend = () => onStatus('Device voice playback complete');
  utterance.onerror = (event) => {
    if (!['canceled', 'interrupted'].includes(event.error)) onStatus('Device voice could not play. Read the text on screen.');
  };
  onStatus('Starting device voice…');
  engine.speak(utterance);
}
