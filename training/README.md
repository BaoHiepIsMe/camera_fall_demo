# Training the fall classifier (Google Colab)

1. Open https://colab.research.google.com, **File > Upload notebook**, choose
   `fall_train.ipynb` from this folder.
2. **Runtime > Change runtime type > T4 GPU**, then **Runtime > Run all**.
3. At the end the browser downloads `fall_lstm.pt`. Put it in `../server/`.

The notebook downloads GMDCSA-24 itself (about 1 GB, from GitHub into the Colab
runtime, not onto your computer), extracts keypoints with YOLOv8n-pose (the model the
server uses), trains a small LSTM with leave-one-subject-out evaluation, and compares it
with the rule-based detector in `server/fall_detector.py`.

## Files
| File | Role |
|---|---|
| `fall_train.ipynb` | The notebook (generated, do not edit by hand) |
| `build_notebook.py` | Regenerates the notebook; embeds the modules below. Run it after editing any of them |
| `fall_training.py` | Labels, windows, training, event-level metrics |
| `test_training.py` | Local tests on synthetic skeletons (`python -m unittest test_training`) |
| `../server/fall_features.py` | Features, shared with the server so both see identical input |
| `../server/fall_model.py` | The LSTM and save/load |

## Limits
GMDCSA-24: 4 people, one laptop webcam, ~160 clips. Good for a first comparison, not for
promising accuracy in a real home. Add your own recordings and CAUCAFall next.
The model is not used by the server yet.
