package io.github.vpuhoff.displayhub;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.view.View;

import java.util.ArrayDeque;

/**
 * Показывает кадры JPEG. Распаковка идёт в вызывающем потоке, масштабирует картинку видеоускоритель.
 * Память под кадры используется повторно, иначе сборка мусора давала бы рывки на старых телефонах.
 */
final class FrameView extends View {
    interface SizeListener {
        void onSize(int width, int height);
    }

    private final Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG);
    private final RectF target = new RectF();
    private final ArrayDeque<Bitmap> free = new ArrayDeque<>();
    private final SizeListener sizeListener;
    private Bitmap pending;
    private Runnable pendingShown;
    private Bitmap shown;
    private Bitmap previous;  // мог ещё не дойти до экрана, освобождаем на кадр позже

    FrameView(Context context, SizeListener sizeListener) {
        super(context);
        this.sizeListener = sizeListener;
    }

    /** onShown вызывается ровно один раз, даже если кадр не удалось распаковать или его сменил следующий. */
    void show(byte[] jpeg, int length, Runnable onShown) {
        Bitmap bitmap = decode(jpeg, length);
        if (bitmap == null) {
            onShown.run();
            return;
        }
        Runnable skipped;
        synchronized (this) {
            skipped = pendingShown;
            if (pending != null) {
                free.add(pending);
            }
            pending = bitmap;
            pendingShown = onShown;
        }
        if (skipped != null) {
            skipped.run();
        }
        postInvalidateOnAnimation();
    }

    void clear() {
        Runnable skipped;
        synchronized (this) {
            if (pending == null && shown == null) {
                return;
            }
            skipped = pendingShown;
            free.clear();
            pending = null;
            pendingShown = null;
            shown = null;
            previous = null;
        }
        if (skipped != null) {
            skipped.run();
        }
        postInvalidate();
    }

    private Bitmap decode(byte[] jpeg, int length) {
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inJustDecodeBounds = true;
        BitmapFactory.decodeByteArray(jpeg, 0, length, options);
        options.inJustDecodeBounds = false;
        options.inMutable = true;
        options.inBitmap = takeFree(options.outWidth, options.outHeight);
        try {
            return BitmapFactory.decodeByteArray(jpeg, 0, length, options);
        } catch (IllegalArgumentException e) {  // эту память использовать повторно нельзя
            options.inBitmap = null;
            return BitmapFactory.decodeByteArray(jpeg, 0, length, options);
        }
    }

    private synchronized Bitmap takeFree(int width, int height) {
        Bitmap bitmap;
        while ((bitmap = free.poll()) != null) {
            if (bitmap.getWidth() == width && bitmap.getHeight() == height) {
                return bitmap;
            }
        }
        return null;
    }

    @Override
    protected void onDraw(Canvas canvas) {
        Bitmap bitmap;
        Runnable onShown;
        synchronized (this) {
            if (pending != null) {
                if (previous != null) {
                    free.add(previous);
                }
                previous = shown;
                shown = pending;
                pending = null;
            }
            onShown = pendingShown;
            pendingShown = null;
            bitmap = shown;
        }
        if (bitmap != null) {
            canvas.drawColor(Color.BLACK);  // под нами может быть видео
            float scale = Math.min((float) getWidth() / bitmap.getWidth(), (float) getHeight() / bitmap.getHeight());
            float left = (getWidth() - bitmap.getWidth() * scale) / 2;
            float top = (getHeight() - bitmap.getHeight() * scale) / 2;
            target.set(left, top, getWidth() - left, getHeight() - top);
            canvas.drawBitmap(bitmap, null, target, paint);
        }
        if (onShown != null) {
            onShown.run();
        }
    }

    @Override
    protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
        if (width > 0 && height > 0) {
            sizeListener.onSize(width, height);
        }
    }
}
