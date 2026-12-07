type PitchedTrack = "melody" | "harmony" | "bass";
type Voice = PitchedTrack | "pluck" | "grit";
type DrumTrack = "kick" | "hat" | "rim" | "clap" | "snare" | "wood";

export interface PitchedNote {
  track: PitchedTrack;
  midi: number;
  start_s: number;
  end_s: number;
  velocity: number;
  voice?: Voice;
}

export interface DrumNote {
  track: DrumTrack;
  velocity: number;
  offset_beats?: number;
}

export interface Cue {
  kind: "pickup" | "ending";
  at_s: number;
  cancelled_s: number | null;
  cutoff_s?: number;
  drum?: DrumNote;
  note?: PitchedNote;
}

export interface Beat {
  span: number;
  bar: number;
  beat: number;
  target_s: number;
  cancelled_s: number | null;
  jump_spm?: number;
  step_spm?: number;
  drum_bpm: number;
  brightness: number;
  gyro_dps: number | null;
  number?: number;
  epoch?: number;
  cutoff_s?: number;
  notes: DrumNote[];
  section?: "intro" | "resume" | "theme";
  music?: {chord: string; phrase_bar?: number | null; cutoff_s?: number;
    release_s?: Partial<Record<PitchedTrack, number>>; notes: PitchedNote[]};
}

const SAMPLE_RATE = 44_100;
const KICK_LENGTH = 0.18;
const HAT_LENGTH = 0.095;
export const MIN_PITCH_DURATION = 0.012;

const drumLevels: Record<DrumTrack, number> = {
  kick: 0.75, hat: 0.50, rim: 0.48, clap: 0.47, snare: 0.53, wood: 0.48,
};

function percussion(context: BaseAudioContext, duration: number, shape: (time: number, noise: number) => number) {
  const buffer = context.createBuffer(1, Math.ceil(duration * SAMPLE_RATE), SAMPLE_RATE);
  const samples = buffer.getChannelData(0);
  let seed = 20261203;
  for (let i = 0; i < samples.length; i++) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    const time = i / SAMPLE_RATE;
    const envelope = Math.min(time / 0.0015, 1, (duration - time) / 0.012);
    samples[i] = envelope * shape(time, 2 * seed / 0x1_0000_0000 - 1);
  }
  return buffer;
}

function drumBuffers(context: BaseAudioContext) {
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
  const tone = (hz: number, time: number) => Math.sin(2 * Math.PI * hz * time);
  const wood = percussion(context, .075, (t, n) => (.6 * tone(790, t) + .2 * tone(1120, t) + .14 * n) * Math.exp(-74 * t));
  const rim = percussion(context, .085, (t, n) => (.56 * tone(490, t) + .24 * tone(1190, t) + .19 * n) * Math.exp(-71 * t));
  const clap = percussion(context, .125, (t, n) => n * (.34 * Math.exp(-34 * t)
    + .60 * Math.exp(-150 * (t % .011)) * Math.exp(-38 * t)));
  const snare = percussion(context, .16, (t, n) => .32 * tone(178, t) * Math.exp(-52 * t)
    + .67 * n * Math.exp(-25 * t));
  return {kick, hat, rim, clap, snare, wood};
}

const timbres: Record<Voice, {partials: number[]; level: number}> = {
  melody: {partials: [0, 1, 0.28, 0.13, 0.055], level: 0.18},
  harmony: {partials: [0, 1, 0.12, 0.09], level: 0.040},
  bass: {partials: [0, 1, 0.20], level: 0.14},
  pluck: {partials: [0, 1, 0.43, 0.22, 0.11], level: 0.14},
  grit: {partials: [0, 1, 0.58, 0.35, 0.22, 0.15, 0.09], level: 0.15},
};

function songVoices(context: BaseAudioContext) {
  return Object.fromEntries(Object.entries(timbres).map(([track, {partials, level}]) => [
    track, {
      wave: context.createPeriodicWave(new Float32Array(partials.length), Float32Array.from(partials)),
      level,
    },
  ])) as Record<Voice, {wave: PeriodicWave; level: number}>;
}

export function pitchTiming(note: PitchedNote, cutoff: number, duration: number, release = 0) {
  const interrupted = note.start_s < cutoff && cutoff < note.end_s && release > 0;
  return {
    end: Math.min(duration, interrupted ? cutoff + release : Math.min(note.end_s, cutoff)),
    interrupted,
  };
}

