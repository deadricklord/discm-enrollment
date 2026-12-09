"""Shared config.txt reader used by all nodes."""

import os


def load_config(script_dir, filename="config.txt"):
    # utf-8-sig strips the BOM if someone edited config.txt in Notepad
    config_path = os.path.join(script_dir, filename)
    config = {}

    with open(config_path, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                config[key.strip()] = value.strip()

    return config
