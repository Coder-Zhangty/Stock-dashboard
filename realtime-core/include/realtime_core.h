#ifndef REALTIME_CORE_H
#define REALTIME_CORE_H
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct rt_engine rt_engine;
typedef struct {
    uint64_t symbol_id, timeframe_s, seq_id, bar_ts_ms;
    uint32_t closed;
    double ohlcv[5];
} rt_market_frame;

/* Decodes one V5 MessagePack quote without allocating; returns 0 or -1. */
int32_t rt_decode_market(const uint8_t *bytes, size_t length, rt_market_frame *out);

enum rt_study { RT_AVERAGE, RT_RSI, RT_CHANNEL, RT_MACD, RT_BOLL, RT_ATR, RT_STOCHASTIC, RT_VWAP, RT_VOLUME, RT_CROSSOVER };
enum rt_source { RT_CLOSE, RT_OPEN, RT_HIGH, RT_LOW, RT_HL2, RT_HLC3 };

/* All calls for a handle must be serialized on one background thread. */
rt_engine *rt_new(uint32_t intraday);
void rt_free(rt_engine *engine);
/* Configure before the first bar. Returns the output slot or -1.
 * a,b,c are periods (pass 1 for unused fields). AVERAGE option: 0 SMA, 1 EMA, 2 WMA.
 * RSI/MACD/ATR option 1 uses TA-Lib conventions; BOLL option is its deviation multiplier.
 */
int32_t rt_add(rt_engine *engine, uint32_t kind, uint32_t source, uint32_t a, uint32_t b, uint32_t c, double option);
/* Returns 0 after applying a bar, -1 for invalid input, -2 for a stale or settled timestamp. */
int32_t rt_apply(rt_engine *engine, double time_ms, double open, double high, double low, double close, double volume, uint32_t closed);
/* Three doubles per configured slot, valid until the next mutation/free. NaN means warm-up or missing.
 * CHANNEL: upper, lower. BOLL: upper, lower, basis. MACD: difference, signal, histogram.
 * STOCHASTIC: K, D, J. CROSSOVER: up, down (0/1), all others use the first component.
 */
const double *rt_values(const rt_engine *engine);

#ifdef __cplusplus
}
#endif
#endif
