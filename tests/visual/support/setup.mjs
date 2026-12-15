// Runs once before the tests: the pictures' own fonts (fonts.mjs). Only Linux compares pictures.
import { prepareFonts } from './fonts.mjs';

export default function setup() {
  if (process.platform === 'linux') prepareFonts();
}
