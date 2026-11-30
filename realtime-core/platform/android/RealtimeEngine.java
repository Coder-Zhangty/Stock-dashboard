package com.trade_dashboard.realtime;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.DoubleBuffer;

/** Confined to one background thread; readers must use value() on that thread. */
public final class RealtimeEngine implements AutoCloseable {
    static { System.loadLibrary("realtime_jni"); }

    private final Thread owner = Thread.currentThread();
    private long handle;
    private int studies;
    private DoubleBuffer values;

    public RealtimeEngine(boolean intraday) { handle = create(intraday); }

    public int configure(int kind, int source, int a, int b, int c, double option) {
        check();
        if (values != null) throw new IllegalStateException("The first candle freezes the configuration");
        int slot = add(handle, kind, source, a, b, c, option);
        if (slot < 0) throw new IllegalArgumentException("Invalid operator configuration");
        studies++;
        return slot;
    }

    public void update(double millis, double open, double high, double low, double close, double volume, boolean finalBar) {
        check();
        if (apply(handle, millis, open, high, low, close, volume, finalBar) != 0) {
            throw new IllegalArgumentException("Invalid or stale candle");
        }
        bindReadout();
    }

    /** Applies only the next expected stream frame; -3 tells the caller to replay the gap first. */
    public int updateFrame(ByteBuffer packet, long symbol, int seconds, long nextSequence) {
        check();
        if (!packet.isDirect()) throw new IllegalArgumentException("Use a direct network frame buffer");
        int status = applyMarketFrame(handle, packet.slice(), packet.remaining(), symbol, seconds, nextSequence);
        if (status == 0) bindReadout();
        return status;
    }

    private void bindReadout() {
        if (values == null && studies > 0) values = readout(handle, studies).order(ByteOrder.nativeOrder()).asDoubleBuffer();
    }

    public double value(int study, int component) {
        check();
        if (values == null || study < 0 || study >= studies || component < 0 || component >= 3) {
            throw new IllegalArgumentException("Unknown live readout");
        }
        return values.get(3 * study + component);
    }

    private void check() {
        if (Thread.currentThread() != owner || handle == 0) throw new IllegalStateException("Closed or wrong engine thread");
    }

    @Override public void close() {
        if (handle == 0) return;
        check();
        destroy(handle);
        handle = 0;
        values = null;
    }

    private static native long create(boolean intraday);
    private static native void destroy(long handle);
    private static native int add(long handle, int kind, int source, int a, int b, int c, double option);
    private static native int apply(long handle, double millis, double open, double high, double low, double close,
                                    double volume, boolean finalBar);
    private static native int applyMarketFrame(long handle, ByteBuffer packet, int size, long symbol, int seconds, long nextSequence);
    private static native ByteBuffer readout(long handle, int studies);
}
