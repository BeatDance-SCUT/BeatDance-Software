type PitchedTrack = "melody" | "harmony" | "bass";

interface PitchedNote {
  track: PitchedTrack;
  midi: number;
  start_s: number;
  end_s: number;
  velocity: number;
}

export interface Beat {
  span: number;
  bar: number;
  beat: number;
  target_s: number;
  cancelled_s: number | null;
  jump_spm: number;
  drum_bpm: number;
  brightness: number;
  gyro_dps: number | null;
  notes: Array<{track: "kick" | "hat"; velocity: number}>;
  music?: {chord: string; cutoff_s?: number; notes: PitchedNote[]};
}

const SAMPLE_RATE = 44_100;
const KICK_LENGTH = 0.18;
const HAT_LENGTH = 0.095;

function drumBuffers(context: OfflineAudioContext) {
  const kick = context.createBuffer(1, Math.ceil(KICK_LENGTH * SAMPLE_RATE), SAMPLE_RATE);
  const kickSamples = kick.getChannelData(0);
  for (let index = 0; index < kickSamples.length; index++) {
    const time = index / SAMPLE_RATE;
    const phase = 2 * Math.PI * (51 * time + 99 * (1 - Math.exp(-time * 43)) / 43);
    const attack = Math.min(time / 0.001, 1);
    const release = Math.min((KICK_LENGTH - time) / 0.02, 1);
    kickSamples[index] = Math.sin(phase) * attack * Math.exp(-time * 23) * release;
  }
  const hat = context.createBuffer(1, Math.ceil(HAT_LENGTH * SAMPLE_RATE), SAMPLE_RATE);
  const hatSamples = hat.getChannelData(0);
  let seed = 20261130;
  for (let index = 0; index < hatSamples.length; index++) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    const time = index / SAMPLE_RATE;
    const attack = Math.min(time / 0.002, 1);
    const release = Math.min((HAT_LENGTH - time) / 0.02, 1);
    hatSamples[index] = (2 * seed / 0x1_0000_0000 - 1) * attack * Math.exp(-time * 38) * release;
  }
  return {kick, hat};
}

const timbres: Record<PitchedTrack, {partials: number[]; level: number}> = {
  melody: {partials: [0, 1, 0.28, 0.13, 0.055], level: 0.18},
  harmony: {partials: [0, 1, 0.12, 0.09], level: 0.040},
  bass: {partials: [0, 1, 0.20], level: 0.14},
};

function songVoices(context: OfflineAudioContext) {
  return Object.fromEntries(Object.entries(timbres).map(([track, {partials, level}]) => [
    track, {
      wave: context.createPeriodicWave(new Float32Array(partials.length), Float32Array.from(partials)),
      level,
    },
  ])) as Record<PitchedTrack, {wave: PeriodicWave; level: number}>;
}

function playPitchedNote(
  context: OfflineAudioContext,
  voice: {wave: PeriodicWave; level: number},
  note: PitchedNote,
  cutoff: number,
) {
  const start = note.start_s;
  const end = Math.min(note.end_s, cutoff);
  if (end - start < 0.012) return;
  const envelope = context.createGain();
  const oscillator = context.createOscillator();
  const attack = Math.min(0.012, (end - start) * 0.28);
  const release = Math.min(0.07, (end - start) * 0.38);
  const peak = note.velocity * voice.level;
  oscillator.frequency.value = 440 * 2 ** ((note.midi - 69) / 12);
  oscillator.setPeriodicWave(voice.wave);
  envelope.gain.setValueAtTime(0, start);
  envelope.gain.linearRampToValueAtTime(peak, start + attack);
  envelope.gain.exponentialRampToValueAtTime(peak * 0.38, end - release);
  envelope.gain.linearRampToValueAtTime(0, end);
  oscillator.connect(envelope).connect(context.destination);
  oscillator.start(start);
  oscillator.stop(end);
}

export async function renderWav(beats: Beat[], duration: number, includeSong = true): Promise<Blob> {
  const context = new OfflineAudioContext(1, Math.ceil(duration * SAMPLE_RATE), SAMPLE_RATE);
  const drums = drumBuffers(context);
  const voices = includeSong ? songVoices(context) : null;
  for (const beat of beats) {
    if (beat.cancelled_s !== null) continue;
    // Align the onset to the export grid so fractional-frame interpolation
    // does not change the timbre of otherwise identical hits.
    const onset = Math.round(beat.target_s * SAMPLE_RATE) / SAMPLE_RATE;
    for (const note of beat.notes) {
      const source = context.createBufferSource();
      source.buffer = drums[note.track];
      const gain = context.createGain();
      gain.gain.value = note.velocity * (note.track === "kick" ? 0.75 : 0.50);
      if (note.track === "hat") {
        const bright = context.createBiquadFilter();
        bright.type = "highshelf";
        bright.frequency.value = 3400;
        bright.gain.value = -24 + 24 * beat.brightness;
        const low = context.createBiquadFilter();
        low.type = "highpass";
        low.frequency.value = 1500;
        source.connect(low).connect(bright).connect(gain);
      } else {
        source.connect(gain);
      }
      gain.connect(context.destination);
      source.start(onset);
    }
    if (voices && beat.music) {
      for (const note of beat.music.notes) {
        playPitchedNote(context, voices[note.track], note, beat.music.cutoff_s ?? duration);
      }
    }
  }

  const track = (await context.startRendering()).getChannelData(0);
  // Leave headroom when several pitched voices land on an accented drum hit.
  let peak = 0;
  if (voices) {
    for (const sample of track) peak = Math.max(peak, Math.abs(sample));
  }
  const scale = peak > 0.92 ? 0.92 / peak : 1;
  const frameSize = 2;
  const bytes = new ArrayBuffer(44 + track.length * frameSize);
  const view = new DataView(bytes);
  view.setUint32(0, 0x52494646); // RIFF
  view.setUint32(4, bytes.byteLength - 8, true);
  view.setUint32(8, 0x57415645); // WAVE
  view.setUint32(12, 0x666d7420); // fmt
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, SAMPLE_RATE, true);
  view.setUint32(28, SAMPLE_RATE * frameSize, true);
  view.setUint16(32, frameSize, true);
  view.setUint16(34, 16, true);
  view.setUint32(36, 0x64617461); // data
  view.setUint32(40, track.length * frameSize, true);
  for (let index = 0; index < track.length; index++) {
    const clamped = Math.min(1, Math.max(-1, track[index] * scale));
    view.setInt16(44 + index * frameSize, Math.round(clamped * (clamped < 0 ? 32768 : 32767)), true);
  }
  return new Blob([bytes], {type: "audio/wav"});
}