function playPitchedNote(
  context: BaseAudioContext,
  voice: {wave: PeriodicWave; level: number},
  note: PitchedNote,
  cutoff: number,
  duration: number,
  release = 0,
  destination: AudioNode = context.destination,
) {
  const start = note.start_s;
  const {end, interrupted} = pitchTiming(note, cutoff, duration, release);
  if (end - start < MIN_PITCH_DURATION) return;
  const envelope = context.createGain();
  const oscillator = context.createOscillator();
  const naturalEnd = interrupted ? note.end_s : end;
  const attack = Math.min(0.012, (naturalEnd - start) * 0.28);
  const fade = Math.min(0.07, (naturalEnd - start) * 0.38);
  const hold = interrupted ? cutoff : end;
  const decayStart = start + attack;
  const fadeStart = naturalEnd - fade;
  const peak = note.velocity * voice.level;
  oscillator.frequency.value = 440 * 2 ** ((note.midi - 69) / 12);
  oscillator.setPeriodicWave(voice.wave);
  envelope.gain.setValueAtTime(0, start);
  const attackEnd = Math.min(hold, decayStart);
  envelope.gain.linearRampToValueAtTime(peak * (attackEnd - start) / attack, attackEnd);
  if (hold > decayStart) {
    const decayEnd = Math.min(hold, fadeStart);
    const fraction = (decayEnd - decayStart) / (fadeStart - decayStart);
    envelope.gain.exponentialRampToValueAtTime(peak * 0.38 ** fraction, decayEnd);
  }
  if (hold > fadeStart) {
    envelope.gain.linearRampToValueAtTime(peak * 0.38 * (naturalEnd - hold) / fade, hold);
  }
  if (interrupted) envelope.gain.linearRampToValueAtTime(0, end);
  oscillator.connect(envelope).connect(destination);
  oscillator.start(start);
  oscillator.stop(end);
  return oscillator;
}

function playDrum(context: BaseAudioContext, drums: ReturnType<typeof drumBuffers>,
                  note: DrumNote, at: number, brightness: number, destination: AudioNode,
                  cutoff?: number) {
  // Align the onset to the export grid so fractional-frame interpolation
  // does not change the timbre of otherwise identical hits.
  const onset = Math.round(at * SAMPLE_RATE) / SAMPLE_RATE;
  const source = context.createBufferSource();
  source.buffer = drums[note.track];
  const gain = context.createGain();
  gain.gain.value = note.velocity * drumLevels[note.track];
  if (note.track === "hat") {
    const bright = context.createBiquadFilter();
    bright.type = "highshelf";
    bright.frequency.value = 3400;
    bright.gain.value = -24 + 24 * brightness;
    const low = context.createBiquadFilter();
    low.type = "highpass";
    low.frequency.value = 1500;
    source.connect(low).connect(bright).connect(gain);
  } else {
    source.connect(gain);
  }
  gain.connect(destination);
  source.start(onset);
  if (cutoff !== undefined && cutoff > onset && cutoff < onset + source.buffer.duration) {
    const end = Math.min(cutoff + .018, onset + source.buffer.duration);
    gain.gain.setValueAtTime(gain.gain.value, cutoff);
    gain.gain.linearRampToValueAtTime(0, end);
    source.stop(end);
  }
  return source;
}

export function drumOnset(beat: Beat, note: DrumNote) {
  return beat.target_s + (note.offset_beats ?? 0) * 60 / beat.drum_bpm;
}

