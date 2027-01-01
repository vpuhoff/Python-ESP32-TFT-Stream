# phone_server.py
"""
Связь с телефонами на Android, которые работают как дисплеи.

Поиск: телефон рассылает по сети UDP-запрос DISCOVERY_REQUEST на порт 8886,
компьютер отвечает JSON {"app": "displayhub", "name": имя ПК, "port": порт TCP}.

Дальше связь по TCP. Каждое сообщение: тип (1 байт), длина (u32, big-endian), данные.
  телефон -> ПК:  H  JSON {"version", "key", "name", "width", "height", "codecs"}, первое сообщение;
                     codecs: ["h264"], если телефон умеет показывать видео
                  R  JSON {"width", "height"}, экран повернули
                  A  кадр показан (F или V)
                  I  декодер видео запустился; в данных его имя и тип, строка для журнала
                  E  видео показать не удалось, нужен JPEG; в данных причина
                  P  раз в секунду, ПК отвечает таким же
  ПК -> телефон:  S  JSON {"status": ...}, одно из состояний STATUS_*
                  F  кадр JPEG
                  C  JSON {"width", "height"}, начинается новый поток H.264
                  V  кадр H.264 (Annex B), первый в потоке опорный

key телефон придумывает при первом запуске, это его пропуск. В config.yaml хранится только
хеш (phone_id). Незнакомый телефон ничего не видит, пока его не разрешат на ПК.
"""
import hashlib
import json
import socket
import struct
import threading
import time

from event_log import EVENT_LOG

DEFAULT_PORT = 8887
DISCOVERY_PORT = 8886
DISCOVERY_REQUEST = b'DISPLAYHUB?'
PROTOCOL_VERSION = 1

STATUS_PENDING = 'pending'      # ждём разрешения на ПК
STATUS_WAITING = 'waiting'      # телефон разрешён, картинки пока нет
STATUS_STREAMING = 'streaming'
STATUS_STOPPED = 'stopped'      # дисплей остановлен на ПК
STATUS_REJECTED = 'rejected'
STATUS_OUTDATED = 'outdated'    # версии телефона и ПК не подходят друг другу

SOURCE_NAME = 'Телефоны'
HEADER = struct.Struct('!cI')
MAX_MESSAGE = 4096       # от телефона приходят только короткие сообщения
SILENCE_TIMEOUT = 6.0
MAX_PENDING = 5
MAX_CONNECTIONS = 20


def phone_id(key):
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def pairing_code(key):
    """Четыре цифры, которые видны и на телефоне, и на ПК: по ним видно, что это тот самый телефон."""
    return f"{int(hashlib.sha256(f'code:{key}'.encode()).hexdigest()[:8], 16) % 10000:04d}"


def _read_size(message):
    width, height = int(message['width']), int(message['height'])
    if not (100 <= width <= 10000 and 100 <= height <= 10000):
        raise ValueError('недопустимый размер экрана')
    return width, height


def _read_text(body):
    return ''.join(c for c in body.decode('utf-8', 'replace') if c.isprintable())


class PhoneConnection:
    """Одно подключение телефона. Читает сообщения поток сервера, кадры шлёт поток дисплея."""

    def __init__(self, sock, address):
        self._socket = sock
        self.address = address
        self.id = self.name = self.code = None
        self.screen_size = None
        self.closed = False
        self.refused = False
        self._send_lock = threading.Lock()
        self._shown = threading.Condition()
        self._in_flight = 0
        self._last_shown = 0.0
        self.video = False       # телефон умеет показывать H.264
        self._decoder_expected = False  # начали видео и ждём, что телефон назовёт декодер

    def handshake(self):
        kind, body = self._receive()
        if kind != b'H':
            raise ValueError('нет приветствия')
        hello = json.loads(body)
        key = hello['key']
        if not isinstance(key, str) or not 32 <= len(key) <= 128:
            raise ValueError('некорректный ключ')
        self.id, self.code = phone_id(key), pairing_code(key)
        self.name = ''.join(c for c in str(hello.get('name', '')) if c.isprintable()).strip()[:40] or 'Телефон'
        self.screen_size = _read_size(hello)
        codecs = hello.get('codecs')
        self.video = isinstance(codecs, list) and 'h264' in codecs
        return hello.get('version') == PROTOCOL_VERSION

    def _receive_exactly(self, size):
        data = b''
        while len(data) < size:
            part = self._socket.recv(size - len(data))
            if not part:
                raise ConnectionError('телефон отключился')
            data += part
        return data

    def _receive(self):
        kind, length = HEADER.unpack(self._receive_exactly(HEADER.size))
        if length > MAX_MESSAGE:
            raise ValueError('слишком длинное сообщение')
        return kind, self._receive_exactly(length)

    def read_loop(self):
        """Работает, пока телефон на связи."""
        while not self.closed:
            kind, body = self._receive()
            if kind == b'P':
                self._send(b'P')
            elif kind == b'A':
                with self._shown:
                    self._in_flight = max(0, self._in_flight - 1)
                    self._last_shown = time.monotonic()
                    self._shown.notify_all()
            elif kind == b'I':
                if self._decoder_expected:
                    self._decoder_expected = False
                    EVENT_LOG.add('INFO', SOURCE_NAME, f'{self.name}: декодер H.264 {_read_text(body)}')
            elif kind == b'E':
                reason = _read_text(body)
                self.drop_video(f'телефон не смог показать видео ({reason})')
            elif kind == b'R':
                self.screen_size = _read_size(json.loads(body))

    def _send(self, kind, body=b''):
        with self._send_lock:
            self._socket.sendall(HEADER.pack(kind, len(body)) + body)

    def send_status(self, status):
        try:
            self._send(b'S', json.dumps({'status': status}).encode())
        except OSError:
            self.close()

    def refuse(self, status):
        """Сообщает причину отказа. Закрывает связь телефон: закрой её мы сразу, сообщение могло бы не дойти."""
        self.refused = True
        self.send_status(status)
        try:
            self._socket.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        timer = threading.Timer(2.0, self.close)
        timer.daemon = True
        timer.start()

    def wait_until_shown(self, limit, timeout):
        """Ждёт, пока у телефона останется меньше limit непоказанных кадров."""
        with self._shown:
            return self._shown.wait_for(lambda: self._in_flight < limit or self.closed, timeout)

    def settled(self, allowed, quiet):
        """Непоказанных кадров не больше allowed, и новых ответов нет уже quiet секунд."""
        with self._shown:
            return self._in_flight <= allowed and time.monotonic() - self._last_shown >= quiet

    def drop_video(self, reason):
        """До переподключения телефон получает только JPEG."""
        if self.video:
            self.video = False
            EVENT_LOG.add('WARN', SOURCE_NAME, f'{self.name}: {reason}, передаём JPEG')
        with self._shown:
            self._in_flight = 0
            self._shown.notify_all()

    def start_video(self, size):
        self._decoder_expected = True
        self._send(b'C', json.dumps({'width': size[0], 'height': size[1]}).encode())

    def send_frame(self, data, video=False):
        with self._shown:
            self._in_flight += 1
        try:
            self._send(b'V' if video else b'F', data)
        except OSError:
            self.close()
            raise

    def close(self):
        self.closed = True
        with self._shown:
            self._shown.notify_all()
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()


