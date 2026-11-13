# eval/

Inputs and committed results of the evaluation harness. The procedures are in
[docs/EVALUATION.md](../docs/EVALUATION.md), and the code is in `backend/src/inforce/eval/`.

| Path | Contents | Changes |
|---|---|---|
| `ground_truth/` | Frozen external labels, e.g. `annex_2025-11-28.csv` with its sha256 | Never edited after freezing (Shift 02) |
| `gold/` | About 100 hand-written tasks (YAML), each with `as_of` and required clause ids | Through reviewed PRs only (Shift 08) |
| `baselines/` | Committed metric baselines that the CI gate compares against | Only through a PR that attaches the eval report (Shift 16) |
| `reports/` | Eval reports (`reports/local/` is git-ignored) | Written by the runner |
