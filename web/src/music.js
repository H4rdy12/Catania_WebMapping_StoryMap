// Region- and zoom-aware background music with crossfades.
//
// How a track is chosen (see pickTrack):
//   1. Zoomed out below `zoom.overview_below`  -> "overview"
//   2. Any feature under the screen centre with a `music` property wins
//      (lets towns, dungeons or special regions set their own theme from the data)
//   3. Otherwise the region under the centre (its terrain: forest, desert...), or out
//      at sea the hex board's zone (sea, deep_sea, world_edge)
//
// Audio runs through the Web Audio API (GainNode per track) so fades also work on
// iOS, where <audio>.volume is ignored. Browsers only allow sound after a click,
// so playback starts from the music button.

export function pickTrack(map, cfg) {
  if (map.getZoom() < cfg.zoom.overview_below) return 'overview';

  const centre = map.project(map.getCenter());
  const features = map.queryRenderedFeatures(centre);

  const override = features.find((f) => f.properties.music && cfg.tracks[f.properties.music]);
  if (override) return override.properties.music;

  // Land: the region's terrain. Sea / edge of the world: the hex board's zone.
  const region = features.find((f) => f.layer.id === 'regions-fill');
  const hex = features.find((f) => f.layer.id === 'hex-fill');
  const key = region ? region.properties.terrain : hex?.properties.zone === 'land' ? 'sea' : hex?.properties.zone;
  return cfg.tracks[key] ? key : 'overview';
}

export class MusicPlayer {
  constructor(cfg, resolveUrl, onChange = () => {}) {
    this.cfg = cfg;
    this.resolveUrl = resolveUrl;
    this.onChange = onChange;
    this.ctx = null;
    this.master = null;
    this.channels = new Map(); // file url -> { el, gain }
    this.currentKey = null;
    this.wantedKey = null;
    this.enabled = false;
  }

  get title() {
    return this.cfg.tracks[this.currentKey]?.title ?? '';
  }

  async enable() {
    if (!this.ctx) {
      this.ctx = new AudioContext();
      this.master = this.ctx.createGain();
      this.master.gain.value = this.cfg.volume;
      this.master.connect(this.ctx.destination);
    }
    await this.ctx.resume();
    this.enabled = true;
    const key = this.wantedKey;
    this.currentKey = null;
    if (key) this.play(key);
  }

  disable() {
    this.enabled = false;
    if (this.currentKey) this._fadeOut(this._channelFor(this.currentKey));
    this.currentKey = null;
    this.onChange(this);
  }

  // Call whenever the view settles; does nothing if the track hasn't changed.
  play(key) {
    this.wantedKey = key;
    if (!this.enabled || key === this.currentKey) return;

    const next = this._channelFor(key);
    const prev = this.currentKey ? this._channelFor(this.currentKey) : null;
    this.currentKey = key;
    this.onChange(this);

    // Two keys can share one file (sea / deep_sea): just keep it playing.
    if (prev === next) return;
    if (prev) this._fadeOut(prev);
    if (next) this._fadeIn(next);
  }

  _channelFor(key) {
    const track = this.cfg.tracks[key];
    if (!track) return null;
    const url = this.resolveUrl(track.file);
    if (!this.channels.has(url)) {
      const el = new Audio(url);
      el.loop = true;
      el.preload = 'auto';
      el.addEventListener('error', () => console.warn(`[music] could not load ${url}`), { once: true });
      const gain = this.ctx.createGain();
      gain.gain.value = 0;
      this.ctx.createMediaElementSource(el).connect(gain).connect(this.master);
      this.channels.set(url, { el, gain, stopTimer: null });
    }
    return this.channels.get(url);
  }

  _fadeIn(ch) {
    clearTimeout(ch.stopTimer);
    const now = this.ctx.currentTime;
    ch.gain.gain.cancelScheduledValues(now);
    ch.gain.gain.setValueAtTime(ch.gain.gain.value, now);
    ch.gain.gain.linearRampToValueAtTime(1, now + this.cfg.crossfade_seconds);
    ch.el.play().catch((err) => console.warn('[music] play blocked:', err.message));
  }

  _fadeOut(ch) {
    if (!ch) return;
    const now = this.ctx.currentTime;
    ch.gain.gain.cancelScheduledValues(now);
    ch.gain.gain.setValueAtTime(ch.gain.gain.value, now);
    ch.gain.gain.linearRampToValueAtTime(0, now + this.cfg.crossfade_seconds);
    // Pause once silent (saves battery); the track resumes where it left off next time.
    ch.stopTimer = setTimeout(() => ch.el.pause(), this.cfg.crossfade_seconds * 1000 + 100);
  }
}

// A MapLibre control: one button that toggles music and shows what's playing.
export class MusicControl {
  constructor(player) {
    this.player = player;
  }

  onAdd() {
    this.container = document.createElement('div');
    this.container.className = 'maplibregl-ctrl music-ctrl';
    this.button = document.createElement('button');
    this.button.type = 'button';
    this.button.addEventListener('click', async () => {
      if (this.player.enabled) this.player.disable();
      else await this.player.enable();
      this.render();
    });
    this.container.appendChild(this.button);
    this.render();
    return this.container;
  }

  render() {
    const on = this.player.enabled;
    this.button.textContent = on ? `♪ ${this.player.title || '…'}` : '♪ Play music';
    this.button.title = on ? 'Turn music off' : 'Turn music on';
    this.button.classList.toggle('is-on', on);
  }

  onRemove() {
    this.container.remove();
  }
}
