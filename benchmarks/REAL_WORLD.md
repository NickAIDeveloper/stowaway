# Public data

Synthetic fixtures can flatter the code written beside them. So the same tools were run on two public collections, unchanged. Counted with tiktoken's o200k_base on 27 December 2026.

```bash
git clone https://github.com/logpai/loghub
git clone https://github.com/godotengine/godot-demo-projects
git -C loghub checkout dd61d0952749ee7963bde24220d1be5ede023033
git -C godot-demo-projects checkout 64e8cd6dd1495acf1dfa1461d632b9b18abeab0e
python3 benchmarks/real_world.py --loghub loghub --godot godot-demo-projects
```

## System logs, from loghub

| Log (2,000 lines each) | Tokens | Digest | Smaller by | Outcome |
|---|---:|---:|---:|---|
| Android | 100,980 | 1,042 | 99.0% | audit passed |
| Apache | 64,500 | 724 | 98.9% | audit passed |
| BGL | 141,636 | 141,636 | 0.0% | reads as prose or unique records; digesting it would lose facts |
| HDFS | 96,898 | 4,362 | 95.5% | audit passed |
| HPC | 45,422 | 45,422 | 0.0% | does not look like the output of a run; folding it could lose facts |
| Hadoop | 128,687 | 3,160 | 97.5% | audit passed |
| HealthApp | 72,555 | 939 | 98.7% | audit passed |
| Linux | 86,361 | 959 | 98.9% | audit passed |
| Mac | 110,693 | 12,140 | 89.0% | audit passed |
| OpenSSH | 84,716 | 5,929 | 93.0% | audit passed |
| OpenStack | 298,335 | 1,731 | 99.4% | audit passed |
| Proxifier | 88,691 | 3,220 | 96.4% | audit passed |
| Spark | 70,536 | 703 | 99.0% | audit passed |
| Thunderbird | 130,488 | 11,447 | 91.2% | audit passed |
| Windows | 86,613 | 1,025 | 98.8% | audit passed |
| Zookeeper | 108,318 | 1,979 | 98.2% | audit passed |

"Audit passed" means the location, count, code, and long words of every error and warning line are in the digest, plus the quoted names on error lines. These logs have no hand-labelled answers, so this is the tool's own audit and not an outside check. The audit does not cover informational lines, which are counted by shape. Someone hunting an anomaly that was never logged as a warning should open the raw file.

BGL was refused because too few of its lines repeat. HPC was refused because its lines carry no clock, level, or result that marks them as the output of a run. The first version folded it by 93.1%. That check was added after the tool folded a file listing and a page an agent had asked to read, and we prefer the missed saving.

## Godot demo projects

Godot demo projects with GDScript: 133. Larger than the 3,000-token budget: 101.
Text in those 101: 2,883,041 tokens. Slices around each project's longest script: 246,899 tokens.
Median reduction 74.9%. Slices over budget: 0.

This shows that slices fit their budget on real projects. It does not show that a slice is enough to finish a task. That needs an agent benchmark such as GRACE-Bench, which we have not run.