class PhoneServer:
    """Принимает телефоны. is_known(phone_id) говорит, разрешён ли телефон."""

    def __init__(self, port, is_known):
        self.port = port
        self._is_known = is_known
        self._lock = threading.Lock()
        self._connections = {}   # phone_id -> PhoneConnection, по одному на телефон
        self._active = 0
        self._stopping = False
        self._listener = socket.create_server(('', port), reuse_port=False)
        self._discovery = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._discovery.bind(('', DISCOVERY_PORT))
        except OSError as error:
            # Без поиска телефон подключится по адресу, введённому вручную
            self._discovery.close()
            self._discovery = None
            EVENT_LOG.add('WARN', SOURCE_NAME, f'Автоматический поиск не работает, порт {DISCOVERY_PORT} занят: {error}')
        threading.Thread(target=self._accept_loop, daemon=True, name='PhoneServer').start()
        if self._discovery:
            threading.Thread(target=self._discovery_loop, daemon=True, name='PhoneDiscovery').start()
        EVENT_LOG.add('INFO', SOURCE_NAME, f'Ждём телефоны на порту {port}')

    def close(self):
        self._stopping = True
        self._listener.close()
        if self._discovery:
            self._discovery.close()
        with self._lock:
            connections = list(self._connections.values())
        for connection in connections:
            connection.close()

    # --- Для дисплеев и приложения ---

    def connection(self, identifier):
        """Связь с разрешённым телефоном или None."""
        connection = self._connections.get(identifier)
        return connection if connection and not connection.closed and not connection.refused else None

    def pending(self):
        """Телефоны, которые ждут разрешения."""
        with self._lock:
            return [c for c in self._connections.values() if not c.closed and not c.refused and not self._is_known(c.id)]

    def reject(self, identifier):
        connection = self.connection(identifier)
        if connection:
            connection.refuse(STATUS_REJECTED)

    # --- Сеть ---

    def _discovery_loop(self):
        reply = json.dumps({'app': 'displayhub', 'name': socket.gethostname(), 'port': self.port}).encode()
        while not self._stopping:
            try:
                data, address = self._discovery.recvfrom(64)
                if data == DISCOVERY_REQUEST:
                    self._discovery.sendto(reply, address)
            except OSError:
                # В Windows сюда попадает и ответ «порт закрыт» на нашу прошлую отправку
                if not self._stopping:
                    time.sleep(0.05)

    def _accept_loop(self):
        while not self._stopping:
            try:
                sock, address = self._listener.accept()
            except OSError:
                if not self._stopping:
                    time.sleep(0.2)
                continue
            with self._lock:
                accepted = self._active < MAX_CONNECTIONS
                self._active += accepted
            if accepted:
                threading.Thread(target=self._serve, args=(sock, address[0]), daemon=True, name='Phone').start()
            else:
                sock.close()

    def _serve(self, sock, address):
        sock.settimeout(SILENCE_TIMEOUT)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        connection = PhoneConnection(sock, address)
        try:
            if not connection.handshake():
                EVENT_LOG.add('WARN', SOURCE_NAME, f'{connection.name}: обновите приложение на телефоне или на ПК')
                connection.refuse(STATUS_OUTDATED)
                connection.read_loop()
                return
            known = self._is_known(connection.id)
            if not known and len(self.pending()) >= MAX_PENDING:
                return
            with self._lock:
                previous = self._connections.get(connection.id)
                self._connections[connection.id] = connection
            if previous:
                previous.close()
            connection.send_status(STATUS_WAITING if known else STATUS_PENDING)
            if not known:
                EVENT_LOG.add('INFO', SOURCE_NAME, f'{connection.name} ({address}) просит разрешения, код {connection.code}')
            connection.read_loop()
        except (OSError, ValueError, KeyError, TypeError):
            pass  # отключился или прислал непонятное
        finally:
            connection.close()
            with self._lock:
                self._active -= 1
                if self._connections.get(connection.id) is connection:
                    del self._connections[connection.id]
