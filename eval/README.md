# eval/

Inputs and committed results of the evaluation harness. The procedures are in
[docs/EVALUATION.md](../docs/EVALUATION.md), and the code is in `backend/src/inforce/eval/`.

| Path | Contents | Changes |
|---|---|---|
| `parse_quality/` | The parse-quality report (DESIGN §7.3): coverage, anomalies and every anomaly with its path, per text in the corpus | Regenerated with `make report` whenever the parser or the corpus changes; review the diff |
| `validity/` | The validity report (DESIGN §8.5): instruction coverage, edges, effective dates, every eCFR version checked against the derivation, and cross-references that point nowhere | Regenerated with `make graph` whenever the grammar, the derivation or the corpus changes; review the diff |
| `ground_truth/` | Frozen external labels: the eCFR version index of 31 CFR Chapter X, with its sha256 and freeze metadata | Never edited after freezing (Shift 02) |
| `gold/` | About 100 hand-written tasks (YAML), each with `as_of` and required clause ids | Through reviewed PRs only (Shift 08) |
| `baselines/` | Committed metric baselines that the CI gate compares against | Only through a PR that attaches the eval report (Shift 16) |
| `reports/` | Eval reports (`reports/local/` is git-ignored) | Written by the runner |
