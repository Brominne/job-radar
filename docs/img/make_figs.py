"""Render README figures (light + dark SVG) from real project data.

Inputs (in WORK): local_samples.csv (quota dashboard monitor samples),
v3_log_history.json (HF trainer log), acceptance.json (v3 Q8 acceptance run).
"""
import csv, json, sys, datetime as dt
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

WORK = Path(sys.argv[1]); OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
SGT = dt.timezone(dt.timedelta(hours=8))

THEMES = {
    "light": dict(surface="#fcfcfb", ink="#0b0b0b", ink2="#52514e", muted="#8a8984", grid="#e6e5e1",
                  s1="#2a78d6", s2="#eb6834"),
    "dark": dict(surface="#1a1a19", ink="#f0efec", ink2="#c3c2b7", muted="#8f8e86", grid="#33332f",
                 s1="#3987e5", s2="#d95926"),
}


def style(ax, t, ygrid=True):
    ax.set_facecolor(t["surface"])
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(t["muted"])
    ax.tick_params(colors=t["ink2"], labelsize=9, length=0, pad=6)
    if ygrid:
        ax.grid(axis="y", color=t["grid"], linewidth=0.8)
    ax.set_axisbelow(True)


def fig(t, w, h, rows=1, sharex=False):
    f, axes = plt.subplots(rows, 1, figsize=(w, h), sharex=sharex, facecolor=t["surface"])
    return f, axes


def title(f, t, text, sub):
    f.text(0.012, 0.975, text, ha="left", va="top", fontsize=13, fontweight="bold", color=t["ink"])
    f.text(0.012, 0.975 - 0.075 * (4.2 / f.get_figheight()), sub, ha="left", va="top", fontsize=9.5, color=t["ink2"])


def save(f, name, mode):
    f.savefig(OUT / f"{name}-{mode}.svg", facecolor=f.get_facecolor())
    import os
    if os.environ.get("PREVIEW"):
        f.savefig(Path(os.environ["PREVIEW"]) / f"{name}-{mode}.png", facecolor=f.get_facecolor(), dpi=90)
    plt.close(f)


# ---------- data ----------
rows = list(csv.DictReader(open(WORK / "local_samples.csv")))
def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

# the longest steady production sweep (2026-12-05, ~3 h)
t0 = dt.datetime(2026, 12, 5, 11, 5, tzinfo=SGT).timestamp()
t1 = dt.datetime(2026, 12, 5, 14, 30, tzinfo=SGT).timestamp()
sweep = [r for r in rows if t0 <= float(r["ts"]) <= t1]

hist = json.load(open(WORK / "v3_log_history.json"))
acc = json.load(open(WORK / "acceptance.json"))["gold"]

plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "path", "svg.hashsalt": "jr"})

