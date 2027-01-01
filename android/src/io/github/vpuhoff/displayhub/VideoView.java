package io.github.vpuhoff.displayhub;

import android.content.Context;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaCodecList;
import android.media.MediaFormat;
import android.os.Build;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicInteger;

/** Показывает поток H.264: распаковывает его видеодекодер телефона и сам выводит на экран. */
final class VideoView extends SurfaceView implements SurfaceHolder.Callback {
    interface Listener {
        /** Декодер запустился; description - его имя и тип для журнала. */
        void onDecoder(String description);

        /** Кадр показан или пропущен; вызывается ровно один раз на каждый кадр. */
        void onShown();

        /** Кадр вышел на экран. */
        void onPicture();

        /** Декодер не работает, нужен другой формат. */
        void onFailed(String reason);
    }

    private static final String MIME = MediaFormat.MIMETYPE_VIDEO_AVC;
    private static final int MAX_INPUT = 2 * 1024 * 1024;
    private static final int WAIT_US = 50_000;
    private static final long SURFACE_TIMEOUT = 2000;
    private static final long INPUT_TIMEOUT_NS = 2_000_000_000L;

    private Surface surface;
    private Decoder decoder;

    VideoView(Context context) {
        super(context);
        getHolder().addCallback(this);
    }

    /** Начинает новый поток, прежний заканчивается. */
    void start(int width, int height, Listener listener) {
        stop();
        try {
            synchronized (this) {
                long deadline = System.currentTimeMillis() + SURFACE_TIMEOUT;
                while (surface == null) {
                    long left = deadline - System.currentTimeMillis();
                    if (left <= 0) {
                        throw new IOException("Экран не готов");
                    }
                    wait(left);
                }
                decoder = new Decoder(surface, width, height, listener);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } catch (IOException | RuntimeException e) {
            listener.onFailed(describe(e));
        }
    }

    private static String describe(Exception error) {
        return error instanceof MediaCodec.CodecException
                ? error + " " + ((MediaCodec.CodecException) error).getDiagnosticInfo() : error.toString();
    }

    void show(byte[] data, int length, Listener listener) {
        Decoder current;
        synchronized (this) {
            current = decoder;
        }
        if (current == null) {
            listener.onShown();
        } else {
            current.submit(data, length);
        }
    }

    void stop() {
        Decoder current;
        synchronized (this) {
            current = decoder;
            decoder = null;
        }
        if (current != null) {
            current.release();
        }
    }

    @Override
    public synchronized void surfaceCreated(SurfaceHolder holder) {
        surface = holder.getSurface();
        notifyAll();
    }

    @Override
    public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
    }

    @Override
    public void surfaceDestroyed(SurfaceHolder holder) {
        synchronized (this) {
            surface = null;
        }
        stop();
    }

    private static final class Decoder {
        private final MediaCodec codec;
        private final Listener listener;
        private final Thread output = new Thread(this::drain, "VideoOutput");
        private final AtomicInteger waiting = new AtomicInteger();
        private volatile boolean stopped;
        private boolean failed;
        private long frame;

        Decoder(Surface surface, int width, int height, Listener listener) throws IOException {
            this.listener = listener;
            codec = open(surface, width, height);
            output.start();
            listener.onDecoder(codec.getName() + ", " + kind(codec.getCodecInfo()));
        }

        private static String kind(MediaCodecInfo info) {
            if (Build.VERSION.SDK_INT >= 29) {
                try {
                    // Метод появился в Android 10, а код собирается с библиотекой Android 7
                    Object hardware = MediaCodecInfo.class.getMethod("isHardwareAccelerated").invoke(info);
                    return Boolean.TRUE.equals(hardware) ? "аппаратный" : "программный";
                } catch (ReflectiveOperationException e) {
                    // Остаётся судить по имени
                }
            }
            String name = info.getName().toLowerCase(Locale.ROOT);
            return name.startsWith("omx.google.") || name.startsWith("c2.android.")
                    ? "программный" : "вероятно, аппаратный";
        }

        /** Берёт первый декодер, который запустится: некоторые телефоны не принимают ускоряющие параметры. */
        private static MediaCodec open(Surface surface, int width, int height) throws IOException {
            StringBuilder errors = new StringBuilder();
            for (MediaCodecInfo info : new MediaCodecList(MediaCodecList.REGULAR_CODECS).getCodecInfos()) {
                if (info.isEncoder() || !Arrays.asList(info.getSupportedTypes()).contains(MIME)) {
                    continue;
                }
                for (boolean fast : new boolean[]{true, false}) {
                    MediaCodec codec = null;
                    try {
                        codec = MediaCodec.createByCodecName(info.getName());
                        MediaFormat format = MediaFormat.createVideoFormat(MIME, width, height);
                        format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, MAX_INPUT);
                        if (fast) {
                            format.setInteger(MediaFormat.KEY_PRIORITY, 0);  // показ в реальном времени
                            format.setInteger("low-latency", 1);  // KEY_LOW_LATENCY появился в Android 11
                        }
                        codec.configure(format, surface, null, 0);
                        codec.start();
                        return codec;
                    } catch (IOException | RuntimeException e) {
                        errors.append(info.getName()).append(fast ? " (fast): " : ": ").append(describe(e)).append("; ");
                        if (codec != null) {
                            codec.release();
                        }
                    }
                }
            }
            throw new IOException(errors.toString());
        }

        void submit(byte[] data, int length) {
            String reason = "декодер не принимает кадры";
            waiting.incrementAndGet();
            try {
                long deadline = System.nanoTime() + INPUT_TIMEOUT_NS;
                while (!stopped) {
                    int index = codec.dequeueInputBuffer(WAIT_US);
                    if (index >= 0) {
                        ByteBuffer input = codec.getInputBuffer(index);
                        input.clear();
                        input.put(data, 0, length);
                        codec.queueInputBuffer(index, 0, length, frame++ * 16_667, 0);
                        return;
                    }
                    if (System.nanoTime() > deadline) {
                        break;
                    }
                }
            } catch (RuntimeException e) {
                reason = describe(e);  // декодер сломался или его уже остановили
            }
            acknowledge();
            fail(reason);
        }

        private void drain() {
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            try {
                while (!stopped) {
                    int index = codec.dequeueOutputBuffer(info, WAIT_US);
                    if (index >= 0) {
                        codec.releaseOutputBuffer(index, true);
                        listener.onPicture();
                        acknowledge();
                    }
                }
            } catch (RuntimeException e) {
                fail(describe(e));
            }
        }

        private void acknowledge() {
            if (waiting.getAndUpdate(count -> Math.max(0, count - 1)) > 0) {
                listener.onShown();
            }
        }

        private void fail(String reason) {
            synchronized (this) {
                if (stopped || failed) {
                    return;
                }
                failed = true;
            }
            listener.onFailed(reason);
        }

        void release() {
            stopped = true;
            try {
                output.join();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            codec.release();
            while (waiting.get() > 0) {
                acknowledge();
            }
        }
    }
}
