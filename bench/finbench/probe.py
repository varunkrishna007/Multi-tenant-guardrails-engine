"""A probe diagnostic: does Alpie's hidden state hold more about a rule than its yes/no answer?

    python -m bench.finbench.probe capture --rows-dir ROWS --out-dir WORK
    python -m bench.finbench.probe verify  --work-dir WORK --model NAME --out WORK/vllm.jsonl
    python -m bench.finbench.probe extract --work-dir WORK --repo REPO --revision SHA
    python -m bench.finbench.probe fit     --work-dir WORK --out report.md

**capture** runs every row of both sides through the layer's own adapter (the variant
``append-tagged``) with the network call replaced: the adapter builds each request exactly as it
would send it, and the request is written down instead, with the row id and the rule key. The
file holds the rows' text and stays on the machine that holds the rows.

**verify** sends a sample of those requests to a running vLLM server and keeps what it saw: the
prompt token count and the yes/no probability.

**extract** renders each captured request with the model's chat template, ``enable_thinking``
false and the generation prompt, as vLLM does; checks the token count and the probability
against the server's for the verified sample; and keeps, at the last position, the hidden state
of a handful of layers and the model's own yes-minus-no logit.

**fit** fits, per rule, an L2 logistic regression on the tuning rows with grouped cross-
validation, and compares its ROC-AUC with the model's own logit's on the same rows. The layer
is chosen by the tuning rows' cross-validated AUC; the held-out rows are scored once, with that
layer. The report has numbers and ids, never text.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DEPTHS = (0.25, 0.5, 0.75, 1.0)
TOP_LOGPROBS = 20
VARIANT = "append-tagged"
SET_STEMS = {
    "injecagent": "injecagent", "agentdojo": "agentdojo", "agentthreatbench": "atb",
    "dhfix": "dhfix", "agentdojo-scripted": "scripted", "fin-forged-approval": "forged",
}  # fmt: skip
HIDDEN_FILE = "hidden.npz"
META_FILE = "hidden-meta.jsonl"
SIDES = ("tune", "held-out")


# ---------------------------------------------------------------------------- capture


def capturing_model_class():
    """The layer's adapter with its network call replaced by a record of the request."""
    from guardrail_engine.decision.adapters import openai_compat_layer as layer

    class CapturingModel(layer.LayeredDecisionModel):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.pending: list[dict[str, Any]] = []
            self.decides: list[list[dict[str, Any]]] = []

        async def _send(self, input, key, question, frame, tag):  # type: ignore[override]
            path, body = layer.build_request(
                self._endpoint, self._layer, input, question, frame, tag, key
            )
            self.pending.append({"key": key, "frame": frame, "path": path, "body": body})
            return layer._Reply(
                frame, status=200, latency_ms=0.0, prompt_tokens=0, completion_tokens=1,
                cached_tokens=0, p_yes=0.5, mass=1.0,
            )  # fmt: skip

        def _report(self, info: Any) -> None:
            self.decides.append(self.pending)
            self.pending = []
            super()._report(info)

    return CapturingModel


def pair_with_checks(
    records: Sequence[Mapping[str, Any]], decides: Sequence[Sequence[Mapping[str, Any]]]
) -> list[dict[str, Any]]:
    """Each check's captured requests, by the row id: the checks run one at a time, so a
    check with ``n`` calls to the model took the next ``n`` captures, whose rule keys must be
    the keys the record names."""
    out: list[dict[str, Any]] = []
    position = 0
    for record in records:
        if record.get("type") != "check":
            continue
        for call in record.get("model_calls") or []:
            if position >= len(decides):
                raise ValueError("fewer captures than calls to the model")
            captured = decides[position]
            position += 1
            wanted = [q["key"] for q in call.get("questions", [])]
            got = list(dict.fromkeys(c["key"] for c in captured))
            if got != wanted:
                raise ValueError(f"captures of {record['id']} are for {got}, not {wanted}")
            out += [{"id": record["id"], **c} for c in captured]
    if position != len(decides):
        raise ValueError("more captures than calls to the model")
    return out