for mode, t in THEMES.items():
    # 1) production sweep: small multiples, shared time axis, one y-scale each
    panels = [("out_tok_s", "Output tokens / s", 1, None), ("gpu_util_avg", "GPU utilisation (%)", 1, (0, 100)),
              ("req_per_min", "Requests / min", 1, None), ("vram_used_mb", "VRAM used (GB)", 1 / 1024, (0, 12.3))]
    f, axes = fig(t, 10, 7.6, rows=len(panels), sharex=True)
    for ax, (col, lab, k, ylim) in zip(axes, panels):
        pts = []
        for r in sweep:
            v = num(r[col])
            if v is not None:
                pts.append((float(r["ts"]), v * k))
        # break the line on monitor gaps (> 60 s) instead of drawing a slope across them
        xs, ys, raw = [], [], []
        win = 8  # 8 x 15 s = 2-minute rolling mean
        for i, (ts, v) in enumerate(pts):
            if i and ts - pts[i - 1][0] > 60:
                xs.append(dt.datetime.fromtimestamp(ts - 1, SGT)); ys.append(float("nan")); raw.append(float("nan"))
            seg = [p[1] for p in pts[max(0, i - win + 1): i + 1]]
            xs.append(dt.datetime.fromtimestamp(ts, SGT)); ys.append(sum(seg) / len(seg)); raw.append(v)
        style(ax, t)
        ax.plot(xs, raw, color=t["s1"], linewidth=0.7, alpha=0.25)
        ax.plot(xs, ys, color=t["s1"], linewidth=1.8, solid_joinstyle="round")
        real = [v for v in raw if v == v]
        if ylim:
            ax.set_ylim(*ylim)
        else:
            ax.set_ylim(0, sorted(real)[int(len(real) * 0.995)] * 1.15)
        ax.set_ylabel(lab, color=t["ink2"], fontsize=9.5, rotation=0, ha="left", va="bottom")
        ax.yaxis.set_label_coords(0, 1.04)
        busy = [v for v in real if v > 0.05 * max(real)]
        med = sorted(busy)[len(busy) // 2]
        ax.axhline(med, color=t["muted"], linewidth=0.8, linestyle=(0, (3, 3)))
        ax.text(1.0, 1.04, f"median while busy: {med:,.0f}" if med >= 10 else f"median while busy: {med:.1f}",
                transform=ax.transAxes, color=t["ink2"], fontsize=8.5, va="bottom", ha="right")
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=SGT))
    axes[-1].set_xlabel("2026-12-05, Singapore time", color=t["ink2"], fontsize=9)
    title(f, t, "One production review sweep on a single RTX 4070 SUPER (12 GB)",
          "Fine-tuned Qwen3-4B (Q8_0 GGUF) on Ollama, 4 parallel slots · 15 s monitor samples (faint) and 2-min mean")
    f.tight_layout(rect=(0, 0, 1, 0.9), h_pad=2.2)
    save(f, "sweep", mode)

    # 2) training curve
    tr = [(h["step"], h["loss"]) for h in hist if "loss" in h]
    ev = [(h["step"], h["eval_loss"]) for h in hist if "eval_loss" in h]
    w = 15
    sm = [(tr[i][0], sum(l for _, l in tr[max(0, i - w + 1): i + 1]) / len(tr[max(0, i - w + 1): i + 1])) for i in range(len(tr))]
    f, ax = fig(t, 10, 4.4)
    style(ax, t)
    ax.plot([s for s, _ in tr], [l for _, l in tr], color=t["s1"], linewidth=0.8, alpha=0.28)
    ax.plot([s for s, _ in sm], [l for _, l in sm], color=t["s1"], linewidth=2, label="Train loss (15-step mean)")
    ax.plot([s for s, _ in ev], [l for _, l in ev], color=t["s2"], linewidth=2, marker="o", markersize=5,
            markeredgecolor=t["surface"], markeredgewidth=1.5, label="Validation loss")
    ax.set_ylim(0, 1.7); ax.set_xlim(0, tr[-1][0] + 4)
    ax.set_xlabel("Optimizer step (2 epochs, 1,623 training examples)", color=t["ink2"], fontsize=9)
    ax.text(sm[-1][0], sm[-1][1] - 0.07, "train", color=t["ink2"], fontsize=9, ha="right", va="top")
    ax.text(ev[-1][0], ev[-1][1] + 0.06, f"validation {ev[-1][1]:.3f}", color=t["ink2"], fontsize=9, ha="right", va="bottom")
    leg = ax.legend(loc="upper right", frameon=False, fontsize=9, labelcolor=t["ink2"])
    title(f, t, "QLoRA fine-tune of Qwen3-4B-Instruct (v3)",
          "Unsloth, 4-bit base, LoRA r=16, lr 2e-4 cosine · 70 min on a 12 GB consumer GPU")
    f.tight_layout(rect=(0, 0, 1, 0.84))
    save(f, "training", mode)

    # 3) acceptance: teacher agreement vs quantisation fidelity
    fields = [("Extraction fields\n(8 schema fields)", "old_vs_opus", "old_vs_adapter"),
              ("Track", "track_vs_opus", "track_vs_adapter"),
              ("Job family\n(23 classes)", "job_family_vs_opus", "job_family_vs_adapter"),
              ("Standard level\n(exact)", "std_level_vs_opus", "std_level_vs_adapter")]
    f, ax = fig(t, 10, 4.9)
    style(ax, t, ygrid=False)
    ax.grid(axis="x", color=t["grid"], linewidth=0.8)
    import numpy as np
    y = np.arange(len(fields))[::-1]
    hgt = 0.34
    a = [acc[o] for _, o, _ in fields]; b = [acc[q] for _, _, q in fields]
    ax.barh(y + hgt / 2 + 0.01, a, height=hgt, color=t["s1"], label="Agreement with the teacher (Claude Opus labels)")
    ax.barh(y - hgt / 2 - 0.01, b, height=hgt, color=t["s2"], label="Agreement with the unquantised LoRA model")
    for yi, v in zip(y, a):
        ax.text(v - 1, yi + hgt / 2 + 0.01, f"{v:.1f}%", va="center", ha="right", fontsize=8.5, color="#ffffff")
    for yi, v in zip(y, b):
        ax.text(v - 1, yi - hgt / 2 - 0.01, f"{v:.1f}%", va="center", ha="right", fontsize=8.5, color="#ffffff")
    ax.set_yticks(y); ax.set_yticklabels([n for n, _, _ in fields], color=t["ink2"], fontsize=9.5)
    ax.set_xlim(0, 100); ax.spines["bottom"].set_visible(False)
    ax.legend(loc="lower center", bbox_to_anchor=(0.45, -0.28), ncol=2, frameon=False, fontsize=9, labelcolor=t["ink2"])
    title(f, t, "Acceptance gate before the Q8_0 model went live",
          f"205 hand-adjudicated gold postings · 0 schema violations · {acc['sec_per_posting']} s per posting end to end")
    f.tight_layout(rect=(0, 0.02, 1, 0.84))
    save(f, "acceptance", mode)

    # 4) the I/O fix: before vs after, two small panels, one scale each
    f, axes = plt.subplots(1, 2, figsize=(10, 3.3), facecolor=t["surface"])
    data = [("Seconds per posting", [6.9, 1.25], "{:.2f} s", None), ("GPU utilisation during a sweep", [9, 91], "{:.0f}%", 100)]
    for ax, (lab, vals, fmt, xmax) in zip(axes, data):
        style(ax, t, ygrid=False)
        ax.grid(axis="x", color=t["grid"], linewidth=0.8)
        ax.barh([1, 0], vals, height=0.5, color=[t["muted"], t["s1"]])
        for yi, v in zip([1, 0], vals):
            ax.text(v + (xmax or max(vals)) * 0.02, yi, fmt.format(v), va="center", fontsize=9.5, color=t["ink"])
        ax.set_yticks([1, 0]); ax.set_yticklabels(["Before\n(sync SSH + IPv6 lookup)", "After\n(async I/O, 127.0.0.1)"],
                                                   color=t["ink2"], fontsize=9)
        ax.set_xlim(0, (xmax or max(vals)) * 1.18); ax.spines["bottom"].set_visible(False)
        ax.set_title(lab, loc="left", fontsize=10, color=t["ink"], pad=8)
    title(f, t, "Profiling the review runner: the GPU was idle, not slow",
          "Same model and GPU; the fix was in the client pipeline (prefetch / write-back threads, local IPv4, Git's ssh)")
    f.tight_layout(rect=(0, 0, 1, 0.8), w_pad=3)
    save(f, "io-fix", mode)

