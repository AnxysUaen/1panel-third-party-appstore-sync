#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

try:
    import yaml
except ImportError as exc:
    raise SystemExit("PyYAML is required to customize apps/dbx/data.yml") from exc


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} <app-directory>")

    data_file = Path(sys.argv[1]) / "data.yml"
    if not data_file.is_file():
        raise SystemExit(f"missing app metadata: {data_file}")

    data = yaml.safe_load(data_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"app metadata must be a YAML mapping: {data_file}")

    additional_properties = data.get("additionalProperties")
    if not isinstance(additional_properties, dict):
        raise SystemExit(
            f"missing additionalProperties mapping in app metadata: {data_file}"
        )

    if additional_properties.get("type") == "website":
        print(f"additionalProperties.type already website in {data_file}")
        return

    additional_properties["type"] = "website"
    rendered = yaml.safe_dump(
        data,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    )
    data_file.write_text(rendered, encoding="utf-8")
    print(f"Set additionalProperties.type=website in {data_file}")


if __name__ == "__main__":
    main()
