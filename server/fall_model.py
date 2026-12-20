"""Small LSTM that says "a fall happened in the last 2 seconds" (torch)."""

from __future__ import annotations

from typing import Any, Dict

import torch
from torch import nn

from fall_features import FEATURE_DIM, FPS, WINDOW_N


class FallLSTM(nn.Module):
    def __init__(
        self,
        input_dim: int = FEATURE_DIM,
        hidden: int = 64,
        layers: int = 2,
        dropout: float = 0.2,
    ) -> None:
        super().__init__()
        self.config = {
            "input_dim": input_dim,
            "hidden": hidden,
            "layers": layers,
            "dropout": dropout,
        }
        self.lstm = nn.LSTM(
            input_dim, hidden, num_layers=layers, batch_first=True,
            dropout=dropout if layers > 1 else 0.0,
        )
        self.head = nn.Linear(hidden, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """x: (B, T, D) -> logits (B,)."""
        out, _ = self.lstm(x)
        return self.head(out[:, -1]).squeeze(-1)


def save_model(model: FallLSTM, path: str, threshold: float, notes: str = "") -> None:
    torch.save(
        {
            "state_dict": model.state_dict(),
            "config": model.config,
            "fps": FPS,
            "window_n": WINDOW_N,
            "threshold": float(threshold),
            "notes": notes,
        },
        path,
    )


def load_model(path: str) -> Dict[str, Any]:
    """Returns {"model": FallLSTM (eval mode), "threshold": float, ...}."""
    blob = torch.load(path, map_location="cpu", weights_only=True)
    model = FallLSTM(**blob["config"])
    model.load_state_dict(blob["state_dict"])
    model.eval()
    return {
        "model": model,
        "threshold": blob["threshold"],
        "fps": blob["fps"],
        "window_n": blob["window_n"],
        "notes": blob.get("notes", ""),
    }