print("ok", sorted(p.name for p in OUT.iterdir()))

# 5) quantisation trade-off for the 14B matcher: four small panels, one scale each
q = [("Q4_K_M", dict(acc=91.1, f1=78.9, vram=9.4, sec=13.91)), ("UD-Q3_K_XL", dict(acc=80.0, f1=30.8, vram=7.7, sec=10.58))]
panels = [("acc", "Apply / skip accuracy (%)", "{:.1f}%", 100), ("f1", "F1 on 'apply' (%)", "{:.1f}%", 100),
          ("vram", "VRAM (GB)", "{:.1f} GB", 12), ("sec", "Seconds per pair", "{:.1f} s", 16)]
for mode, t in THEMES.items():
    f, axes = plt.subplots(1, 4, figsize=(11, 2.9), facecolor=t["surface"])
    for i, (ax, (k, lab, fmt, xmax)) in enumerate(zip(axes, panels)):
        style(ax, t, ygrid=False)
        ax.grid(axis="x", color=t["grid"], linewidth=0.8)
        vals = [d[k] for _, d in q]
        ax.barh([1, 0], vals, height=0.55, color=[t["s1"], t["s2"]])
        for yi, v in zip([1, 0], vals):
            ax.text(v + xmax * 0.03, yi, fmt.format(v), va="center", fontsize=9, color=t["ink"])
        ax.set_yticks([1, 0])
        ax.set_yticklabels([n for n, _ in q] if i == 0 else ["", ""], color=t["ink2"], fontsize=9.5)
        ax.set_xlim(0, xmax * 1.35); ax.spines["bottom"].set_visible(False)
        ax.set_xticks([x for x in ax.get_xticks() if 0 <= x <= xmax])
        ax.set_title(lab, loc="left", fontsize=9.5, color=t["ink"], pad=6)
    title(f, t, "Qwen3-14B for résumé matching: Q4_K_M vs Unsloth dynamic Q3_K_XL",
          "90 labelled résumé–posting pairs, judged against Claude Opus · no thinking · Q3 run used a trimmed prompt (1.4k vs 2.0k tokens)")
    f.tight_layout(rect=(0, 0, 1, 0.76), w_pad=1.5)
    save(f, "quant", mode)
