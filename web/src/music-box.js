// The music button as a Catan-style wooden music box (a hex game piece with
// ink notes on its lid). While music plays, ink notes rise out of the top.
// It's a drop-in replacement for MusicControl in music.js: same player API.
import './music-box.css';

const NOTE_STEMS = '<path d="M20.2 13 V5.5"/><path d="M33.2 9 V1.8 Q36.4 3.4 36 7"/><path d="M45.2 14 V6.5 Q48.4 8.1 48 11.7"/>';
const NOTE_HEADS = (rx, ry) => [[18, 13.6], [31, 9.6], [43, 14.6]]
  .map(([x, y]) => `<ellipse cx="${x}" cy="${y}" rx="${rx}" ry="${ry}" transform="rotate(-20 ${x} ${y})"/>`);

// each rising note: a parchment halo under ink, so it reads over the dark sea
const NOTES = [0, 1, 2].map((i) => `<g class="music-box-note n${i + 1}">
  <g stroke="#ecdcb6" stroke-width="2.6" stroke-linecap="round" fill="none">${NOTE_STEMS.split('/>')[i]}/></g>
  <g fill="#ecdcb6">${NOTE_HEADS(3.1, 2.5)[i]}</g>
  <g stroke="#3b2a1a" stroke-width="1.1" stroke-linecap="round" fill="none">${NOTE_STEMS.split('/>')[i]}/></g>
  <g fill="#3b2a1a">${NOTE_HEADS(2.3, 1.7)[i]}</g>
</g>`).join('');

const BOX_SVG = `<svg width="56" height="60" viewBox="0 0 64 68" aria-hidden="true">
  <g class="music-box-notes">${NOTES}</g>
  <polygon points="30,17 51,29 51,53 30,65 9,53 9,29" fill="#6b4423" stroke="#3b2414" stroke-width="2.2"/>
  <polygon points="30,20.5 48,31 48,51 30,61.5 12,51 12,31" fill="#a8723f" stroke="#5a3a1c" stroke-width="1"/>
  <g stroke="#8e5d31" stroke-width="0.7" fill="none"><path d="M14 36 Q30 33 46 37"/><path d="M13 43 Q30 40 47 44"/><path d="M14 50 Q30 47 46 51"/></g>
  <g fill="#3b2a1a"><circle cx="25" cy="47" r="3.2"/><circle cx="35" cy="45" r="3.2"/></g>
  <path d="M28 47 V35 L38 33 V45" fill="none" stroke="#3b2a1a" stroke-width="1.6" stroke-linejoin="round"/>
  <path d="M28 37.5 L38 35.5" stroke="#3b2a1a" stroke-width="2.6"/>
</svg>`;

export class MusicBoxControl {
  constructor(player) {
    this.player = player;
  }

  onAdd() {
    this.container = document.createElement('div');
    this.container.className = 'maplibregl-ctrl music-box-ctrl';
    this.button = document.createElement('button');
    this.button.type = 'button';
    this.button.className = 'music-box';
    this.button.innerHTML = BOX_SVG;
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
    const label = on ? `Pause music${this.player.title ? `: ${this.player.title}` : ''}` : 'Play music';
    this.button.title = label;
    this.button.setAttribute('aria-label', label);
    this.button.setAttribute('aria-pressed', String(on));
    this.button.classList.toggle('is-on', on);
  }

  onRemove() {
    this.container.remove();
  }
}
