//! C ABI shared by native hosts and the browser's WASM Worker. Time and values use IEEE f64.
use std::collections::VecDeque;

mod wire;
pub use wire::MarketFrame;

const NAN: f64 = f64::NAN;
const EMPTY: [f64; 3] = [NAN; 3];
const MAX_WINDOW: usize = 10_000;
const MAX_STUDIES: usize = 60;

#[derive(Clone, Copy)]
struct Bar {
    time: f64,
    prices: [f64; 4],
    volume: f64,
}

impl Bar {
    fn input(self, source: u32) -> f64 {
        let [open, high, low, close] = self.prices;
        match source {
            1 => open,
            2 => high,
            3 => low,
            4 => (high + low) / 2.0,
            5 => (high + low + close) / 3.0,
            _ => close,
        }
    }
}

#[derive(Clone, Copy, Default)]
struct Moments {
    count: usize,
    sum: f64,
    weighted: f64,
    mean: f64,
    square: f64,
}

struct Window {
    values: Vec<f64>,
    head: usize,
    moments: Moments,
    method: u32,
    value: f64,
}

impl Window {
    fn new(length: usize, method: u32) -> Self {
        Self {
            values: vec![NAN; length],
            head: 0,
            moments: Moments::default(),
            method,
            value: NAN,
        }
    }

    fn insert(&mut self, x: f64, commit: bool, index: usize) -> f64 {
        let n = self.values.len();
        if matches!(self.method, 1 | 4) && self.value.is_finite() && x.is_finite() {
            let alpha = if self.method == 1 {
                2.0 / (n + 1) as f64
            } else {
                1.0 / n as f64
            };
            let next = self.value + alpha * (x - self.value);
            if commit {
                self.value = next;
            }
            return next;
        }
        let prior = self.values[self.head];
        let old = self.moments;
        let remove = prior.is_finite();
        let add = x.is_finite();
        let kept = old.count - usize::from(remove);
        let count = kept + usize::from(add);
        let retained_mean = if kept == 0 {
            0.0
        } else if remove {
            old.mean + (old.mean - prior) / kept as f64
        } else {
            old.mean
        };
        let retained_square = if kept == 0 {
            0.0
        } else if remove {
            old.square - (prior - old.mean) * (prior - retained_mean)
        } else {
            old.square
        };
        let mean = if add {
            retained_mean + (x - retained_mean) / count as f64
        } else {
            retained_mean
        };
        let next = Moments {
            count,
            sum: old.sum + if add { x } else { 0.0 } - if remove { prior } else { 0.0 },
            weighted: old.weighted - old.sum + if add { x * n as f64 } else { 0.0 },
            mean,
            square: (retained_square
                + if add {
                    (x - retained_mean) * (x - mean)
                } else {
                    0.0
                })
            .max(0.0),
        };
        let output = if count != n {
            NAN
        } else {
            match self.method {
                2 => next.weighted / (n * (n + 1) / 2) as f64,
                3 => (next.square / n as f64).sqrt(),
                _ => next.sum / n as f64,
            }
        };
        if commit {
            self.moments = next;
            self.values[self.head] = x;
            self.head = (self.head + 1) % n;
            self.value = output;
            if (index + 1).is_multiple_of(n.max(512)) {
                let mut state = Moments::default();
                for i in 0..n {
                    let point = self.values[(self.head + i) % n];
                    if point.is_finite() {
                        state.count += 1;
                        state.sum += point;
                        state.weighted += point * (i + 1) as f64;
                        let delta = point - state.mean;
                        state.mean += delta / state.count as f64;
                        state.square += delta * (point - state.mean);
                    }
                }
                self.moments = state;
            }
        }
        output
    }
}

struct Extreme {
    length: usize,
    high: bool,
    queue: VecDeque<(usize, f64)>,
}

impl Extreme {
    fn new(length: usize, high: bool) -> Self {
        Self {
            length,
            high,
            queue: VecDeque::with_capacity(length),
        }
    }

    fn insert(&mut self, x: f64, commit: bool, index: usize) -> f64 {
        let start = (index + 1).saturating_sub(self.length);
        let skip = usize::from(self.queue.front().is_some_and(|point| point.0 < start));
        let output = if index + 1 < self.length {
            NAN
        } else if let Some((_, prior)) = self.queue.get(skip) {
            if self.high {
                x.max(*prior)
            } else {
                x.min(*prior)
            }
        } else {
            x
        };
        if commit {
            if skip != 0 {
                self.queue.pop_front();
            }
            while self
                .queue
                .back()
                .is_some_and(|(_, tail)| if self.high { *tail <= x } else { *tail >= x })
            {
                self.queue.pop_back();
            }
            self.queue.push_back((index, x));
        }
        output
    }
}

