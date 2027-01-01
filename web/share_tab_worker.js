// Отправка кадров вкладки в Display Hub.
// Код работает в отдельном потоке: таймеры фоновой страницы Chrome замедляет, а здесь нет.
'use strict';

const PING_INTERVAL = 1000;
const VIDEO_PING_INTERVAL = 250;  // о новом телефоне узнаём из ответа, поэтому спрашиваем чаще
const MAX_UPLOADS = 3;
const canvas = new OffscreenCanvas(1, 1);
const context = canvas.getContext('2d', { alpha: false, willReadFrequently: true });
const videoSupported = 'VideoEncoder' in self;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let session = '';
let running = true;
let latest = null;      // последний кадр вкладки: новый Chrome присылает, только когда картинка меняется
let fresh = false;      // его ещё не отправляли без сжатия
const streams = new Map();  // номер -> VideoStream, по одному на телефон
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

async function send(path, frame, number, extra = {}) {
  const headers = {
    'X-Session': session, 'X-Video': videoSupported ? '1' : '0', 'Content-Type': 'application/octet-stream', ...extra,
  };
  if (frame?.width) {
    headers['X-Width'] = frame.width;
    headers['X-Height'] = frame.height;
  }
  if (number !== undefined) {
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
  try {
    state = { ...state, ...await response.json() };
  } catch {
    report('offline');  // приложение закрылось посреди ответа
    return false;
  }
  updateStreams(state.videos ?? []);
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

const VIDEO_CODECS = ['avc1.64', 'avc1.4d', 'avc1.42'];  // профили High, Main и Baseline
const VIDEO_LEVELS = [[3600, 108000, '001f'], [8192, 245760, '0028'], [8704, 522240, '002a'], [36864, 983040, '0033']];
const MAX_QUEUED = 2;        // столько сжатых кадров ждут отправки; остальные пропускаем, чтобы не росла задержка
const FLUSH_DELAY = 100;     // декодер телефона может держать последние кадры, пока не придут следующие:
const FLUSH_INTERVAL = 40;   // когда картинка замерла, проталкиваем их повторами
const MAX_REPEATS = 4;
const STILL_DELAY = 400;     // потом один раз шлём кадр без сжатия, приложение сделает из него чёткий JPEG

const MAX_COARSER = 14;      // настолько можно огрубить кадры, когда поток не укладывается в предел
const BURST = 0.25;          // на сколько секунд вперёд можно занять при резкой смене картинки

// Chrome переводит кадр в YUV по BT.709, а телефоны распаковывают по BT.601 и пометку в потоке не читают.
// Поэтому меняем цвета так, чтобы после обеих операций получились исходные.
const COLOR_SHADER = `#version 300 es
precision highp float;
uniform sampler2D image;
in vec2 point;
out vec4 color;
void main() {
  vec3 c = texture(image, point).rgb;
  float y = dot(c, vec3(0.299, 0.587, 0.114));
  float u = (c.b - y) / 1.772, v = (c.r - y) / 1.402;
  color = vec4(clamp(vec3(y + 1.5748 * v, y - 0.187324 * u - 0.468124 * v, y + 1.8556 * u), 0.0, 1.0), 1.0);
}`;
const POINT_SHADER = `#version 300 es
out vec2 point;
void main() {
  point = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0;
  gl_Position = vec4(point * 2.0 - 1.0, 0.0, 1.0);
}`;

class ColorFixer {
  constructor(width, height, onLost) {
    this.canvas = new OffscreenCanvas(width, height);
    this.canvas.addEventListener('webglcontextlost', onLost);
    const gl = this.gl = this.canvas.getContext('webgl2', { alpha: false, antialias: false, depth: false });
    if (!gl) throw new Error('нет WebGL');
    const program = gl.createProgram();
    for (const [type, source] of [[gl.VERTEX_SHADER, POINT_SHADER], [gl.FRAGMENT_SHADER, COLOR_SHADER]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error('не собрался шейдер');
    gl.useProgram(program);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  }

  draw(source) {
    const gl = this.gl;
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  close() {
    this.gl.getExtension('WEBGL_lose_context')?.loseContext();  // таких контекстов у страницы немного
  }
}

async function chooseConfig({ width, height, fps }) {
  const blocks = Math.ceil(width / 16) * Math.ceil(height / 16);
  const level = (VIDEO_LEVELS.find(([size, rate]) => blocks <= size && blocks * fps <= rate) ?? VIDEO_LEVELS.at(-1))[2];
  for (const hardwareAcceleration of ['prefer-hardware', 'no-preference']) {
    for (const codec of VIDEO_CODECS) {
      const config = {
        codec: codec + level, width, height, framerate: fps, hardwareAcceleration,
        bitrateMode: 'quantizer', latencyMode: 'realtime', avc: { format: 'annexb' },
      };
      try {
        if ((await VideoEncoder.isConfigSupported(config)).supported) return config;
      } catch {
        // Такого сочетания Chrome не знает
      }
    }
  }
  throw new Error('нет подходящего кодера H.264');
}

// Сжимает вкладку в H.264 для одного телефона. Приложение отвечает на кусок потока, только когда
// у телефона есть место для следующего, поэтому на слабой связи лишние кадры пропускаются до сжатия.
class VideoStream {
  constructor(spec) {
    this.spec = spec;
    this.canvas = new OffscreenCanvas(spec.width, spec.height);
    this.context = this.canvas.getContext('2d', { alpha: false });
    this.context.imageSmoothingQuality = 'high';
    this.closed = false;
    this.fixer = null;
    this.debt = 0;            // на сколько бит поток обогнал предел
    this.debtAt = 0;
    this.encoder = null;
    this.timer = 0;
    this.queue = [];
    this.kinds = new Map();   // время кадра -> новый он или повтор
    this.sending = false;
    this.changed = true;      // первый кадр нужен, даже если картинка не меняется
    this.needKey = true;
    this.repeats = 0;
    this.stillSent = false;
    this.changedAt = 0;
    this.nextFrame = 0;
    this.start().catch((error) => this.fail(error));
  }

  async start() {
    const config = await chooseConfig(this.spec);
    if (this.closed) return;
    this.hardware = config.hardwareAcceleration === 'prefer-hardware';
    this.fixer = new ColorFixer(this.spec.width, this.spec.height, () => this.fail(new Error('видеокарта перезапустилась')));
    this.encoder = new VideoEncoder({
      output: (chunk) => this.push(chunk),
      error: (error) => this.fail(error),
    });
    this.encoder.configure(config);
    this.schedule();
  }

  frameArrived() {
    this.changed = true;
    this.schedule();
  }

  // Один таймер на всё: следующий кадр, повтор или чёткий снимок
  schedule() {
    clearTimeout(this.timer);
    if (this.closed || !this.encoder || !latest) return;
    let time;
    if (this.changed) {
      if (this.queue.length + this.encoder.encodeQueueSize >= MAX_QUEUED) return;  // продолжим после отправки
      time = this.nextFrame;
    } else if (this.repeats < MAX_REPEATS) {
      time = this.changedAt + FLUSH_DELAY + this.repeats * FLUSH_INTERVAL;
    } else if (!this.stillSent) {
      time = this.changedAt + STILL_DELAY;
    } else {
      return;
    }
    this.timer = setTimeout(() => {
      try {
        this.step();
      } catch (error) {
        this.fail(error);
      }
    }, Math.max(0, time - performance.now()));
  }

  step() {
    if (this.closed || !latest) return;
    const now = performance.now();
    if (this.changed) {
      const interval = 1000 / this.spec.fps;
      // Общая шкала времени: опоздания таймера не копятся и не снижают частоту
      this.nextFrame = Math.max(this.nextFrame, now - interval) + interval;
      this.changed = false;
      this.repeats = 0;
      this.stillSent = false;
      this.changedAt = now;
      this.draw();
      this.encode('frame', now);
    } else if (this.repeats < MAX_REPEATS) {
      this.repeats += 1;
      this.encode('repeat', now);
    } else {
      this.stillSent = true;
      this.queue.push({ kind: 'still', body: shrink(latest) });
      this.drain();
    }
    this.schedule();
  }

  draw() {
    const { width, height, alignment } = this.spec;
    const { displayWidth, displayHeight } = latest;
    const pick = alignment === 'fit' ? Math.min : Math.max;
    const scale = pick(width / displayWidth, height / displayHeight);
    const shownWidth = displayWidth * scale;
    const shownHeight = displayHeight * scale;
    const spare = width - shownWidth;
    const left = alignment === 'left' ? 0 : alignment === 'right' ? spare : spare / 2;
    if (alignment === 'fit') {
      this.context.fillStyle = '#000';
      this.context.fillRect(0, 0, width, height);
    }
    this.context.drawImage(latest, left, (height - shownHeight) / 2, shownWidth, shownHeight);
  }

  encode(kind, now) {
    const timestamp = Math.round(now * 1000);
    this.fixer.draw(this.canvas);
    const frame = new VideoFrame(this.fixer.canvas, { timestamp });
    this.kinds.set(timestamp, kind);
    if (this.kinds.size > 100) this.kinds.delete(this.kinds.keys().next().value);  // кодер пропустил кадр
    this.encoder.encode(frame, { keyFrame: this.needKey, avc: { quantizer: this.quantizer(now) } });
    this.needKey = false;
    frame.close();
  }

  // Качество постоянное, пока поток укладывается в предел; при перерасходе кадры временно грубее
  quantizer(now) {
    const { maxBitrate, quantizer } = this.spec;
    this.debt = Math.max(0, this.debt - maxBitrate * (now - this.debtAt) / 1000);
    this.debtAt = now;
    return Math.min(51, quantizer + Math.min(MAX_COARSER, Math.round(MAX_COARSER * this.debt / (maxBitrate * BURST))));
  }

  push(chunk) {
    if (this.closed) return;
    this.debt += chunk.byteLength * 8;
    const data = new Uint8Array(chunk.byteLength);
    chunk.copyTo(data);
    const kind = this.kinds.get(chunk.timestamp) ?? 'frame';
    this.kinds.delete(chunk.timestamp);
    this.queue.push({ kind, body: { data } });
    this.drain();
  }

  // Порядок кусков важен, поэтому следующий уходит после ответа на предыдущий
  async drain() {
    if (this.sending) return;
    this.sending = true;
    while (this.queue.length && !this.closed) {
      const { kind, body } = this.queue[0];
      const ok = await send('/video', body, undefined, {
        'X-Stream': this.spec.id, 'X-Kind': kind, 'X-Hardware': this.hardware ? '1' : '0',
      });
      this.queue.shift();
      if (!ok && !this.closed) {
        // Без потерянного куска следующие не распаковать: начинаем заново с опорного кадра
        await sleep(PING_INTERVAL);
        this.queue.length = 0;
        this.needKey = true;
        this.changed = true;
      }
      this.schedule();
    }
    this.sending = false;
  }

  fail(error) {
    if (this.closed) return;
    this.close();
    const reason = encodeURIComponent(String(error?.message ?? error).slice(0, 200));
    send('/video', null, undefined, { 'X-Stream': this.spec.id, 'X-Kind': 'error', 'X-Reason': reason });
  }

  close() {
    this.closed = true;
    clearTimeout(this.timer);
    this.queue.length = 0;
    if (this.encoder && this.encoder.state !== 'closed') this.encoder.close();
    this.fixer?.close();
  }
}

function updateStreams(specs) {
  const wanted = new Set(running ? specs.map((spec) => spec.id) : []);
  for (const [id, stream] of streams) {
    if (!wanted.has(id)) {
      stream.close();
      streams.delete(id);
    }
  }
  for (const spec of specs) {
    // Неудавшийся поток остаётся в списке, чтобы не запускать его снова
    if (wanted.has(spec.id) && !streams.has(spec.id)) streams.set(spec.id, new VideoStream(spec));
  }
}

async function readFrames(readable) {
  const reader = readable.getReader();
  while (running) {
    const { done, value } = await reader.read();
    if (done) break;
    latest?.close();
    latest = value;
    fresh = true;
    for (const stream of streams.values()) stream.frameArrived();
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
    if (fresh && now >= nextFrame && uploads < MAX_UPLOADS && (state.active || state.needFrame)) {
      fresh = false;
      pixels = shrink(latest);
      upload();
    } else if (pixels && state.needFrame && !uploads) {
      upload();
    } else {
      if (!uploads && now - lastContact >= (videoSupported ? VIDEO_PING_INTERVAL : PING_INTERVAL)) {
        lastContact = now;
        failed = !await send('/ping');
      } else {
        // Новый кадр берём сразу, как появится
        await sleep(state.active ? Math.min(50, Math.max(5, nextFrame - performance.now())) : 50);
      }
      continue;
    }
    lastContact = now;
    // Общая шкала времени: опоздания таймера не копятся и не снижают частоту
    nextFrame = Math.max(nextFrame + state.interval, now - state.interval);
  }
  updateStreams([]);
  latest?.close();
  latest = null;
}

async function stop() {
  running = false;
  updateStreams([]);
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
