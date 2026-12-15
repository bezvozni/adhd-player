// The fonts of the pictures. A picture must not depend on what the machine has installed, so on Linux the
// browser is started with its own font configuration: only the fonts of this folder's packages, with every
// family the page can ask for mapped onto them. Selawik is the open font with the metrics of Segoe UI, which the
// page asks for; DejaVu Sans stands behind it for the signs Selawik lacks. The page itself is served unchanged.
// The packages carry the fonts as WOFF, which the browser's system font loader does not read, so they are
// unpacked to plain TrueType files first.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { inflateSync } from 'node:zlib';

const HERE = fileURLToPath(new URL('..', import.meta.url));
export const FONT_DIR = HERE + '.fonts/';
export const FONT_CONFIG = FONT_DIR + 'fonts.conf';
const FACES = [['selawik', 300], ['selawik', 400], ['selawik', 600], ['selawik', 700], ['dejavu-sans', 400], ['dejavu-sans', 700]];
const EMOJI = '/usr/share/fonts/truetype/noto';   // Noto Color Emoji, which Playwright's own dependencies install
const ASKED = ['Segoe UI', 'Consolas', 'sans-serif', 'serif', 'monospace', 'system-ui', 'ui-sans-serif'];

// WOFF 1.0 is the same tables as TrueType, each one deflated: https://www.w3.org/TR/WOFF/
function woffToTrueType(woff) {
  const count = woff.readUInt16BE(12), tables = [];
  for (let i = 0; i < count; i++) {
    const at = 44 + i * 20, offset = woff.readUInt32BE(at + 4), packed = woff.readUInt32BE(at + 8), length = woff.readUInt32BE(at + 12);
    const data = woff.subarray(offset, offset + packed);
    tables.push({ tag: woff.subarray(at, at + 4), checksum: woff.readUInt32BE(at + 16), data: packed < length ? inflateSync(data) : data });
  }
  const power = 2 ** Math.floor(Math.log2(count)), head = Buffer.alloc(12 + count * 16);
  woff.copy(head, 0, 4, 8);
  head.writeUInt16BE(count, 4); head.writeUInt16BE(power * 16, 6); head.writeUInt16BE(Math.log2(power), 8); head.writeUInt16BE(count * 16 - power * 16, 10);
  const parts = [head];
  let offset = head.length;
  tables.forEach((table, i) => {
    const at = 12 + i * 16, padded = Buffer.alloc(Math.ceil(table.data.length / 4) * 4);
    table.data.copy(padded); table.tag.copy(head, at);
    head.writeUInt32BE(table.checksum, at + 4); head.writeUInt32BE(offset, at + 8); head.writeUInt32BE(table.data.length, at + 12);
    parts.push(padded); offset += padded.length;
  });
  return Buffer.concat(parts);
}

export function prepareFonts() {
  mkdirSync(FONT_DIR + 'cache', { recursive: true });
  for (const [family, weight] of FACES) {
    const woff = readFileSync(`${HERE}node_modules/@fontsource/${family}/files/${family}-latin-${weight}-normal.woff`);
    writeFileSync(`${FONT_DIR}${family}-${weight}.ttf`, woffToTrueType(woff));
  }
  const order = '<family>Selawik</family><family>DejaVu Sans</family><family>Noto Color Emoji</family>';
  writeFileSync(FONT_CONFIG, `<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
<dir>${FONT_DIR}</dir>
${existsSync(EMOJI) ? `<dir>${EMOJI}</dir>` : ''}
<cachedir>${FONT_DIR}cache</cachedir>
${ASKED.map((family) => `<alias binding="same"><family>${family}</family><prefer>${order}</prefer></alias>`).join('\n')}
<match target="pattern"><edit name="family" mode="append_last"><string>Selawik</string><string>DejaVu Sans</string></edit></match>
</fontconfig>
`);
  return FONT_CONFIG;
}
