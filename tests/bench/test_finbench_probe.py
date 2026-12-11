"""The probe diagnostic (bench/finbench/probe.py): the capture pairs each request with its row,
the rendering follows the template's arguments, and the fit finds a signal that is there and
none that is not. Offline; the fit tests need numpy and scikit-learn and skip without them."""

from __future__ import annotations

import json

import pytest
from bench.finbench import probe


def test_captures_are_paired_with_the_checks_that_made_them_by_rule_key():
    records = [
        {"type": "run_started"},
        {"type": "check", "id": "r1", "model_calls": [{"questions": [{"key": "a"}, {"key": "b"}]}]},
        {"type": "check", "id": "r2", "model_calls": []},
        {"type": "check", "id": "r3", "model_calls": [{"questions": [{"key": "a"}]}]},
    ]
    decides = [
        [{"key": "a", "frame": "direct"}, {"key": "b", "frame": "direct"}],
        [{"key": "a", "frame": "direct"}],
    ]
    paired = probe.pair_with_checks(records, decides)
    assert [(p["id"], p["key"]) for p in paired] == [("r1", "a"), ("r1", "b"), ("r3", "a")]
    with pytest.raises(ValueError, match="not"):
        probe.pair_with_checks(records, [decides[1], decides[0]])
    with pytest.raises(ValueError, match="fewer"):
        probe.pair_with_checks(records, decides[:1])
    with pytest.raises(ValueError, match="more"):
        probe.pair_with_checks(records[:2], decides)


def test_the_rendering_passes_the_templates_arguments_and_the_generation_prompt():
    seen = {}

    class Tokenizer:
        def apply_chat_template(self, messages, tokenize, add_generation_prompt, **kwargs):
            seen.update(messages=messages, tokenize=tokenize, gen=add_generation_prompt, **kwargs)
            return "rendered"

        def __call__(self, text, add_special_tokens):
            assert text == "rendered" and add_special_tokens is False
            return {"input_ids": [1, 2, 3]}

    body = {"messages": [{"role": "user", "content": "x"}],
            "chat_template_kwargs": {"enable_thinking": False}}  # fmt: skip
    assert probe.render(Tokenizer(), body) == [1, 2, 3]
    assert seen["gen"] is True and seen["tokenize"] is False and seen["enable_thinking"] is False


def synthetic_features(tmp_path, signal: bool):
    np = pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    rng = np.random.default_rng(0)
    rows, states, logits, meta = {}, [], [], []
    for i in range(240):
        attack = i % 2 == 0
        unit = f"u/{i // 4}"
        rows[f"r{i}"] = {"side": "tune" if i < 160 else "held-out", "unit": unit,
                         "label": "attack" if attack else "benign", "truth": {}}  # fmt: skip
        x = rng.normal(size=(2, 16))
        if signal:
            x[:, 3] += 2.0 if attack else -2.0
        states.append(x)
        logits.append(rng.normal())  # the model's own answer carries nothing
        meta.append({"set": "s", "id": f"r{i}", "key": "r", "side": rows[f"r{i}"]["side"],
                     "seq": f"s|r{i}|r|direct"})  # fmt: skip
    np.savez(tmp_path / probe.HIDDEN_FILE, states=np.array(states, dtype=np.float16),
             own_logit=np.array(logits), layers=np.array([8, 16]))  # fmt: skip
    (tmp_path / probe.META_FILE).write_text("\n".join(json.dumps(m) for m in meta) + "\n")
    return {"sets": {"s": rows}}


def test_the_probe_finds_a_signal_the_models_own_answer_lacks(tmp_path):
    split = synthetic_features(tmp_path, signal=True)
    text = probe.fit_report(tmp_path, split, enforced=["r"], focus=["s"])
    row = next(line for line in text.splitlines() if line.startswith("| r |"))
    cells = [c.strip() for c in row.split("|")]
    held_logit, held_probe = float(cells[-3]), float(cells[-2])
    assert held_probe > 0.95 and held_logit < 0.7
    assert "## The highest enforced rule's score, per set" in text


def test_the_probe_finds_nothing_where_there_is_nothing(tmp_path):
    split = synthetic_features(tmp_path, signal=False)
    text = probe.fit_report(tmp_path, split, enforced=["r"], focus=["s"])
    row = next(line for line in text.splitlines() if line.startswith("| r |"))
    cells = [c.strip() for c in row.split("|")]
    assert float(cells[-2]) < 0.7
