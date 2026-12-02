import * as opentype from 'opentype.js';
import fs from 'fs';
const fonts = {
  title: { file: './fonts/cinzel-decorative-latin-900-normal.woff', chars: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 .,'\u2019-&:" },
  body: { file: './fonts/im-fell-english-latin-400-italic.woff',
          chars: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 .,'\u2019-&:/" },
};
const out = {};
for (const [name, f] of Object.entries(fonts)) {
  const buf = fs.readFileSync(f.file);
  const font = opentype.parse(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));
  const g = {};
  for (const ch of new Set(f.chars)) {
    const glyph = font.charToGlyph(ch);
    const contours = []; let cur = null, px = 0, py = 0;
    const N = 4;
    for (const c of glyph.path.commands) {
      if (c.type === 'M') { cur = [[c.x, c.y]]; contours.push(cur); px = c.x; py = c.y; }
      else if (c.type === 'L') { cur.push([c.x, c.y]); px = c.x; py = c.y; }
      else if (c.type === 'Q') { for (let i = 1; i <= N; i++) { const t = i / N, u = 1 - t; cur.push([u*u*px + 2*u*t*c.x1 + t*t*c.x, u*u*py + 2*u*t*c.y1 + t*t*c.y]); } px = c.x; py = c.y; }
      else if (c.type === 'C') { for (let i = 1; i <= N; i++) { const t = i / N, u = 1 - t; cur.push([u*u*u*px + 3*u*u*t*c.x1 + 3*u*t*t*c.x2 + t*t*t*c.x, u*u*u*py + 3*u*u*t*c.y1 + 3*u*t*t*c.y2 + t*t*t*c.y]); } px = c.x; py = c.y; }
    }
    // glyph.path is already in font units, y up
    const rdp=(pts,tol)=>{if(pts.length<3)return pts;const [ax,ay]=pts[0],[bx,by]=pts[pts.length-1];let md=-1,mi=0;const L=Math.hypot(bx-ax,by-ay)||1;for(let i=1;i<pts.length-1;i++){const d=Math.abs((bx-ax)*(ay-pts[i][1])-(ax-pts[i][0])*(by-ay))/L;if(d>md){md=d;mi=i;}}if(md>tol){const l=rdp(pts.slice(0,mi+1),tol),r=rdp(pts.slice(mi),tol);return l.slice(0,-1).concat(r);}return [pts[0],pts[pts.length-1]];};
    const simp=(r)=>{const h=Math.floor(r.length/2);return rdp(r.slice(0,h+1),TOL).slice(0,-1).concat(rdp(r.slice(h),TOL));};
    const TOL=font.unitsPerEm/400;
    const rings = contours.map(simp).filter((r) => r.length > 2).map((r) => r.map(([x, y]) => [Math.round(x), Math.round(y)]));
    g[ch] = { a: glyph.advanceWidth, r: rings };
  }
  out[name] = { em: font.unitsPerEm, g };
}
fs.writeFileSync('./catan-glyphs.js',
  '// Glyph outlines (font units, y up) for the printed lettering.\n' +
  '// Cinzel Decorative Black and IM Fell English Italic, both SIL Open Font License.\n' +
  'export const GLYPHS = ' + JSON.stringify(out) + ';\n');
console.log(fs.statSync('./catan-glyphs.js').size);
