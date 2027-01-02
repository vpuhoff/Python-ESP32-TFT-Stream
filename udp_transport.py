# udp_transport.py
"""
Отправка кадров на ESP32 по UDP с досылкой потерянных пакетов.

Окно приёма TCP у ESP32 всего 5760 байт, поэтому TCP упирается в задержку Wi-Fi (~500 КБ/с).
По UDP та же плата принимает ~2 МБ/с. TCP-соединение остаётся для управления:
  плата -> ПК, сразу после подключения: b'UDP1' + порт UDP (u16) + метка сессии (u16)
  плата -> ПК, ответ на конец кадра:    b'A' + номер кадра (u16) + N (u16) + N номеров недостающих пакетов (u16)
Пакет UDP: метка, кадр, номер, всего, x, y, w, h (по u16) + пиксели RGB565.
Номер END_OF_FRAME обозначает конец кадра, на него плата отвечает. Все числа big-endian.

Следующий кадр уходит, не дожидаясь ответа на предыдущий. Потерянные области отдаёт
take_lost_rects(), их надо отправить заново вместе со следующим кадром.
"""
import socket
import struct
import time
from collections import deque

HELLO_MAGIC = b'UDP1'
HEADER = struct.Struct('!8H')
END_OF_FRAME = 0xFFFF
MAX_PIXELS_PER_PACKET = 700  # 16 + 1400 байт: помещается в один пакет Wi-Fi без фрагментации