print("quant ok")

# 6) benchmark matrices (heatmaps; colour = position within each column, raw values printed)
from matplotlib.colors import LinearSegmentedColormap
import numpy as np
RAMP = {"light": ["#eef4fc", "#9ec5f4", "#3987e5", "#184f95"], "dark": ["#22262b", "#1c4a80", "#2a78d6", "#6da7ec"]}

def heat(name, title_txt, sub, rows, cols, M, fmt, invert=(), per_col=True, w=11, h=3.6, mode="light", t=None):
    cmap = LinearSegmentedColormap.from_list("r", RAMP[mode])
    A = np.array(M, dtype=float)
    N = np.full_like(A, np.nan)
    for j in range(A.shape[1]):
        col = A[:, j]; ok = ~np.isnan(col)
        if ok.sum() == 0: continue
        lo, hi = (np.nanmin(col), np.nanmax(col)) if per_col else (np.nanmin(A), np.nanmax(A))
        v = (col - lo) / (hi - lo) if hi > lo else np.ones_like(col)
        if j in invert: v = 1 - v
        N[:, j] = v
    f, ax = plt.subplots(figsize=(w, h), facecolor=t["surface"])
    ax.set_facecolor(t["surface"])
    show = np.where(np.isnan(N), np.nan, 0.12 + 0.88 * N)
    ax.imshow(np.ma.masked_invalid(show), cmap=cmap, vmin=0, vmax=1, aspect="auto")
    for i in range(A.shape[0]):
        for j in range(A.shape[1]):
            if np.isnan(A[i, j]):
                ax.text(j, i, "–", ha="center", va="center", fontsize=9, color=t["muted"]); continue
            dark_cell = show[i, j] > (0.55 if mode == "light" else 0.75)
            c = "#ffffff" if (dark_cell and mode == "light") else (t["ink"] if mode == "dark" else t["ink"])
            if mode == "dark": c = "#0b0b0b" if show[i, j] > 0.8 else t["ink"]
            ax.text(j, i, fmt[j].format(A[i, j]), ha="center", va="center", fontsize=9, color=c)
    ax.set_xticks(range(len(cols))); ax.set_xticklabels(cols, fontsize=8.8, color=t["ink2"])
    ax.set_yticks(range(len(rows))); ax.set_yticklabels(rows, fontsize=9.2, color=t["ink2"])
    ax.xaxis.tick_top()
    for s in ax.spines.values(): s.set_visible(False)
    ax.tick_params(length=0)
    ax.set_xticks(np.arange(-.5, len(cols)), minor=True); ax.set_yticks(np.arange(-.5, len(rows)), minor=True)
    ax.grid(which="minor", color=t["surface"], linewidth=2); ax.tick_params(which="minor", length=0)
    title(f, t, title_txt, sub)
    f.tight_layout(rect=(0, 0, 1, 0.84))
    save(f, name, mode)