export async function renderWav(beats: Beat[], duration: number, includeSong = true, cues: Cue[] = []): Promise<Blob> {
  const context = new OfflineAudioContext(1, Math.ceil(duration * SAMPLE_RATE), SAMPLE_RATE);
  const drums = drumBuffers(context);
  const voices = includeSong ? songVoices(context) : null;
  for (const beat of beats) {
    if (beat.cancelled_s !== null) continue;
    for (const note of beat.notes) {
      const at = drumOnset(beat, note);
      if (at < (beat.cutoff_s ?? duration)) {
        playDrum(context, drums, note, at, beat.brightness, context.destination, beat.cutoff_s);
      }
    }
    if (voices && beat.music) {
      for (const note of beat.music.notes) {
        playPitchedNote(context, voices[note.voice ?? note.track], note, beat.music.cutoff_s ?? duration,
                        duration, beat.music.release_s?.[note.track]);
      }
    }
  }
  for (const cue of cues) {
    if (cue.cancelled_s !== null) continue;
    if (cue.drum) playDrum(context, drums, cue.drum, cue.at_s, 0.5, context.destination);
    if (cue.note && voices) {
      playPitchedNote(context, voices[cue.note.voice ?? cue.note.track], cue.note, cue.cutoff_s ?? duration,
                      duration, cue.cutoff_s === undefined ? 0 : 0.10);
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

export class LiveAudio {
  readonly context = new AudioContext({latencyHint: "interactive"});
  private volume = .85;
  private drums = drumBuffers(this.context);
  private voices = songVoices(this.context);
  private bus = this.newBus();
  private scheduled = new Map<number, {at: number; end: number; nodes: AudioScheduledSourceNode[]}>();

  private newBus() {
    const bus = this.context.createGain();
    bus.gain.value = this.volume;
    bus.connect(this.context.destination);
    return bus;
  }

  setVolume(volume: number) {
    this.volume = Math.min(1, Math.max(0, volume));
    this.bus.gain.setTargetAtTime(this.volume, this.context.currentTime, .015);
  }

  timing(windowTime: number, compensationLimit: number) {
    const {performanceTime = 0, contextTime = 0} = this.context.getOutputTimestamp?.() ?? {};
    const timestamped = performanceTime > 0 && Number.isFinite(performanceTime) && Number.isFinite(contextTime);
    const now = performance.now() / 1000;
    const current = this.context.currentTime;
    const latency = timestamped ? Math.max(0, current - (contextTime + now - performanceTime / 1000))
      : (this.context.baseLatency ?? 0) + (this.context.outputLatency ?? 0);
    // A device buffer longer than the scheduling budget delays the whole audible grid.
    // Keep the excess in the receipt so those beats can still be distinguished in review.
    const compensation = Math.min(latency, compensationLimit);
    const outputDelay = latency - compensation;
    const clock = timestamped ? outputDelay > 0 ? "bounded-output-timestamp" : "output-timestamp" : "estimated";
    return {at: windowTime + current - now - compensation, clock, outputDelay};
  }

  play(seq: number, beat: Beat, at: number) {
    const now = this.context.currentTime;
    if (this.context.state !== "running" || at < now + 0.012 || at > now + 0.30) return false;
    const nodes: AudioScheduledSourceNode[] = beat.notes.map(note => playDrum(this.context, this.drums, note,
      at + drumOnset(beat, note) - beat.target_s, beat.brightness, this.bus));
    let end = Math.max(at, ...beat.notes.map(note => at + drumOnset(beat, note) - beat.target_s + .18));
    for (const note of beat.music?.notes ?? []) {
      const shift = at - beat.target_s;
      const shifted = {...note, start_s: note.start_s + shift, end_s: note.end_s + shift};
      const node = playPitchedNote(this.context, this.voices[note.voice ?? note.track], shifted,
        shifted.end_s, shifted.end_s, 0, this.bus);
      if (node) nodes.push(node);
      end = Math.max(end, shifted.end_s);
    }
    this.scheduled.set(seq, {at, end, nodes});
    for (const [key, group] of this.scheduled) if (group.end < now) this.scheduled.delete(key);
    return true;
  }

  stop() {
    const now = this.context.currentTime;
    const bus = this.bus;
    bus.gain.setValueAtTime(bus.gain.value, now);
    bus.gain.linearRampToValueAtTime(0, now + .018);
    const stopped = [...this.scheduled].flatMap(([seq, group]) => {
      if (group.end <= now) return [];
      group.nodes.forEach(node => node.stop(group.at >= now ? now : now + .018));
      return [{seq, cancelled: group.at >= now}];
    });
    this.scheduled.clear();
    this.bus = this.newBus();
    window.setTimeout(() => bus.disconnect(), 30);
    return stopped;
  }

  audition(brightness: number, notes: DrumNote[] = [
    {track: "kick", velocity: .72}, {track: "hat", velocity: .60},
  ]) {
    const at = this.context.currentTime + .03;
    this.play(-1, {span: 0, bar: 1, beat: 1, target_s: 0, cancelled_s: null, drum_bpm: 120,
      brightness, gyro_dps: null, notes}, at);
  }
}
