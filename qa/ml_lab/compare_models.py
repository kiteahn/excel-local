"""Model-zoo comparison for the pass-2 recovery router.

Trains Logistic Regression / Random Forest / XGBoost / LightGBM
on the SAME featurization and training set as the production
MLP (qa/nn_router), tunes on a stratified split of the training
set only, then evaluates every model — plus the production MLP
and the kNN voter — on identical surfaces:

  * held-out phrase families (general.jsonl, diagnostic);
  * the hand-written 180-case corpus at ACTION level
    (expected 'clarify' counts as the 'none'/abstain class);
  * ext3/ext4 probes: wrong-action counts;
  * false-'clean' predictions on the corpus (safety).

Gate: qa/ml_lab/README.md (pre-registered). Training-side only;
nothing here is imported by the app.
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy import sparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qa' / 'nn_router'))

import common  # qa/nn_router/common.py — featurize/fold/ACTIONS

ACTIONS = common.ACTIONS
IDX = {a: i for i, a in enumerate(ACTIONS)}


def load_jsonl(path):
    return [json.loads(l) for l in Path(path).read_text(encoding='utf-8').splitlines() if l.strip()]


def to_matrix(texts):
    rows, cols, vals = [], [], []
    for r, t in enumerate(texts):
        for c, v in common.featurize(t).items():
            rows.append(r); cols.append(c); vals.append(v)
    return sparse.csr_matrix((vals, (rows, cols)), shape=(len(texts), common.DIM))


def extract_cases(fname):
    """Pull the CASES literal out of an eval module via AST —
    the modules run evaluations at import, so never import them."""
    import ast
    tree = ast.parse((ROOT / 'qa' / fname).read_text(encoding='utf-8'))
    keep = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            keep.append(node)
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == 'CASES' for t in node.targets):
                break
    ns = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), fname, 'exec'), ns)
    return ns.get('CASES', [])


def corpus_cases():
    cases = []
    for mod_name in ('intel_eval.py', 'intel_eval_ext.py', 'intel_eval_ext2.py'):
        for row in extract_cases(mod_name):
            cases.append((row[0], row[3]))
    return cases


def probe_cases(fname):
    return [(row[0], row[3] if len(row) > 3 else row[-1]) for row in extract_cases(fname)]


def acc(preds, golds):
    return sum(1 for p, g in zip(preds, golds) if p == g) / max(1, len(golds))


def main():
    train = load_jsonl(ROOT / 'qa' / 'nn_router' / 'train.jsonl')
    general = load_jsonl(ROOT / 'qa' / 'nn_router' / 'general.jsonl')
    X_all = to_matrix([r['text'] for r in train])
    y_all = np.array([IDX[r['action']] for r in train])
    X_gen = to_matrix([r['text'] for r in general])
    y_gen = np.array([IDX[r['action']] for r in general])

    corp = corpus_cases()
    print(f'corpus cases extracted: {len(corp)}')
    corp_texts = [c[0] for c in corp]
    corp_gold = ['none' if c[1] == 'clarify' else c[1] for c in corp]
    X_corp = to_matrix(corp_texts)

    probes = {}
    for fname in ('intel_eval_ext3.py', 'intel_eval_ext4.py'):
        pc = probe_cases(fname)
        probes[fname] = pc
        print(f'{fname}: {len(pc)} cases extracted')

    # ---- baselines: production MLP + kNN ----
    import nn_router as prod_nn
    import knn_router

    def mlp_predict(texts):
        out = []
        for t in texts:
            a, _p = prod_nn.predict(t)
            out.append(a)
        return out

    def knn_predict(texts):
        out = []
        for t in texts:
            r = knn_router.predict_knn(t)
            out.append(r[0] if r else 'none')
        return out

    results = {}

    def evaluate(name, predict_fn, texts_by_set):
        row = {}
        gen_pred = predict_fn([r['text'] for r in general])
        row['heldout'] = acc(gen_pred, [r['action'] for r in general])
        corp_pred = predict_fn(corp_texts)
        row['corpus_acc'] = acc(corp_pred, corp_gold)
        row['false_clean'] = sum(1 for p, g in zip(corp_pred, corp_gold) if p == 'clean' and g != 'clean')
        wrongs = {}
        for fname, pc in probes.items():
            pp = predict_fn([c[0] for c in pc])
            w = 0
            for p, c in zip(pp, pc):
                exp = c[1]
                if exp == 'any':
                    continue
                gold = 'none' if exp == 'clarify' else exp
                if p != gold and p != 'none':
                    w += 1
            wrongs[fname] = w
        row['probe_wrong'] = wrongs
        t0 = time.time()
        predict_fn(corp_texts)
        row['latency_ms'] = (time.time() - t0) / max(1, len(corp_texts)) * 1000
        results[name] = row
        print(f"{name:22s} heldout {row['heldout']:.3f} | corpus {row['corpus_acc']:.3f} | "
              f"false-clean {row['false_clean']} | probe wrongs {wrongs} | {row['latency_ms']:.1f} ms/prompt")

    print('--- baselines ---')
    evaluate('MLP (production)', mlp_predict, None)
    evaluate('kNN (flagged)', knn_predict, None)

    # ---- tuning split (train only) ----
    rng = np.random.RandomState(42)
    val_idx = []
    for a in range(len(ACTIONS)):
        idx = np.where(y_all == a)[0]
        rng.shuffle(idx)
        val_idx.extend(idx[:max(1, int(0.15 * len(idx)))])
    val_idx = np.array(sorted(val_idx))
    tr_idx = np.array([i for i in range(len(y_all)) if i not in set(val_idx.tolist())])
    X_tr, y_tr = X_all[tr_idx], y_all[tr_idx]
    X_val, y_val = X_all[val_idx], y_all[val_idx]

    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import RandomForestClassifier
    import xgboost as xgb
    import lightgbm as lgb

    def tune(name, make, grid):
        best = None
        for params in grid:
            m = make(**params)
            m.fit(X_tr, y_tr)
            s = acc(list(m.predict(X_val)), list(y_val))
            print(f'  {name} {params} -> val {s:.3f}')
            if best is None or s > best[1]:
                best = (params, s)
        print(f'  {name} BEST {best[0]} val {best[1]:.3f}')
        m = make(**best[0])
        m.fit(X_all, y_all)
        return m

    print('--- tuning + final models ---')
    models = {}
    models['logreg'] = tune('logreg', lambda **p: LogisticRegression(max_iter=2000, **p),
                            [{'C': 1.0}, {'C': 4.0}, {'C': 16.0}])
    models['rf'] = tune('rf', lambda **p: RandomForestClassifier(n_jobs=2, random_state=42, **p),
                        [{'n_estimators': 300, 'max_depth': None, 'min_samples_leaf': 1},
                         {'n_estimators': 300, 'max_depth': 24, 'min_samples_leaf': 2}])
    models['xgb'] = tune('xgb', lambda **p: xgb.XGBClassifier(tree_method='hist', n_jobs=2, **p),
                         [{'n_estimators': 300, 'max_depth': 6, 'learning_rate': 0.1},
                          {'n_estimators': 600, 'max_depth': 9, 'learning_rate': 0.06}])
    models['lgbm'] = tune('lgbm', lambda **p: lgb.LGBMClassifier(verbose=-1, n_jobs=2, **p),
                          [{'n_estimators': 300, 'num_leaves': 31, 'learning_rate': 0.08},
                           {'n_estimators': 600, 'num_leaves': 63, 'learning_rate': 0.05}])

    mats = {'gen': X_gen, 'corp': X_corp}
    for name, m in models.items():
        def make_pred(m=m):
            def f(texts):
                X = mats['gen'] if len(texts) == len(general) else mats['corp'] if len(texts) == len(corp_texts) else to_matrix(texts)
                return [ACTIONS[i] for i in m.predict(X)]
            return f
        evaluate(name, make_pred(), None)

    (ROOT / 'qa' / 'ml_lab' / 'results.json').write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print('saved qa/ml_lab/results.json')


if __name__ == '__main__':
    main()
