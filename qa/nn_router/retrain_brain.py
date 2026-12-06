"""Unified offline retraining pipeline for all 3 local router models
(MLP -> nn_weights.json, kNN -> knn_index.json, RF -> rf_model.json),
optionally incorporating masked user corrections from Flywheel feedback.

Run: python -X utf8 qa/nn_router/retrain_brain.py [--feedback path] [--skip-check]
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _run_step(label: str, cmd: list[str]) -> None:
    print(f'\n=== {label} ===')
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)


def main():
    parser = argparse.ArgumentParser(description='Retrain MLP, kNN, and RF local router models sequentially.')
    parser.add_argument('--feedback', action='append', default=[],
                        help='Optional JSONL or SQLite path containing prompt_feedback corrections.')
    parser.add_argument('--skip-check', action='store_true',
                        help='Skip qa/ml_lab/fullpath_check.py after training.')
    args = parser.parse_args()

    py = sys.executable
    gen_cmd = [py, '-X', 'utf8', 'qa/nn_router/gen_data.py']
    for fb in args.feedback:
        gen_cmd.extend(['--feedback', fb])

    _run_step('1/4 Generate training & held-out datasets', gen_cmd)
    _run_step('2/4 Train MLP router (nn_weights.json)', [py, '-X', 'utf8', 'qa/nn_router/train_nn.py'])
    _run_step('3/4 Build kNN index (knn_index.json)', [py, '-X', 'utf8', 'qa/nn_router/build_knn_index.py'])
    _run_step('4/4 Train Random Forest router (rf_model.json)', [py, '-X', 'utf8', 'qa/ml_lab/train_rf.py'])

    if not args.skip_check:
        _run_step('Full-path gate check', [py, '-X', 'utf8', 'qa/ml_lab/fullpath_check.py'])

    print('\n=== Model artifacts ===')
    for rel in ('nn_weights.json', 'knn_index.json', 'rf_model.json'):
        p = ROOT / rel
        size_mb = p.stat().st_size / 1e6 if p.exists() else 0.0
        print(f'  {rel}: {size_mb:.2f} MB')


if __name__ == '__main__':
    main()
