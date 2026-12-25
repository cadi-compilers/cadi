"""Write a zcode personal provider config that selects one model.

    python3 model_selection.py <provider_config.json> <side.json> <MODEL[$LEVEL]>

Headless model selection is the side file ZCODE_PERSONAL_PROVIDER_CONFIG_FILE
points at: the default personal config is rewritten by provisioning at every
start (which erases a manually added key), so the selection never goes there.
The side file carries the whole default config, because the provider rules
must survive in it.  ``MODEL$LEVEL`` also sets the reasoning level.

The selection goes under ``config`` only (``config.defaultModelSelection``,
where the runtime that demonstrably ran GLM-5.3 at max reasoning carried it
and where the launch guards read it).  A top-level copy is not harmless: the
3.16.3 provider runtime fails every turn with "Model creation failed" when the
file carries one.  A file with no ``config`` object gets the top-level key, the
only place left.
"""
import json
import sys


def main(src: str, dest: str, model_raw: str) -> None:
    with open(src) as f:
        cfg = json.load(f)
    model_id, _, level = model_raw.partition("$")
    sel = {"providerId": "bigmodel-api", "modelId": model_id}
    if level:
        sel["options"] = {"reasoningLevel": level}
    cfg.pop("defaultModelSelection", None)
    if isinstance(cfg.get("config"), dict):
        cfg["config"]["defaultModelSelection"] = sel
    else:
        cfg["defaultModelSelection"] = sel
    with open(dest, "w") as f:
        json.dump(cfg, f, indent=2)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
