"""Give the graphics card's memory back after every AI run.

Immich's AI service keeps the most memory each of its models ever used, until the card is full and
every later photo fails (github.com/immich-app/immich/issues/32377). Mounted as sitecustomize.py,
which Python loads before the service starts, so Immich's own code stays as shipped.
shortcut: remove once Immich has its own setting for this (github.com/immich-app/immich/pull/33750).
"""

import os

from onnxruntime import InferenceSession, RunOptions

_run = InferenceSession.run


def run(self, output_names, input_feed, run_options=None):
    if run_options is None and "CUDAExecutionProvider" in self.get_providers():
        run_options = RunOptions()
        card = os.environ.get("MACHINE_LEARNING_DEVICE_ID", "0")
        run_options.add_run_config_entry("memory.enable_memory_arena_shrinkage", f"gpu:{card}")
    return _run(self, output_names, input_feed, run_options)


InferenceSession.run = run
