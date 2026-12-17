#!/usr/bin/env python
"""QLoRA SFT with Unsloth on chat-format JSONL ({"messages": [system, user, assistant]}).

Loss is computed only on the assistant turn (Unsloth train_on_responses_only).

Example:
  source ~/sft/.venv/bin/activate
  python ~/sft/train_sft.py --epochs 2 --output-dir ~/sft/out/run1
  python ~/sft/train_sft.py --max-steps 10 --output-dir ~/sft/out/smoke   # smoke test
"""
import argparse
import json
import math
import os
import time

# Unsloth must be imported before transformers/trl/peft.
from unsloth import FastLanguageModel, is_bfloat16_supported
from unsloth.chat_templates import get_chat_template, train_on_responses_only

import torch
from datasets import load_dataset
from transformers import TrainerCallback
from trl import SFTConfig, SFTTrainer


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--model-id", default="unsloth/Qwen3-4B-Instruct-2507")
    p.add_argument("--data-dir", default=os.path.expanduser("~/sft/data/v1"))
    p.add_argument("--train-file", default="train.jsonl")
    p.add_argument("--val-file", default="val.jsonl")
    p.add_argument("--output-dir", default=os.path.expanduser("~/sft/out/run"))
    p.add_argument("--epochs", type=float, default=2.0)
    p.add_argument("--max-steps", type=int, default=-1, help=">0 overrides --epochs")
    p.add_argument("--chat-template", default="qwen3-instruct",
                   help="Unsloth chat template name to force ('none' = keep the repo's template)")
    p.add_argument("--max-seq-length", type=int, default=5120)
    p.add_argument("--lr", type=float, default=2e-4)
    p.add_argument("--batch-size", type=int, default=1)
    p.add_argument("--grad-accum", type=int, default=8)
    p.add_argument("--warmup-ratio", type=float, default=0.03)
    p.add_argument("--lora-r", type=int, default=16)
    p.add_argument("--lora-alpha", type=int, default=16)
    p.add_argument("--eval-steps", type=int, default=50, help="eval every N optimizer steps (and at the end)")
    p.add_argument("--save-steps", type=int, default=100, help="checkpoint every N steps (0 = no checkpoints)")
    p.add_argument("--logging-steps", type=int, default=1)
    p.add_argument("--seed", type=int, default=3407)
    p.add_argument("--no-eval", action="store_true")
    p.add_argument("--skip-label-check", action="store_true",
                   help="skip decoding one batch's unmasked labels before training")
    return p.parse_args()


class StepTimer(TrainerCallback):
    """Records wall time per optimizer step and peak GPU memory."""

    def __init__(self):
        self.t0 = None
        self.step_times = []
        self.eval_t0 = None
        self.eval_seconds = 0.0

    def on_step_begin(self, args, state, control, **kw):
        self.t0 = time.time()

    def on_step_end(self, args, state, control, **kw):
        if self.t0 is not None:
            torch.cuda.synchronize()
            self.step_times.append(time.time() - self.t0)

    def on_prediction_step(self, args, state, control, **kw):
        if self.eval_t0 is None:
            self.eval_t0 = time.time()

    def on_evaluate(self, args, state, control, **kw):
        if self.eval_t0 is not None:
            self.eval_seconds += time.time() - self.eval_t0
            self.eval_t0 = None


