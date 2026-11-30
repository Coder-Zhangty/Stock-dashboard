#include <jni.h>
#include <stdint.h>
#include "realtime_core.h"

static rt_engine *engine(jlong handle) {
    return (rt_engine *)(intptr_t)handle;
}

JNIEXPORT jlong JNICALL Java_com_trade_1dashboard_realtime_RealtimeEngine_create(
    JNIEnv *env, jclass cls, jboolean intraday) {
    (void)env;
    (void)cls;
    return (jlong)(intptr_t)rt_new(intraday);
}

JNIEXPORT void JNICALL Java_com_trade_1dashboard_realtime_RealtimeEngine_destroy(
    JNIEnv *env, jclass cls, jlong handle) {
    (void)env;
    (void)cls;
    rt_free(engine(handle));
}

JNIEXPORT jint JNICALL Java_com_trade_1dashboard_realtime_RealtimeEngine_add(
    JNIEnv *env, jclass cls, jlong handle, jint kind, jint source, jint a, jint b, jint c, jdouble option) {
    (void)env;
    (void)cls;
    return rt_add(engine(handle), kind, source, a, b, c, option);
}

JNIEXPORT jint JNICALL Java_com_trade_1dashboard_realtime_RealtimeEngine_apply(
    JNIEnv *env, jclass cls, jlong handle, jdouble time, jdouble open, jdouble high, jdouble low,
    jdouble close, jdouble volume, jboolean closed) {
    (void)env;
    (void)cls;
    return rt_apply(engine(handle), time, open, high, low, close, volume, closed);
}

JNIEXPORT jint JNICALL Java_com_trade_1dashboard_realtime_RealtimeEngine_applyMarketFrame(
    JNIEnv *env, jclass cls, jlong handle, jobject packet, jint size, jlong symbol, jint seconds, jlong sequence) {
    (void)cls;
    uint8_t *address = (*env)->GetDirectBufferAddress(env, packet);
    if (!address || size < 0 || (*env)->GetDirectBufferCapacity(env, packet) < size) return -1;
    rt_market_frame frame;
    if (rt_decode_market(address, (size_t)size, &frame)) return -1;
    if (frame.symbol_id != (uint64_t)symbol || frame.timeframe_s != (uint64_t)seconds || frame.seq_id != (uint64_t)sequence) return -3;
    const double *bar = frame.ohlcv;
    return rt_apply(engine(handle), (double)frame.bar_ts_ms, bar[0], bar[1], bar[2], bar[3], bar[4], frame.closed);
}

JNIEXPORT jobject JNICALL Java_com_trade_1dashboard_realtime_RealtimeEngine_readout(
    JNIEnv *env, jclass cls, jlong handle, jint studies) {
    (void)cls;
    return (*env)->NewDirectByteBuffer(env, (void *)rt_values(engine(handle)), (jlong)studies * 3 * sizeof(double));
}