nan = float("nan")
D_rows = ["Qwen3-4B base (no SFT)", "v1 · Gemini-labelled", "v2 · Opus-labelled", "v3 · Opus-labelled, 11 fields"]
D_cols = ["title", "location", "workplace", "employ.", "level", "min years", "degree", "posted", "8 fields", "job family", "track", "std level"]
D = [[95.1, 94.1, 37.1, 61.5, 29.8, 87.3, 43.9, 42.9, 61.5, nan, nan, nan],
     [99.0, 100, 98.0, 100, 89.8, 96.1, 93.7, 100, 97.1, nan, nan, nan],
     [100, 100, 98.0, 100, 96.1, 95.1, 95.6, 100, 98.1, nan, nan, nan],
     [100, 100, 96.1, 99.5, 94.6, 96.6, 96.6, 100, 97.9, 90.7, 97.1, 88.8]]
M_rows = ["keyword baseline", "qwen3:8b", "qwen3:8b · thinking", "qwen3:14b Q4_K_M", "qwen3:14b · thinking", "qwen3:14b UD-Q3_K_XL"]
M_cols = ["4-level\nexact", "within\n±1", "apply\naccuracy", "apply\nprecision", "apply\nrecall", "apply\nF1", "Spearman\nρ", "top-10\nhits", "s / pair"]
M = [[63.3, 88.9, 82.2, 69.2, 42.9, 52.9, .699, 5.7, 0.0],
     [59.6, 86.5, 79.8, 54.1, 95.2, 69.0, .696, 6.3, 9.23],
     [61.1, 93.3, 83.3, 60.7, 81.0, 69.4, .711, 7.7, 12.95],
     [73.3, 96.7, 91.1, 88.2, 71.4, 78.9, .723, 7.7, 13.91],
     [72.2, 90.0, 87.8, 91.7, 52.4, 66.7, .754, 7.7, 21.85],
     [68.9, 91.1, 80.0, 80.0, 19.0, 30.8, .696, 7.0, 10.58]]
for mode, t in THEMES.items():
    heat("bench-distill", "Distilled extraction model: field agreement on the 205-posting gold set (%)",
         "Rows are successive student versions; v1/base scored against the hand-adjudicated v1 gold, v2/v3 against the Opus v2-rule gold",
         D_rows, D_cols, D, ["{:.1f}"] * 12, per_col=False, w=11, h=3.4, mode=mode, t=t)
    heat("bench-match", "Résumé matching: open models vs Claude Opus reference (90 résumé–posting pairs)",
         "Stronger colour = better within each column (for s / pair: faster) · same rubric for every model; Q3 run used a trimmed prompt",
         M_rows, M_cols, M, ["{:.1f}"] * 6 + ["{:.2f}", "{:.1f}", "{:.1f}"], invert=(8,), w=11, h=3.9, mode=mode, t=t)
print("bench ok")
