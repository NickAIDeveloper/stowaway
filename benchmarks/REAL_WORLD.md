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
| Android | 100,980 | 2,326 | 97.7% | audit passed |
| Apache | 64,500 | 724 | 98.9% | audit passed |
| BGL | 141,636 | 61,846 | 56.3% | audit passed |
| HDFS | 96,898 | 3,702 | 96.2% | audit passed |
| HPC | 45,422 | 45,422 | 0.0% | does not look like the output of a run; folding it could lose facts |
| Hadoop | 128,687 | 3,530 | 97.3% | audit passed |
| HealthApp | 72,555 | 906 | 98.8% | audit passed |
| Linux | 86,361 | 4,020 | 95.3% | audit passed |
| Mac | 110,693 | 16,130 | 85.4% | audit passed |
| OpenSSH | 84,716 | 6,544 | 92.3% | audit passed |
| OpenStack | 298,335 | 1,896 | 99.4% | audit passed |
| Proxifier | 88,691 | 2,981 | 96.6% | audit passed |
| Spark | 70,536 | 703 | 99.0% | audit passed |
| Thunderbird | 130,488 | 12,906 | 90.1% | audit passed |
| Windows | 86,613 | 1,063 | 98.8% | audit passed |
| Zookeeper | 108,318 | 1,942 | 98.2% | audit passed |

"Audit passed" means every line that the tool recognises as a failure or warning has an entry in the digest, with its location, count, code, and long words, plus the quoted names on error lines. These logs have no hand-labelled answers, so this is the tool's own audit and not an outside check. Other lines are counted by shape. Someone hunting an anomaly that was never worded as a failure should open the raw file.

Several digests are longer than in the first version, which knew fewer words for failure. It filed more than 300 of the 490 failed logins in the Linux log under lines not shown, and still passed its audit. BGL was refused before, because too few of its lines repeat. Its fault lines are now recognised and grouped, so it folds, though by less than the others.

HPC was refused because its lines carry no clock, level, or result that marks them as the output of a run. That check was added after the tool folded a file listing and a page an agent had asked to read, and we prefer the missed saving.

## Godot demo projects

Godot demo projects with GDScript: 133. Larger than the 3,000-token budget: 101.
Text in those 101: 2,883,041 tokens. Slices around each project's longest script: 246,899 tokens.
Median reduction 74.9%. Slices over budget: 0.

This shows that slices fit their budget on real projects. It does not show that a slice is enough to finish a task. That needs an agent benchmark such as GRACE-Bench, which we have not run.
