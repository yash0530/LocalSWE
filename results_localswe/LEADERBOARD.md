# LocalSWE Leaderboard

| Arm | Trials | Pass@1 (Cluster CI) | Pass^2 | Pass@2 | Partial | Norm Gain | Decode (t/s) | Solved/Hr | Wall (h) | Med Turns | Subs | Swap / Panics |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `claude-opus-5-6-high-cc` | 25 | **88.0%** (22/25) `[72.0, 100.0]` | — | — | 99.2% | **99.0%** | 0.0 | 6.81 | 3.23 | 9.0 | 0.0 | 0MB / 0 |
| `muse-int4-xhigh-cc` | 25 | **48.0%** (12/25) `[28.0, 68.0]` | — | — | 92.5% | **88.2%** | 77.1 | 1.31 | 9.16 | 48.0 | 0.0 | 0MB / 0 |
| `muse-q8-xhigh-cc` | 25 | **44.0%** (11/25) `[24.0, 64.0]` | — | — | 96.9% | **94.2%** | 47.4 | 0.93 | 11.83 | 43.0 | 0.0 | 0MB / 0 |
| `qwen4-oq6e-xhigh-cc` | 25 | **36.0%** (9/25) `[16.0, 56.0]` | — | — | 93.4% | **88.5%** | 110.2 | 0.51 | 17.68 | 70.0 | 0.2 | 568MB / 0 |
| `qwen4-ud-q4km-xhigh-cc` | 25 | **36.0%** (9/25) `[16.0, 56.0]` | — | — | 90.7% | **76.1%** | 113.1 | 0.39 | 23.19 | 109.0 | 0.4 | 1836MB / 0 |

## Paired Task-Level Significance Tests (Clustered Bootstrap B=10,000 & Exact Sign Test)

| Comparison (A vs B) | Tasks | A>B / B>A / Tie | Sign p | Pass@1 Δ (95% CI) | Norm Gain Δ (95% CI) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `muse-int4-xhigh-cc` vs `claude-opus-5-6-high-cc` | 25 | 0 / 10 / 15 | `0.0020` | -40.0 pts `[-60.0, -20.0]` | -10.8 pts `[-24.4, -2.0]` |
| `muse-q8-xhigh-cc` vs `claude-opus-5-6-high-cc` | 25 | 0 / 11 / 14 | `0.0010` | -44.0 pts `[-64.0, -24.0]` | -4.8 pts `[-9.7, -1.5]` |
| `qwen4-oq6e-xhigh-cc` vs `claude-opus-5-6-high-cc` | 25 | 0 / 13 / 12 | `0.0002` | -52.0 pts `[-72.0, -32.0]` | -10.5 pts `[-19.2, -3.6]` |
| `qwen4-ud-q4km-xhigh-cc` vs `claude-opus-5-6-high-cc` | 25 | 1 / 14 / 10 | `0.0010` | -52.0 pts `[-72.0, -28.0]` | -22.9 pts `[-56.6, -2.9]` |

## 5-Pillar Breakdown (Pass@1 / Norm Gain)

| Arm | Distributed & DB | Compilers, PL & VMs | Automata & Protocols | Reasoning & Optim. | Large-Repo & Security |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `claude-opus-5-6-high-cc` | 100% / 100% | 80% / 100% | 60% / 96% | 100% / 100% | 100% / 100% |
| `muse-int4-xhigh-cc` | 40% / 93% | 40% / 98% | 40% / 83% | 33% / 73% | 100% / 100% |
| `muse-q8-xhigh-cc` | 40% / 96% | 60% / 98% | 20% / 83% | 50% / 96% | 50% / 98% |
| `qwen4-oq6e-xhigh-cc` | 60% / 92% | 0% / 90% | 0% / 78% | 33% / 86% | 100% / 100% |
| `qwen4-ud-q4km-xhigh-cc` | 40% / 97% | 40% / 74% | 0% / 18% | 33% / 94% | 75% / 100% |
