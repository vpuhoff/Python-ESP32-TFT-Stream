# video_encoder.py
"""Сжатие кадров в H.264 для телефонов. Без библиотеки PyAV телефоны получают JPEG."""
import fractions

try:
    import av
except ImportError:
    av = None

MAX_RATE = 12_000_000    # бит/с: столько держит и слабый Wi-Fi
MAX_BURST = 0.25         # на сколько секунд вперёд можно занять при резкой смене картинки


def is_available():
    return av is not None


class H264Encoder:
    """Каждому кадру сразу соответствует готовый кусок потока: ни B-кадров, ни задержки внутри кодера."""

    def __init__(self, size, quality, fps):
        self._context = context = av.CodecContext.create('libx264', 'w')
        context.width, context.height = size
        context.pix_fmt = 'yuv420p'
        context.framerate = fractions.Fraction(fps).limit_denominator(1000)
        context.time_base = 1 / context.framerate
        context.max_b_frames = 0
        context.thread_count = 4
        context.options = {
            'preset': 'veryfast', 'tune': 'zerolatency', 'profile': 'high', 'refs': '1',
            'crf': str(round(38 - quality / 5)),   # 85% - это 21, глазу почти не отличить от оригинала
            'maxrate': str(MAX_RATE), 'bufsize': str(int(MAX_RATE * MAX_BURST)),
            'g': '100000',   # связь без потерь, поэтому опорный кадр нужен только первый
            # Эти цвета телефоны предполагают и тогда, когда пометку в потоке не читают
            'colorspace': 'smpte170m', 'color_primaries': 'smpte170m', 'color_trc': 'smpte170m', 'color_range': 'tv',
        }
        self._index = 0

    def encode(self, image):
        frame = av.VideoFrame.from_image(image).reformat(
            format='yuv420p', dst_colorspace='ITU601', dst_color_range='MPEG')
        frame.pts = self._index
        frame.time_base = self._context.time_base
        self._index += 1
        return b''.join(bytes(packet) for packet in self._context.encode(frame))
