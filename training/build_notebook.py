"""Builds fall_train.ipynb with the project modules embedded.

Run:  python build_notebook.py
The notebook writes fall_features.py, fall_model.py, fall_detector.py and
fall_training.py into the Colab runtime, so the repo files stay the single
source of truth. Rebuild after editing any of them.
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "server")

MODULES = [
    (os.path.join(SERVER, "fall_features.py"), "fall_features.py"),
    (os.path.join(SERVER, "fall_model.py"), "fall_model.py"),
    (os.path.join(SERVER, "fall_detector.py"), "fall_detector.py"),
    (os.path.join(HERE, "fall_training.py"), "fall_training.py"),
]


def md(text):
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip("\n").splitlines(True)}


def code(text):
    return {
        "cell_type": "code",
        "metadata": {},
        "execution_count": None,
        "outputs": [],
        "source": text.strip("\n").splitlines(True),
    }


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().rstrip("\n")


cells = [
    md(
        """
# Fall classifier on pose sequences (GMDCSA-24)

Pipeline: video -> YOLOv8n-pose keypoints (same model as the server) -> 2 s windows ->
small LSTM -> compared with the rule-based detector the server uses today.

**Before running:** Runtime > Change runtime type > **T4 GPU**. Then Runtime > Run all.
Output: `fall_lstm.pt` (downloaded at the end).

**Read the numbers with care.** GMDCSA-24 has only 4 people, one laptop webcam and ~160
short clips. Results show the pipeline works and give a first comparison; they do **not**
promise accuracy in your home. Dataset license: see the repo (MIT per the OmniFall table;
check it yourself before commercial use).
"""
    ),
    code("!nvidia-smi | head -n 5\n!pip -q install ultralytics"),
    md("## 1. Project modules (written into this runtime)"),
]

for src, name in MODULES:
    cells.append(code(f"%%writefile {name}\n{read(src)}"))

cells += [
    md("## 2. Download GMDCSA-24 and read the labels"),
    code(
        """
!git clone -q --depth 1 https://github.com/ekramalam/GMDCSA24-A-Dataset-for-Human-Fall-Detection-in-Videos.git gmdcsa
!du -sh gmdcsa
!ls gmdcsa
"""
    ),
    code(
        """
import collections
import fall_training as ft

items = ft.load_manifest('gmdcsa')
print(len(items), 'videos')
print(collections.Counter((i.subject, i.kind) for i in items))
names = collections.Counter(iv.name for i in items for iv in i.intervals)
print('interval names:', names.most_common())
bad = [i.key for i in items if i.kind == 'Fall' and i.onset is None]
print('Fall videos WITHOUT a fall interval (check these):', bad)
"""
    ),
    md(
        """
If `interval names` shows spellings of "fall" that do not start with `fall` (e.g. `Fell`),
or the list above is not empty, fix `VideoItem.onset` in `fall_training.py` before going on.
"""
    ),
    md("## 3. Extract keypoints (a few minutes on a T4)"),
    code(
        """
import pickle
from tqdm.auto import tqdm
from ultralytics import YOLO

pose = YOLO('yolov8n-pose.pt')
tracks = {}
for it in tqdm(items):
    tracks[it.key] = ft.extract_track(pose, it.path)
with open('tracks.pkl', 'wb') as f:
    pickle.dump(tracks, f)

rate = [len(t['ts']) / max(t['duration'] * 30, 1) for t in tracks.values()]
print('mean fraction of frames with a person:', sum(rate) / len(rate))
print('videos with no person at all:', [k for k, t in tracks.items() if len(t['ts']) == 0])
"""
    ),
    md(
        """
Optional: keep `tracks.pkl` for next time (skips this step):
`from google.colab import drive; drive.mount('/content/drive')` then copy the file to Drive.
"""
    ),
    md("## 4. Windows and labels"),
    code(
        """
import numpy as np

data = ft.build_dataset(items, tracks)
data_flip = ft.build_dataset(items, tracks, flip=True)  # mirrored copy for augmentation
assert np.array_equal(data['y'], data_flip['y'])
print('windows:', len(data['y']), '| fall windows:', int(data['y'].sum()))
for s in sorted(set(data['subject'])):
    m = data['subject'] == s
    print(s, 'windows', int(m.sum()), 'fall windows', int(data['y'][m].sum()))
"""
    ),
    md(
        """
## 5. Leave-one-subject-out training
Each person is held out once and predicted by a model that never saw them. This is the
honest number; a random split would look much better and mean much less.
"""
    ),
    code(
        """
import torch

dev = 'cuda' if torch.cuda.is_available() else 'cpu'
oof = np.zeros(len(data['y']), dtype=np.float32)
for s in sorted(set(data['subject'])):
    te = data['subject'] == s
    tr = ~te
    X = np.concatenate([data['X'][tr], data_flip['X'][tr]])
    y = np.concatenate([data['y'][tr], data['y'][tr]])
    model = ft.train_model(X, y, epochs=25, device=dev)
    oof[te] = ft.predict_proba(model, data['X'][te])
    sub = {k: v[te] for k, v in data.items()}
    stats = ft.evaluate_probs([i for i in items if i.subject == s], tracks, sub, oof[te], 0.5)
    print(s, '@0.5 ->', stats.summary())
"""
    ),
    md(
        """
## 6. Threshold and comparison with today's rules
`false alarms/h` is measured on only a few minutes of non-fall video, so one extra alarm moves
it a lot. Treat it as a rough indicator.
"""
    ),
    code(
        """
print('threshold sweep (all held-out predictions):')
for thr in [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95]:
    print(f'  {thr:.2f}', ft.evaluate_probs(items, tracks, data, oof, thr).summary())

thr, st = ft.pick_threshold(items, tracks, data, oof, max_fa_per_hour=6.0)
print()
print(f'LSTM  (threshold {thr:.2f}):', st.summary())
print('Rules (server today)   :', ft.evaluate_heuristic(items, tracks).summary())
"""
    ),
    md("## 7. Final model on all four people, then download"),
    code(
        """
from fall_model import save_model

X = np.concatenate([data['X'], data_flip['X']])
y = np.concatenate([data['y'], data['y']])
final = ft.train_model(X, y, epochs=25, device=dev)
save_model(final, 'fall_lstm.pt', thr, notes='GMDCSA-24, 4 subjects, LSTM 2x64, window 2s @10fps')

from google.colab import files
files.download('fall_lstm.pt')
"""
    ),
    md(
        """
## What to do with the result
Copy `fall_lstm.pt` into `camera_fall_demo/server/`. The next step is plugging it into the
server (buffer 2 s per tracked person, run the model, alert when it fires **and** the person
stays down), then re-measuring on your own recordings.
"""
    ),
]

notebook = {
    "cells": cells,
    "metadata": {
        "accelerator": "GPU",
        "colab": {"gpuType": "T4", "provenance": []},
        "kernelspec": {"display_name": "Python 3", "name": "python3"},
        "language_info": {"name": "python"},
    },
    "nbformat": 4,
    "nbformat_minor": 5,
}

out = os.path.join(HERE, "fall_train.ipynb")
with open(out, "w", encoding="utf-8") as f:
    json.dump(notebook, f, ensure_ascii=False, indent=1)
print("wrote", out, f"({len(cells)} cells)")