class UdpFrameSender:
    MAX_UNCONFIRMED = 2   # сколько кадров может ждать ответа одновременно
    ACK_TIMEOUT = 0.06    # через сколько повторять запрос ответа, сек
    FRAME_TIMEOUT = 2.0   # сколько всего ждать ответа, пока не признаем обрыв, сек
    MAX_BURST_TIME = 0.004  # сек
    MIN_RATE = 600_000    # байт/с; ниже не опускаемся: случайные потери дешевле дослать

    def __init__(self, connection, address, token, max_rate):
        self._connection = connection
        self._address = address
        self._token = token
        self._max_rate = max_rate
        self._min_rate = min(self.MIN_RATE, max_rate)
        self._rate = min(1_500_000, max_rate)
        self._frame_id = 0
        self._ack_buffer = b''
        self._unconfirmed = deque()  # (номер кадра, области), от старых к новым
        self._lost = []
        self._last_ack_time = 0.0    # последний ответ платы или отправка после простоя
        self._last_poll_time = 0.0
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Если у ПК несколько адаптеров в одной сети, кадры должны идти через тот же, что и TCP
        self._socket.bind((connection.getsockname()[0], 0))

    @classmethod
    def handshake(cls, connection, max_rate, timeout=0.5):
        """Ждёт приветствие платы. Возвращает None, если плата умеет только TCP."""
        old_timeout = connection.gettimeout()
        hello = b''
        deadline = time.perf_counter() + timeout
        try:
            while len(hello) < 8:
                connection.settimeout(max(0.001, deadline - time.perf_counter()))
                data = connection.recv(8 - len(hello))
                if not data:
                    return None
                hello += data
        except socket.timeout:
            return None
        finally:
            connection.settimeout(old_timeout)
        if not hello.startswith(HELLO_MAGIC):
            return None
        port, token = struct.unpack('!HH', hello[4:])
        return cls(connection, (connection.getpeername()[0], port), token, max_rate)

    def close(self):
        self._socket.close()

    def take_lost_rects(self, planned_rects):
        """
        Области, которые не дошли до платы и не перекрыты planned_rects.
        При обрыве связи бросает socket.error.
        """
        self._read_acks(0)
        while self._unconfirmed:
            now = time.perf_counter()
            if now - self._last_ack_time > self.FRAME_TIMEOUT:
                raise socket.error("Плата не отвечает по UDP")
            if now - self._last_poll_time > self.ACK_TIMEOUT:
                self._send_end_of_frame()
            if len(self._unconfirmed) < self.MAX_UNCONFIRMED:
                break
            self._read_acks(self.ACK_TIMEOUT)
        lost, self._lost = self._lost, []
        return [(x, y, w, h) for x, y, w, h in dict.fromkeys(lost)
                if not any(px <= x and py <= y and x + w <= px + pw and y + h <= py + ph
                           for px, py, pw, ph in planned_rects)]

    def send_frame(self, frame_rgb565, rects):
        """Отправляет области кадра. Возвращает размеры пакетов."""
        self._frame_id = (self._frame_id + 1) & 0xFFFF
        regions = []
        for x, y, w, h in rects:
            rows = max(1, MAX_PIXELS_PER_PACKET // w)
            for top in range(y, y + h, rows):
                regions.append((x, top, w, min(rows, y + h - top)))
        total = len(regions)
        packets = [HEADER.pack(self._token, self._frame_id, seq, total, x, y, w, h)
                   + frame_rgb565[y:y + h, x:x + w].tobytes()
                   for seq, (x, y, w, h) in enumerate(regions)]
        self._send_paced(packets)
        if not self._unconfirmed:
            self._last_ack_time = time.perf_counter()
        self._unconfirmed.append((self._frame_id, regions))
        self._send_end_of_frame()
        return [len(packet) for packet in packets]

    def _send_end_of_frame(self):
        frame_id, regions = self._unconfirmed[-1]
        self._send(HEADER.pack(self._token, frame_id, END_OF_FRAME, len(regions), 0, 0, 0, 0))
        self._last_poll_time = time.perf_counter()

    def _send(self, packet):
        self._socket.sendto(packet, self._address)

    def _send_paced(self, packets):
        # Отправляем равномерно: всплеск переполняет буферы платы
        next_time = time.perf_counter()
        for packet in packets:
            while time.perf_counter() < next_time:
                time.sleep(0.0005)
            self._send(packet)
            # После задержки планировщика догоняем не больше чем на MAX_BURST_TIME
            next_time = max(next_time, time.perf_counter() - self.MAX_BURST_TIME) + len(packet) / self._rate

    def _adapt_rate(self, loss):
        if loss > 0.05:
            self._rate = max(self._min_rate, self._rate * 0.9)
        elif loss < 0.01:
            self._rate = min(self._max_rate, self._rate * 1.02)

    def _read_acks(self, timeout):
        """Разбирает пришедшие ответы; если их нет, ждёт не дольше timeout."""
        old_timeout = self._connection.gettimeout()
        try:
            self._connection.settimeout(timeout)
            data = self._connection.recv(4096)
            if not data:
                raise socket.error("Клиент закрыл соединение")
            self._ack_buffer += data
        except (BlockingIOError, socket.timeout):
            return
        finally:
            self._connection.settimeout(old_timeout)

        while len(self._ack_buffer) >= 5:
            kind, frame_id, count = struct.unpack_from('!cHH', self._ack_buffer)
            if kind != b'A':
                raise socket.error("Неверный ответ платы")
            size = 5 + 2 * count
            if len(self._ack_buffer) < size:
                break
            missing = struct.unpack_from(f'!{count}H', self._ack_buffer, 5)
            self._ack_buffer = self._ack_buffer[size:]
            self._confirm(frame_id, missing)

    def _confirm(self, frame_id, missing):
        if all(frame_id != pending_id for pending_id, _ in self._unconfirmed):
            return  # повторный ответ на уже подтверждённый кадр
        self._last_ack_time = time.perf_counter()
        while True:
            pending_id, regions = self._unconfirmed.popleft()
            if pending_id == frame_id:
                break
            self._lost.extend(regions)  # ответа на этот кадр уже не будет
        self._lost.extend(regions[seq] for seq in missing if seq < len(regions))
        self._adapt_rate(len(missing) / len(regions))