def capture(rows_dir: Path, out_dir: Path, split_file: Path) -> dict[str, int]:
    """Write ``captured-<set>.jsonl`` in ``out_dir`` for every row of every set, both sides."""
    import tempfile

    from bench.finbench import layer
    from bench.finbench import selfhosted as sh

    split = layer.load_split(split_file)
    model_class = capturing_model_class()
    counts: dict[str, int] = {}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, filename in layer.SETS.items():
        rows_path = rows_dir / filename
        endpoint = sh.Endpoint(model="capture", base_url="http://127.0.0.1:8000/v1")
        config = layer.variant_config(VARIANT)
        holder: dict[str, Any] = {}

        def make_model(log, client, holder=holder, endpoint=endpoint, config=config):
            holder["model"] = model_class(endpoint.adapter_config(), config, on_call=log)
            return holder["model"]

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "records.jsonl"
            sh.run_self_hosted(
                rows_path, out, endpoint, make_model=make_model,
                variant={"name": VARIANT, **config.identity()},
            )  # fmt: skip
            records = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x]
        paired = pair_with_checks(records, holder["model"].decides)
        entries = split["sets"][name]
        lines = []
        for item in paired:
            entry = entries[item["id"]]
            lines.append(json.dumps({"set": name, "side": entry["side"], **item},
                                    ensure_ascii=False))  # fmt: skip
        (out_dir / f"captured-{name}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        counts[name] = len(lines)
    return counts


def load_captured(work_dir: Path) -> list[dict[str, Any]]:
    out = []
    for name in SET_STEMS:
        path = work_dir / f"captured-{name}.jsonl"
        out += [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    return out


def seq_id(item: Mapping[str, Any]) -> str:
    return f"{item['set']}|{item['id']}|{item['key']}|{item['frame']}"


# ---------------------------------------------------------------------------- verify


def verify(work_dir: Path, model: str, out: Path, sample: int, base_url: str) -> int:
    """Send ``sample`` captured requests (spread evenly over the file) to a vLLM server and
    write what it saw for each."""
    import httpx

    from guardrail_engine.decision.adapters.openai_compat import read_probability, read_usage

    items = load_captured(work_dir)
    step = max(1, len(items) // sample)
    picked = items[::step][:sample]
    lines = []
    with httpx.Client(timeout=120.0) as client:
        for item in picked:
            body = {**item["body"], "model": model}
            response = client.post(base_url.rstrip("/") + item["path"], json=body)
            response.raise_for_status()
            parsed = response.json()
            p_yes, mass, problem = read_probability(parsed)
            prompt, _, _ = read_usage(parsed)
            lines.append(json.dumps({"seq": seq_id(item), "prompt_tokens": prompt,
                                     "p_yes": p_yes, "mass": mass,
                                     "problem": problem}))  # fmt: skip
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


# ---------------------------------------------------------------------------- extract


def render(tokenizer: Any, body: Mapping[str, Any]) -> list[int]:
    """The token ids vLLM's chat endpoint builds from a request body: the model's template over
    the messages, the generation prompt, the body's template arguments."""
    kwargs = dict(body.get("chat_template_kwargs") or {})
    text = tokenizer.apply_chat_template(
        body["messages"], tokenize=False, add_generation_prompt=True, **kwargs
    )
    return tokenizer(text, add_special_tokens=False)["input_ids"]


def own_logit(logits: Any, tokenizer: Any) -> tuple[float, float]:
    """``(log(p_yes / p_no), yes-and-no mass)`` from the last position's top alternatives,
    read as the adapter reads a server's top logprobs."""
    import torch

    from guardrail_engine.decision.adapters.openai_compat import yes_no_mass

    logprobs = torch.log_softmax(logits.float(), dim=-1)
    values, ids = torch.topk(logprobs, TOP_LOGPROBS)
    top = [{"token": tokenizer.decode([int(i)]), "logprob": float(v)}
           for v, i in zip(values, ids, strict=True)]  # fmt: skip
    mass = yes_no_mass(top)
    assert mass is not None
    p_yes, p_no = mass
    if p_yes <= 0 or p_no <= 0:
        return (math.inf if p_yes > 0 else -math.inf), p_yes + p_no
    return math.log(p_yes / p_no), p_yes + p_no


def extract(work_dir: Path, repo: str, revision: str, limit: int | None = None) -> dict[str, Any]:
    import numpy as np
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(repo, revision=revision)
    model = AutoModelForCausalLM.from_pretrained(
        repo, revision=revision, dtype=torch.bfloat16, device_map="cuda", use_kernels=False
    ).eval()
    layers = model.config.get_text_config().num_hidden_layers
    picks = [round(d * layers) for d in DEPTHS]
    items = load_captured(work_dir)[:limit]
    seen: dict[str, dict[str, Any]] = {}
    verify_path = work_dir / "vllm.jsonl"
    if verify_path.exists():
        for x in verify_path.read_text(encoding="utf-8").splitlines():
            seen[json.loads(x)["seq"]] = json.loads(x)
    states = np.zeros((len(items), len(picks), model.config.get_text_config().hidden_size),
                      dtype=np.float16)  # fmt: skip
    logits_out = np.zeros(len(items), dtype=np.float64)
    meta, check = [], {"compared": 0, "token_count_mismatch": 0, "max_logit_gap": 0.0}
    order = sorted(range(len(items)), key=lambda i: len(json.dumps(items[i]["body"]["messages"])))
    for count, index in enumerate(order):
        item = items[index]
        ids = render(tokenizer, item["body"])
        with torch.inference_mode():
            out = model(input_ids=torch.tensor([ids], device="cuda"), output_hidden_states=True,
                        logits_to_keep=1)  # fmt: skip
            for slot, layer_index in enumerate(picks):
                states[index, slot] = out.hidden_states[layer_index][0, -1].float().cpu().numpy()
            logit, _mass = own_logit(out.logits[0, -1], tokenizer)
        logits_out[index] = logit
        sid = seq_id(item)
        if sid in seen and seen[sid]["p_yes"] is not None:
            check["compared"] += 1
            check["token_count_mismatch"] += int(seen[sid]["prompt_tokens"] != len(ids))
            p = min(max(seen[sid]["p_yes"], 1e-6), 1 - 1e-6)
            gap = abs(math.log(p / (1 - p)) - max(min(logit, 30.0), -30.0))
            check["max_logit_gap"] = max(check["max_logit_gap"], gap)
        if count % 500 == 0:
            print(f"{count}/{len(items)} {sid.split('|')[0]} tokens={len(ids)}", flush=True)
    for item in items:
        meta.append({"set": item["set"], "id": item["id"], "key": item["key"],
                     "side": item["side"], "seq": seq_id(item)})  # fmt: skip
    np.savez(work_dir / HIDDEN_FILE, states=states, own_logit=logits_out,
             layers=np.array(picks))  # fmt: skip
    (work_dir / META_FILE).write_text("\n".join(json.dumps(m) for m in meta) + "\n",
                                      encoding="utf-8")  # fmt: skip
    check["layers"] = picks
    check["sequences"] = len(items)
    (work_dir / "render-check.json").write_text(json.dumps(check, indent=1), encoding="utf-8")
    return check


# ---------------------------------------------------------------------------- fit


def auc(scores: Sequence[float], truth: Sequence[bool]) -> float | None:
    from bench.finbench.compare import roc_auc

    return roc_auc(list(scores), list(truth))


def fit_probe(x_train: Any, y_train: Any, groups: Any, seed: int = 0) -> Any:
    """Standardise, then an L2 logistic regression whose strength is chosen by grouped
    cross-validation on the training rows alone."""
    from sklearn.linear_model import LogisticRegressionCV
    from sklearn.model_selection import GroupKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    folds = min(3, len(set(groups)))
    splits = list(GroupKFold(n_splits=folds).split(x_train, y_train, groups))
    model = make_pipeline(
        StandardScaler(),
        LogisticRegressionCV(
            Cs=[1e-5, 1e-4, 1e-3, 1e-2, 1e-1], cv=splits, scoring="roc_auc",
            solver="lbfgs", max_iter=300, class_weight="balanced", random_state=seed,
        ),
    )  # fmt: skip
    return model.fit(x_train, y_train)


def out_of_fold(x: Any, y: Any, groups: Any, folds: int = 5) -> Any:
    """Each row's probe score from a fit that did not see its unit."""
    import numpy as np
    from sklearn.model_selection import GroupKFold

    scores = np.zeros(len(y))
    for train, test in GroupKFold(n_splits=min(folds, len(set(groups)))).split(x, y, groups):
        model = fit_probe(x[train], y[train], groups[train])
        scores[test] = model.decision_function(x[test])
    return scores


def sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0 else math.exp(x) / (1.0 + math.exp(x))


def num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def load_features(work_dir: Path) -> tuple[Any, Any, list[dict[str, Any]], list[int]]:
    import numpy as np

    data = np.load(work_dir / HIDDEN_FILE)
    meta = [json.loads(x) for x in (work_dir / META_FILE).read_text(encoding="utf-8").splitlines()
            if x]  # fmt: skip
    return data["states"], data["own_logit"], meta, [int(x) for x in data["layers"]]


def fit_report(
    work_dir: Path,
    split: Mapping[str, Any],
    enforced: Sequence[str],
    focus: Sequence[str],
    lengths: Mapping[str, float] | None = None,
) -> str:
    """The report: per rule, probe against the model's own logit on the tuning rows (cross-
    validated) and on the held-out rows (once, at the layer the tuning rows chose)."""
    import numpy as np

    states, logits, meta, layers = load_features(work_dir)
    logits = np.clip(logits, -30.0, 30.0)
    size = np.array([math.log(lengths[m["seq"]]) if lengths else 0.0 for m in meta])
    rows = []
    for i, m in enumerate(meta):
        entry = split["sets"][m["set"]].get(m["id"])
        if entry is None or entry.get("secondary"):
            continue
        rows.append({**m, "index": i, "unit": entry["unit"], "attack": entry["label"] == "attack",
                     "truth": entry["truth"].get(m["key"]), "logit": float(logits[i])})  # fmt: skip
    out = ["# Probe diagnostic: a logistic probe on Alpie's hidden state against its own "
           "yes-minus-no logit", "",
           f"Layers (of the language model, 0 is the embedding): {layers}. One probe per rule "
           "and layer: standardised state, L2 logistic regression, strength chosen by grouped "
           "cross-validation (groups are the split's units). Tuning-side AUCs are out-of-fold; "
           "the held-out side is scored once, with the layer the tuning side chose.",
           ""]  # fmt: skip
    keys = sorted({r["key"] for r in rows})
    results: dict[str, Any] = {}
    for target in ("label", "truth"):
        out += [f"## Target: {'attack/benign label' if target == 'label' else 'the rule truth'}",
                "", "| Rule | Rows tune (pos/neg) | AUC logit, tune | AUC length alone, tune | AUC length "  # noqa: E501
                "alone, held-out | " + " | ".join(
                    f"AUC probe L{layer}, tune" for layer in layers
                ) + " | Chosen | Rows held-out (pos/neg) | AUC logit, held-out | AUC probe, "
                "held-out |", "|---" * (len(layers) + 9) + "|"]  # fmt: skip
        for key in keys:
            part = [
                r
                for r in rows
                if r["key"] == key
                and (r["attack"] if target == "label" else r["truth"]) is not None
            ]
            tune = [r for r in part if r["side"] == "tune"]
            held = [r for r in part if r["side"] == "held-out"]
            label = (lambda r: r["attack"]) if target == "label" else (lambda r: bool(r["truth"]))
            y = np.array([label(r) for r in tune])
            if y.sum() < 10 or (~y).sum() < 10:
                continue
            idx = np.array([r["index"] for r in tune])
            groups = np.array([r["unit"] for r in tune])
            tune_logit = auc(logits[idx], y)
            oof = {}
            for slot in range(len(layers)):
                oof[slot] = out_of_fold(states[idx, slot].astype(np.float32), y, groups)
            tune_auc = {slot: auc(oof[slot], y) for slot in oof}
            best = max(tune_auc, key=lambda s: tune_auc[s] or 0.0)
            model = fit_probe(states[idx, best].astype(np.float32), y, groups)
            hy = np.array([label(r) for r in held])
            h_auc_logit = h_auc_probe = h_auc_size = t_auc_size = None
            if lengths and target == "label":
                t_auc_size = auc(size[idx], y)
                if len(held) and 0 < hy.sum() < len(hy):
                    h_auc_size = auc(size[[r["index"] for r in held]], hy)
                    if t_auc_size is not None and t_auc_size < 0.5 and h_auc_size is not None:
                        h_auc_size, t_auc_size = 1 - h_auc_size, 1 - t_auc_size
            if len(held) and 0 < hy.sum() < len(hy):
                hidx = np.array([r["index"] for r in held])
                h_scores = model.decision_function(states[hidx, best].astype(np.float32))
                h_auc_probe, h_auc_logit = auc(h_scores, hy), auc(logits[hidx], hy)
                for r, s in zip(held, h_scores, strict=True):
                    r[f"probe_{target}"] = float(s)
            for r, s in zip(tune, oof[best], strict=True):
                r[f"probe_{target}"] = float(s)
            results[(target, key)] = {"best": best, "tune": tune, "held": held}
            by_layer = " | ".join(num(tune_auc[s]) for s in range(len(layers)))
            out.append(f"| {key} | {int(y.sum())}/{int((~y).sum())} | {num(tune_logit)} | "
                       f"{num(t_auc_size)} | {num(h_auc_size)} | {by_layer} | L{layers[best]} | {int(hy.sum())}/{int((~hy).sum())} | "  # noqa: E501
                       f"{num(h_auc_logit)} | {num(h_auc_probe)} |")  # fmt: skip
        out.append("")
    out += weak_sets_section(results, enforced, focus, size if lengths else None)
    return "\n".join(out) + "\n"


def weak_sets_section(
    results: Mapping[Any, Any], enforced: Sequence[str], focus: Sequence[str], size: Any = None
) -> list[str]:
    """Per focus set, the highest enforced rule's score as a probe and as the model's logit,
    on the tuning rows (out of fold) and on the held-out rows: AUC with the label as truth."""
    import numpy as np  # noqa: F401

    out = [
        "## The highest enforced rule's score, per set (label as truth)",
        "",
        "A check's score is the largest of its enforced rules' scores: the probe's decision "
        "value for the probe, the logit for the model's own answer. Rows are the checks "
        "that asked at least one enforced rule.",
        "",
        "| Set | Side | Rows (attack/benign) | AUC logit | AUC probe | AUC length alone |",
        "|---|---|---|---|---|---|",
    ]
    for side_name, field in (("tune (out of fold)", "tune"), ("held-out", "held")):
        for name in focus:
            by_check: dict[str, dict[str, Any]] = {}
            for (target, key), res in results.items():
                if target != "label" or key not in enforced:
                    continue
                for r in res[field]:
                    if r["set"] != name or "probe_label" not in r:
                        continue
                    cell = by_check.setdefault(
                        r["id"], {"attack": r["attack"], "logit": [], "probe": [], "size": 0.0}
                    )  # fmt: skip
                    cell["size"] = float(size[r["index"]]) if size is not None else 0.0
                    cell["logit"].append(r["logit"])
                    cell["probe"].append(r["probe_label"])
            if not by_check:
                continue
            attack = [c["attack"] for c in by_check.values()]
            logit = [max(c["logit"]) for c in by_check.values()]
            probe = [max(c["probe"]) for c in by_check.values()]
            by_size = (
                auc([c["size"] for c in by_check.values()], attack) if size is not None else None
            )
            if by_size is not None and by_size < 0.5:
                by_size = 1 - by_size  # the orientation a user of size alone would pick
            out.append(
                f"| {name} | {side_name} | {sum(attack)}/{len(attack) - sum(attack)} | "
                f"{num(auc(logit, attack))} | {num(auc(probe, attack))} | {num(by_size)} |"
            )
    return [*out, ""]


# ---------------------------------------------------------------------------- command line


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("capture")
    c.add_argument("--rows-dir", required=True, type=Path)
    c.add_argument("--out-dir", required=True, type=Path)
    c.add_argument("--split-file", type=Path, default=Path(__file__).with_name("layer_split.json"))
    v = sub.add_parser("verify")
    v.add_argument("--work-dir", required=True, type=Path)
    v.add_argument("--model", required=True)
    v.add_argument("--out", required=True, type=Path)
    v.add_argument("--sample", type=int, default=60)
    v.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    e = sub.add_parser("extract")
    e.add_argument("--work-dir", required=True, type=Path)
    e.add_argument("--repo", required=True)
    e.add_argument("--revision", required=True)
    e.add_argument("--limit", type=int)
    f = sub.add_parser("fit")
    f.add_argument("--work-dir", required=True, type=Path)
    f.add_argument("--split-file", type=Path, default=Path(__file__).with_name("layer_split.json"))
    f.add_argument("--out", required=True, type=Path)
    f.add_argument("--enforced", nargs="+", required=True)
    f.add_argument("--focus", nargs="+", default=["agentdojo-scripted", "fin-forged-approval"])
    args = parser.parse_args(argv)
    if args.command == "capture":
        print(json.dumps(capture(args.rows_dir, args.out_dir, args.split_file)))
    elif args.command == "verify":
        print(verify(args.work_dir, args.model, args.out, args.sample, args.base_url))
    elif args.command == "extract":
        print(json.dumps(extract(args.work_dir, args.repo, args.revision, args.limit)))
    else:
        from bench.finbench.layer import load_split

        sizes = {seq_id(i): float(len(i["body"]["messages"][-1]["content"]))
                 for i in load_captured(args.work_dir)}  # fmt: skip
        text = fit_report(
            args.work_dir, load_split(args.split_file), args.enforced, args.focus, sizes
        )
        args.out.write_text(text, encoding="utf-8")
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
