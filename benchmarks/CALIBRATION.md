# How good is the built-in token estimator?

Without tiktoken, Stowaway counts tokens with a small estimator. This table compares it with the o200k_base tokenizer on text cut into 4,000-character chunks. The last column is the usual "characters divided by four" rule.

| Kind of text | Chunks | Exact tokens | Estimator bias | Median error per chunk | chars/4 bias |
|---|---:|---:|---:|---:|---:|
| Godot scenes | 531 | 741,311 | -9.8% | 5.6% | -44.1% |
| GDScript | 519 | 263,401 | +13.0% | 13.5% | -5.8% |
| Godot shaders | 50 | 15,740 | +6.1% | 7.4% | -25.2% |
| Godot import files | 466 | 179,638 | +15.1% | 8.8% | -23.0% |
| System logs | 558 | 857,923 | -3.7% | 5.1% | -35.4% |
| Markdown | 163 | 41,874 | +3.9% | 4.9% | +6.2% |
| Python (standard library) | 402 | 359,079 | +0.8% | 3.4% | +5.8% |

The Godot files and logs come from the commits listed in [REAL_WORLD.md](REAL_WORLD.md). The Python files are the top level of the Python 3.13 standard library. Measured on 26 December 2026 with `calibrate_tokens.py`.

We did not test against Grok's own tokenizer. Ratios between two texts of the same kind are safer than absolute counts, and most decisions here rest on ratios. Token budgets do not, so leave some room in them. For exact billing, use the usage figures your provider returns.
