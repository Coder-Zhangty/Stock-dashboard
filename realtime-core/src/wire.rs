// Native decoder for the public V5 MessagePack market packet. The JSON bootstrap
// provides epoch/sequence and the application owns the recovery state machine.
const SAFE_INTEGER: u64 = 9_007_199_254_740_991;

#[repr(C)]
#[derive(Debug, PartialEq)]
pub struct MarketFrame {
    pub symbol_id: u64,
    pub timeframe_s: u64,
    pub seq_id: u64,
    pub bar_ts_ms: u64,
    pub closed: u32,
    pub ohlcv: [f64; 5],
}

fn take<const N: usize>(input: &mut &[u8]) -> Option<[u8; N]> {
    let (bytes, rest) = input.split_at_checked(N)?;
    *input = rest;
    bytes.try_into().ok()
}

enum Number {
    Unsigned(u64),
    Signed(i64),
    Real(f64),
}

impl Number {
    fn integer(self) -> Option<u64> {
        match self {
            Self::Unsigned(value) if value <= SAFE_INTEGER => Some(value),
            _ => None,
        }
    }

    fn value(self) -> Option<f64> {
        match self {
            Self::Unsigned(value) if value <= SAFE_INTEGER => Some(value as f64),
            Self::Signed(value) if value.unsigned_abs() <= SAFE_INTEGER => Some(value as f64),
            Self::Real(value) if value.is_finite() => Some(value),
            _ => None,
        }
    }
}

fn number(input: &mut &[u8]) -> Option<Number> {
    let [tag] = take::<1>(input)?;
    Some(match tag {
        0x00..=0x7f => Number::Unsigned(tag.into()),
        0xcc => Number::Unsigned(u8::from_be_bytes(take(input)?).into()),
        0xcd => Number::Unsigned(u16::from_be_bytes(take(input)?).into()),
        0xce => Number::Unsigned(u32::from_be_bytes(take(input)?).into()),
        0xcf => Number::Unsigned(u64::from_be_bytes(take(input)?)),
        0xd0 => Number::Signed(i8::from_be_bytes(take(input)?).into()),
        0xd1 => Number::Signed(i16::from_be_bytes(take(input)?).into()),
        0xd2 => Number::Signed(i32::from_be_bytes(take(input)?).into()),
        0xd3 => Number::Signed(i64::from_be_bytes(take(input)?)),
        0xe0..=0xff => Number::Signed((tag as i8).into()),
        0xcb => Number::Real(f64::from_be_bytes(take(input)?)),
        _ => return None,
    })
}

fn decode(mut packet: &[u8]) -> Option<MarketFrame> {
    if take::<1>(&mut packet)? != [0x9a] {
        return None;
    }
    let symbol_id = number(&mut packet)?.integer()?;
    let timeframe_s = number(&mut packet)?.integer()?;
    let seq_id = number(&mut packet)?.integer()?;
    let bar_ts_ms = number(&mut packet)?.integer()?.checked_mul(1_000)?;
    let flags = number(&mut packet)?.integer()?;
    if symbol_id == 0 || timeframe_s == 0 || seq_id == 0 || bar_ts_ms > SAFE_INTEGER || flags > 63 {
        return None;
    }
    let mut ohlcv = [0.0; 5];
    for (index, value) in ohlcv.iter_mut().enumerate() {
        let item = number(&mut packet)?;
        *value = if flags & (2 << index) == 0 {
            item.value()?
        } else {
            let denominator = if index == 4 { 100_000_000.0 } else { 100.0 };
            match item {
                Number::Real(_) => return None,
                value => value.value()? / denominator,
            }
        };
    }
    let [open, high, low, close, volume] = ohlcv;
    if !packet.is_empty() || high < open.max(close) || low > open.min(close) || volume < 0.0 {
        return None;
    }
    Some(MarketFrame {
        symbol_id,
        timeframe_s,
        seq_id,
        bar_ts_ms,
        closed: (flags & 1) as u32,
        ohlcv,
    })
}

/// # Safety
/// `bytes` must remain readable for `length` bytes and `out` must be aligned and
/// writable for one frame. The function does not retain pointers or allocate.
#[no_mangle]
pub unsafe extern "C" fn rt_decode_market(
    bytes: *const u8,
    length: usize,
    out: *mut MarketFrame,
) -> i32 {
    if bytes.is_null() || out.is_null() || !(10..=96).contains(&length) {
        return -1;
    }
    let Some(frame) = decode(std::slice::from_raw_parts(bytes, length)) else {
        return -1;
    };
    out.write(frame);
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixed_price_scale_and_sequence_round_trip() {
        let packet = [
            0x9a, 1, 0xcd, 0x01, 0x2c, 17, 0xce, 0x6b, 0x49, 0xd2, 0x00, 63, 0xcd, 0x27, 0x10,
            0xcd, 0x27, 0xd8, 0xcd, 0x26, 0x48, 0xcd, 0x27, 0x74, 0xce, 0x07, 0x73, 0x59, 0x40,
        ];
        let frame = decode(&packet).unwrap();
        assert_eq!(frame.symbol_id, 1);
        assert_eq!(frame.timeframe_s, 300);
        assert_eq!(frame.seq_id, 17);
        assert_eq!(frame.bar_ts_ms, 1_800_000_000_000);
        assert_eq!(frame.closed, 1);
        assert_eq!(frame.ohlcv, [100.0, 102.0, 98.0, 101.0, 1.25]);
        assert!(decode(&packet[..27]).is_none());
    }
}
