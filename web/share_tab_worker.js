// Отправка кадров вкладки в Display Hub.
// Код работает в отдельном потоке: таймеры фоновой страницы Chrome замедляет, а здесь нет.
'use strict';

const PING_INTERVAL = 1000;
const MAX_UPLOADS = 3;
const canvas = new OffscreenCanvas(1, 1);
const context = canvas.getContext('2d', { alpha: false, willReadFrequently: true });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let session = '';
let running = true;
let latest = null;      // последний ещё не отправленный кадр
let pixels = null;      // последний отправленный, на случай перезапуска приложения
let state = { active: true, needFrame: true, width: 320, height: 240, interval: 50 };
let online = null;
let uploads = 0;        // кадры в пути
let sequence = 0;
let failed = false;

function report(type) {
  if (type !== online) {
    online = type;
    postMessage({ type });
  }
}

async function send(path, frame, number) {
  const headers = { 'X-Session': session, 'Content-Type': 'application/octet-stream' };
  if (frame) {
    headers['X-Width'] = frame.width;
    headers['X-Height'] = frame.height;
    headers['X-Sequence'] = number;
  }
  let response;
  try {
    response = await fetch(path, { method: 'POST', headers, body: frame ? frame.data : null });
  } catch {
    report('offline');
    return false;
  }
  if (response.status === 409) {
    running = false;
    postMessage({ type: 'replaced' });
    return false;
  }
  if (!response.ok) {
    report('offline');
    return false;
  }
  state = { ...state, ...await response.json() };
  report('online');
  return true;
}

// Уменьшает кадр так, чтобы он целиком закрывал дисплей; обрезку делает приложение
function shrink(frame) {
  const scale = Math.min(1, Math.max(state.width / frame.displayWidth, state.height / frame.displayHeight));
  const width = Math.max(1, Math.round(frame.displayWidth * scale));
  const height = Math.max(1, Math.round(frame.displayHeight * scale));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  context.imageSmoothingEnabled = true;
  context.imageSmoothingQuality = 'high';
  context.drawImage(frame, 0, 0, width, height);
  const image = context.getImageData(0, 0, width, height);
  return { width, height, data: image.data };
}

async function readFrames(readable) {
  const reader = readable.getReader();
  while (running) {
    const { done, value } = await reader.read();
    if (done) break;
    latest?.close();
    latest = value;
  }
  running = false;
}

// Кадр без сжатия Chrome передаёт дольше, чем длится его показ, поэтому следующий не ждёт ответа
function upload() {
  uploads += 1;
  send('/frame', pixels, sequence++)
    .then((ok) => { failed ||= !ok; })
    .finally(() => { uploads -= 1; });
}

async function sendFrames() {
  let lastContact = 0;
  let nextFrame = performance.now();
  await send('/start');
  while (running) {
    const now = performance.now();
    if (failed) {
      failed = false;
      await sleep(PING_INTERVAL);
      continue;
    }
    if (latest && uploads < MAX_UPLOADS && (state.active || state.needFrame)) {
      const frame = latest;
      latest = null;
      pixels = shrink(frame);
      frame.close();
      upload();
    } else if (pixels && state.needFrame && !uploads) {
      upload();
    } else {
      if (!uploads && now - lastContact >= PING_INTERVAL) {
        lastContact = now;
        failed = !await send('/ping');
      } else {
        await sleep(state.active ? 5 : 50);  // новый кадр берём сразу, как появится
      }
      continue;
    }
    lastContact = now;
    // Общая шкала времени: опоздания таймера не копятся и не снижают частоту
    nextFrame = Math.max(nextFrame + state.interval, now - state.interval);
    await sleep(Math.max(0, nextFrame - performance.now()));
  }
  latest?.close();
  latest = null;
}

async function stop() {
  running = false;
  while (uploads) await sleep(5);  // запоздавший кадр начал бы передачу заново
  await send('/stop');
  postMessage({ type: 'stopped' });
}

onmessage = ({ data }) => {
  if (data.type === 'start') {
    session = data.session;
    readFrames(data.readable).catch(() => { running = false; });
    sendFrames();
  } else if (data.type === 'stop') {
    stop();
  }
};
