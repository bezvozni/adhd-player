// The claim "sound is called playing" reads the window's words for silence (#559): Russian since then, English for an
// older page swapped in place. If these words stop matching, a track heard under «Жду звук…» would pass unnoticed.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CLAIMS } from './truth.mjs';

const heard = (status, buffer = 'Сейчас играет') => CLAIMS['sound is called playing']({
  sound: { audible: true }, shows: { playing: 'true', start: { seen: 'no' }, status: { text: status }, buffer: { text: buffer } } });

test('a heard track under a status of silence fails, in either language', () => {
  for (const said of ['Жду звук…', 'Жду трек · 12 с', 'Скачиваю следующие треки…', 'Не удалось загрузить очередь · Пробую снова…',
    'Экстренная пауза · Можно продолжить', 'Браузеру нужно разрешение на звук', 'Играет в другом окне · Это окно на паузе',
    'Waiting for audio…', 'Playing in another window · This window is paused'])
    assert.match(heard(said) ?? '', /the status says/, said);
});

test('a heard track under a queue line of silence fails', () => {
  for (const line of ['Пауза', 'Не играет', 'Очередь пуста', 'Paused', 'Not playing'])
    assert.match(heard('', line) ?? '', /the queue line says/, line);
});

test('the words of a playing window pass', () => {
  for (const said of ['', 'Играет из твоей библиотеки · Новые треки скачиваются', 'Между треками', 'Следующий трек ещё не готов', 'Пропуск отменён'])
    assert.equal(heard(said), undefined, said);
  for (const line of ['Сейчас играет', 'Дальше', 'В очереди: 3']) assert.equal(heard('', line), undefined, line);
});