enum Operator {
    Average(Window),
    Rsi {
        gain: Window,
        loss: Window,
        flat: f64,
    },
    Channel(Extreme, Extreme),
    Macd {
        fast: Window,
        slow: Window,
        signal: Window,
        ta_lib_seed: bool,
    },
    Boll(Window, Window, f64),
    Atr(Window, bool),
    Stochastic(Extreme, Extreme, Window, Window),
    Vwap {
        weighted: f64,
        size: f64,
    },
    Volume,
    Crossover {
        fast: Window,
        slow: Window,
        prior: f64,
    },
}

struct Study {
    source: u32,
    operator: Operator,
}

impl Study {
    fn update(
        &mut self,
        bar: Bar,
        previous: Option<Bar>,
        index: usize,
        intraday: bool,
        commit: bool,
    ) -> [f64; 3] {
        let [_, high, low, close] = bar.prices;
        let src = bar.input(self.source);
        let single = |x| [x, NAN, NAN];
        match &mut self.operator {
            Operator::Average(window) => single(window.insert(src, commit, index)),
            Operator::Rsi { gain, loss, flat } => {
                let delta = previous.map_or(NAN, |b| src - b.input(self.source));
                let movement = |x: f64| if x.is_finite() { x.max(0.0) } else { NAN };
                let g = gain.insert(movement(delta), commit, index);
                let l = loss.insert(movement(-delta), commit, index);
                single(if g + l == 0.0 {
                    *flat
                } else {
                    100.0 * g / (g + l)
                })
            }
            Operator::Channel(a, b) => [
                a.insert(high, commit, index),
                b.insert(low, commit, index),
                NAN,
            ],
            Operator::Macd {
                fast,
                slow,
                signal,
                ta_lib_seed,
            } => {
                // TA-Lib anchors both EMAs at the slow lookback; the shorter EMA seeds
                // with the last fast-period prices at that timestamp.
                let fast_input = if *ta_lib_seed && index + fast.values.len() < slow.values.len() {
                    NAN
                } else {
                    src
                };
                let difference =
                    fast.insert(fast_input, commit, index) - slow.insert(src, commit, index);
                let average = signal.insert(difference, commit, index);
                if *ta_lib_seed && !average.is_finite() {
                    EMPTY
                } else {
                    [difference, average, difference - average]
                }
            }
            Operator::Boll(average, deviation, multiplier) => {
                let basis = average.insert(src, commit, index);
                let spread = deviation.insert(src, commit, index) * *multiplier;
                [basis + spread, basis - spread, basis]
            }
            Operator::Atr(window, native_ta) => {
                let range = previous.map_or(if *native_ta { NAN } else { high - low }, |b| {
                    (high - low)
                        .max((high - b.prices[3]).abs())
                        .max((low - b.prices[3]).abs())
                });
                single(window.insert(range, commit, index))
            }
            Operator::Stochastic(upper, lower, k, d) => {
                let a = upper.insert(high, commit, index);
                let b = lower.insert(low, commit, index);
                let raw = if a == b {
                    50.0
                } else {
                    100.0 * (close - b) / (a - b)
                };
                let k_value = k.insert(raw, commit, index);
                let d_value = d.insert(k_value, commit, index);
                [k_value, d_value, 3.0 * k_value - 2.0 * d_value]
            }
            Operator::Vwap { weighted, size } => {
                let reset = intraday
                    && previous.is_some_and(|b| {
                        (b.time / 86_400_000.0).floor() != (bar.time / 86_400_000.0).floor()
                    });
                let weight =
                    if reset { 0.0 } else { *weighted } + bar.volume * (high + low + close) / 3.0;
                let total = if reset { 0.0 } else { *size } + bar.volume;
                if commit {
                    *weighted = weight;
                    *size = total;
                }
                single(if total > 0.0 { weight / total } else { NAN })
            }
            Operator::Volume => single(bar.volume),
            Operator::Crossover { fast, slow, prior } => {
                let next = fast.insert(src, commit, index) - slow.insert(src, commit, index);
                let out = if next.is_finite() && prior.is_finite() {
                    [
                        (next > 0.0 && *prior <= 0.0) as u8 as f64,
                        (next < 0.0 && *prior >= 0.0) as u8 as f64,
                        NAN,
                    ]
                } else {
                    EMPTY
                };
                if commit {
                    *prior = next;
                }
                out
            }
        }
    }
}

pub struct Engine {
    studies: Vec<Study>,
    values: Vec<[f64; 3]>,
    previous: Option<Bar>,
    forming: Option<Bar>,
    index: usize,
    intraday: bool,
}

impl Engine {
    pub fn new(intraday: bool) -> Self {
        Self {
            studies: Vec::new(),
            values: Vec::new(),
            previous: None,
            forming: None,
            index: 0,
            intraday,
        }
    }