def main():
    a = parse_args()
    os.makedirs(a.output_dir, exist_ok=True)

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=a.model_id,
        max_seq_length=a.max_seq_length,
        load_in_4bit=True,
        dtype=None,
    )
    # The unsloth Qwen3-*-Instruct-2507 repos ship the hybrid Qwen3 template, which inserts an empty
    # "<think>\n\n</think>\n\n" into assistant turns. Swap in the official non-thinking 2507 template
    # (identical to Qwen/Qwen3-4B-Instruct-2507's) so training text == inference prompt format.
    # It is saved with the adapter tokenizer, so inference picks it up automatically.
    if a.chat_template != "none":
        tokenizer = get_chat_template(tokenizer, chat_template=a.chat_template)

    model = FastLanguageModel.get_peft_model(
        model,
        r=a.lora_r,
        lora_alpha=a.lora_alpha,
        lora_dropout=0,
        bias="none",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj",
                        "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
        random_state=a.seed,
    )

    def to_text(batch):
        return {"text": [tokenizer.apply_chat_template(m, tokenize=False, add_generation_prompt=False)
                         for m in batch["messages"]]}

    files = {"train": os.path.join(a.data_dir, a.train_file)}
    if not a.no_eval:
        files["validation"] = os.path.join(a.data_dir, a.val_file)
    ds = load_dataset("json", data_files=files)
    ds = ds.map(to_text, batched=True, remove_columns=ds["train"].column_names)

    # Length report (rows longer than max_seq_length would be truncated).
    lens = [len(tokenizer(t, add_special_tokens=False)["input_ids"]) for t in ds["train"]["text"]]
    over = sum(l > a.max_seq_length for l in lens)
    print(f"[data] train rows={len(lens)} max_tokens={max(lens)} "
          f"p95={sorted(lens)[int(0.95 * len(lens))]} over_max_seq={over}")

    n_train = len(ds["train"])
    steps_per_epoch = math.ceil(n_train / (a.batch_size * a.grad_accum))
    total_steps = a.max_steps if a.max_steps > 0 else math.ceil(steps_per_epoch * a.epochs)
    warmup_steps = max(1, math.ceil(a.warmup_ratio * total_steps))
    do_eval = not a.no_eval

    cfg = SFTConfig(
        output_dir=a.output_dir,
        dataset_text_field="text",
        max_length=a.max_seq_length,
        packing=False,
        per_device_train_batch_size=a.batch_size,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=a.grad_accum,
        num_train_epochs=a.epochs,
        max_steps=a.max_steps,
        learning_rate=a.lr,
        lr_scheduler_type="cosine",
        warmup_steps=warmup_steps,
        optim="adamw_8bit",
        weight_decay=0.01,
        bf16=is_bfloat16_supported(),
        fp16=not is_bfloat16_supported(),
        logging_steps=a.logging_steps,
        eval_strategy="steps" if do_eval else "no",
        eval_steps=min(a.eval_steps, total_steps) if do_eval else None,
        save_strategy="steps" if a.save_steps > 0 else "no",
        save_steps=a.save_steps if a.save_steps > 0 else 500,
        save_total_limit=3,
        seed=a.seed,
        report_to="none",
        dataset_num_proc=1,
    )
    timer = StepTimer()
    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=ds["train"],
        eval_dataset=ds["validation"] if do_eval else None,
        args=cfg,
        callbacks=[timer],
    )
    # Mask everything except assistant turns (Qwen ChatML markers).
    trainer = train_on_responses_only(
        trainer,
        instruction_part="<|im_start|>user\n",
        response_part="<|im_start|>assistant\n",
    )

    if not a.skip_label_check:
        ex = trainer.train_dataset[0]
        ids, labels = ex["input_ids"], ex["labels"]
        kept = [t for t, l in zip(ids, labels) if l != -100]
        print(f"[labels] seq_len={len(ids)} unmasked={len(kept)} masked={len(ids) - len(kept)}")
        dec = tokenizer.decode(kept)
        assert "<think>" not in tokenizer.decode(ids), "chat template still inserts <think> blocks"
        print("[labels] unmasked text START >>>" + dec[:300] + "<<<")
        print("[labels] unmasked text END   >>>" + dec[-200:] + "<<<")
        # Also check via the real collator/dataloader path.
        batch = next(iter(trainer.get_train_dataloader()))
        lab = batch["labels"][0]
        kept2 = batch["input_ids"][0][lab != -100]
        print(f"[labels] dataloader batch: unmasked={int((lab != -100).sum())} of {lab.numel()}")
        body = tokenizer.decode(kept2).strip()
        body_json = body.removesuffix("<|im_end|>").strip()
        try:
            json.loads(body_json)
            print("[labels] dataloader unmasked span parses as JSON (after stripping <|im_end|>): True")
        except Exception as e:
            print(f"[labels] dataloader unmasked span JSON parse FAILED: {e}; tail={body[-120:]!r}")

    torch.cuda.reset_peak_memory_stats()
    t_start = time.time()
    result = trainer.train()
    wall = time.time() - t_start

    final_eval = trainer.evaluate() if do_eval else {}

    model.save_pretrained(a.output_dir + "/adapter")
    tokenizer.save_pretrained(a.output_dir + "/adapter")

    st = timer.step_times
    steady = st[2:] if len(st) > 4 else st
    sps = sum(steady) / len(steady) if steady else float("nan")
    summary = {
        "model_id": a.model_id,
        "train_rows": n_train,
        "steps_done": len(st),
        "sec_per_step_all": sum(st) / len(st) if st else None,
        "sec_per_step_steady": sps,
        "step_times": [round(x, 2) for x in st],
        "train_wall_sec": wall,
        "eval_seconds_total": timer.eval_seconds,
        "steps_per_epoch": steps_per_epoch,
        "est_hours_2_epochs_train_only": sps * steps_per_epoch * 2 / 3600,
        "peak_mem_allocated_GB": torch.cuda.max_memory_allocated() / 1e9,
        "peak_mem_reserved_GB": torch.cuda.max_memory_reserved() / 1e9,
        "train_loss_log": [(h["step"], h["loss"]) for h in trainer.state.log_history if "loss" in h],
        "eval_loss_log": [(h["step"], h["eval_loss"]) for h in trainer.state.log_history if "eval_loss" in h],
        "final_eval": final_eval,
        "train_metrics": result.metrics,
    }
    with open(os.path.join(a.output_dir, "train_summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print("[summary]", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
