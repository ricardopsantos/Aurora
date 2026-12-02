//! Model providers. Python Aurora has one provider class for every backend
//! (`make_provider` always builds `OpenAICompatProvider`); so does this.

pub mod net;
pub mod openai_compat;
pub mod sse;

pub use openai_compat::OpenAiCompat;

/// The per-model catalog Python ships (`aurora/providers/remote_context_limits.json`).
const REMOTE_CONTEXT_LIMITS: &str = include_str!("../../../aurora/providers/remote_context_limits.json");

/// Python `static_context_limit` (R95i): the catalog's `context_size` for the
/// model, else the provider's `context_limit:`, else 128 000. No network: the
/// live lookup is `OpenAiCompat::live_context_limit` (R2/R223), tried first.
pub fn static_context_limit(model: &str, provider_cfg: &serde_json::Value) -> u64 {
    let listed = serde_json::from_str::<serde_json::Value>(REMOTE_CONTEXT_LIMITS)
        .ok()
        .and_then(|v| v.as_array().cloned())
        .and_then(|a| a.into_iter().find(|e| e["model"] == model))
        .and_then(|e| e["context_size"].as_u64())
        .filter(|n| *n > 0);
    listed
        .or_else(|| match &provider_cfg["context_limit"] {
            serde_json::Value::Number(n) => n.as_f64().map(|f| f as u64),
            serde_json::Value::String(s) => s.trim().parse::<f64>().ok().map(|f| f as u64),
            _ => None,
        }.filter(|n| *n > 0))
        .unwrap_or(128_000)
}

/// Python `cost_for` (R203/R192): the turn's price from the catalog, or None for an unpriced model. Cache reads
/// are billed at `price_cache_read_per_mtok`, else a tenth of the input price; `cached` is clamped to `inp`.
pub fn cost_for(model: &str, inp: u64, out: u64, cached: u64) -> Option<f64> {
    let listed = serde_json::from_str::<serde_json::Value>(REMOTE_CONTEXT_LIMITS).ok()?;
    let entry = listed.as_array()?.iter().find(|e| e["model"] == model)?.clone();
    let price_in = entry["price_in_per_mtok"].as_f64()?;
    let price_out = entry["price_out_per_mtok"].as_f64()?;
    let price_cache = entry["price_cache_read_per_mtok"].as_f64().unwrap_or(price_in * CACHE_READ_FALLBACK);
    let cached = cached.min(inp);
    Some(((inp - cached) as f64 * price_in + cached as f64 * price_cache + out as f64 * price_out) / 1_000_000.0)
}

/// Python `_CACHE_READ_FALLBACK`.
const CACHE_READ_FALLBACK: f64 = 0.1;

#[cfg(test)]
mod cost_tests {
    #[test]
    fn priced_cached_and_unpriced() {
        let cat: serde_json::Value = serde_json::from_str(super::REMOTE_CONTEXT_LIMITS).unwrap();
        let priced = cat.as_array().unwrap().iter().find(|e| e["price_in_per_mtok"].is_number() && e["price_out_per_mtok"].is_number()).unwrap();
        let (m, pin, pout) = (priced["model"].as_str().unwrap(), priced["price_in_per_mtok"].as_f64().unwrap(), priced["price_out_per_mtok"].as_f64().unwrap());
        let pc = priced["price_cache_read_per_mtok"].as_f64().unwrap_or(pin * 0.1);
        let got = super::cost_for(m, 1_000_000, 1_000_000, 0).unwrap();
        assert!((got - (pin + pout)).abs() < 1e-9);
        let got = super::cost_for(m, 1_000_000, 0, 2_000_000).unwrap();      // cached is clamped to inp
        assert!((got - pc).abs() < 1e-9);
        assert_eq!(super::cost_for("no-such-model", 10, 10, 0), None);
    }
}

#[cfg(test)]
mod limit_tests {
    #[test]
    fn catalog_then_config_then_default() {
        let none = serde_json::json!({});
        assert_eq!(super::static_context_limit("moonshotai/kimi-k3", &none), 1_048_576);
        assert_eq!(super::static_context_limit("x", &serde_json::json!({"context_limit": 32768})), 32768);
        assert_eq!(super::static_context_limit("x", &none), 128_000);
    }
}