    pub fn add(&mut self, kind: u32, source: u32, a: u32, b: u32, c: u32, option: f64) -> i32 {
        let (a, b, c) = (a as usize, b as usize, c as usize);
        if self.index != 0
            || self.forming.is_some()
            || self.studies.len() == MAX_STUDIES
            || source > 5
            || [a, b, c].iter().any(|x| *x == 0 || *x > MAX_WINDOW)
            || !option.is_finite()
        {
            return -1;
        }
        let operator = match kind {
            0 if (0.0..=2.0).contains(&option) && option.fract() == 0.0 => {
                Operator::Average(Window::new(a, option as u32))
            }
            1 => Operator::Rsi {
                gain: Window::new(a, 4),
                loss: Window::new(a, 4),
                flat: if option == 1.0 { 0.0 } else { 50.0 },
            },
            2 => Operator::Channel(Extreme::new(a, true), Extreme::new(a, false)),
            3 if a < b => Operator::Macd {
                fast: Window::new(a, 1),
                slow: Window::new(b, 1),
                signal: Window::new(c, 1),
                ta_lib_seed: option == 1.0,
            },
            4 if option > 0.0 => Operator::Boll(Window::new(a, 0), Window::new(a, 3), option),
            5 => Operator::Atr(Window::new(a, 4), option == 1.0),
            6 => Operator::Stochastic(
                Extreme::new(a, true),
                Extreme::new(a, false),
                Window::new(c, 0),
                Window::new(b, 0),
            ),
            7 => Operator::Vwap {
                weighted: 0.0,
                size: 0.0,
            },
            8 => Operator::Volume,
            9 if a < b => Operator::Crossover {
                fast: Window::new(a, 0),
                slow: Window::new(b, 0),
                prior: NAN,
            },
            _ => return -1,
        };
        self.studies.push(Study { source, operator });
        self.values.push(EMPTY);
        (self.studies.len() - 1) as i32
    }

    pub fn apply(&mut self, values: [f64; 6], closed: bool) -> i32 {
        let [time, open, high, low, close, volume] = values;
        if !values.iter().all(|x| x.is_finite())
            || time < 0.0
            || time > 9_007_199_254_740_991.0
            || time.fract() != 0.0
            || volume < 0.0
            || low > open.min(close)
            || high < open.max(close)
        {
            return -1;
        }
        if self.previous.is_some_and(|bar| time <= bar.time)
            || self.forming.is_some_and(|bar| time < bar.time)
        {
            return -2;
        }
        if let Some(forming) = self.forming.filter(|bar| time > bar.time) {
            self.settle(forming);
        }
        let bar = Bar {
            time,
            prices: [open, high, low, close],
            volume,
        };
        if closed {
            self.settle(bar);
        } else {
            self.evaluate(bar, false);
            self.forming = Some(bar);
        }
        0
    }

    pub fn values(&self) -> &[[f64; 3]] {
        &self.values
    }

    fn settle(&mut self, bar: Bar) {
        self.evaluate(bar, true);
        self.previous = Some(bar);
        self.forming = None;
        self.index += 1;
    }

    fn evaluate(&mut self, bar: Bar, commit: bool) {
        for (study, out) in self.studies.iter_mut().zip(&mut self.values) {
            *out = study.update(bar, self.previous, self.index, self.intraday, commit);
        }
    }
}

#[no_mangle]
pub extern "C" fn rt_new(intraday: u32) -> *mut Engine {
    Box::into_raw(Box::new(Engine::new(intraday != 0)))
}

/// # Safety
/// The handle must be an owned engine returned by `rt_new`, used by one thread at a time.
#[no_mangle]
pub unsafe extern "C" fn rt_free(engine: *mut Engine) {
    if !engine.is_null() {
        drop(Box::from_raw(engine));
    }
}

/// # Safety
/// The caller must provide a valid engine handle, before its first bar.
#[no_mangle]
pub unsafe extern "C" fn rt_add(
    engine: *mut Engine,
    kind: u32,
    source: u32,
    a: u32,
    b: u32,
    c: u32,
    option: f64,
) -> i32 {
    engine
        .as_mut()
        .map_or(-1, |engine| engine.add(kind, source, a, b, c, option))
}

/// # Safety
/// The caller provides a valid exclusive handle. No hot-path memory allocation.
#[no_mangle]
pub unsafe extern "C" fn rt_apply(
    engine: *mut Engine,
    time: f64,
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    volume: f64,
    closed: u32,
) -> i32 {
    if closed > 1 {
        return -1;
    }
    engine.as_mut().map_or(-1, |engine| {
        engine.apply([time, open, high, low, close, volume], closed != 0)
    })
}

/// # Safety
/// Returns 3 f64 per study, valid until the next call that mutates or frees this engine.
#[no_mangle]
pub unsafe extern "C" fn rt_values(engine: *const Engine) -> *const f64 {
    engine
        .as_ref()
        .map_or(std::ptr::null(), |e| e.values().as_ptr().cast())
}
