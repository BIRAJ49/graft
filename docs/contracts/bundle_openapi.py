"""Build the published OpenAPI document from its domain sources."""

import argparse
from pathlib import Path

import yaml

CONTRACTS = Path(__file__).resolve().parent
SOURCE = CONTRACTS / "openapi"


def read_yaml(path):
    return yaml.safe_load(path.read_text())


def build_bundle():
    document = read_yaml(SOURCE / "header.yaml")
    paths = {}
    for fragment in sorted((SOURCE / "paths").glob("*.yaml")):
        domain_paths = read_yaml(fragment)
        if duplicates := paths.keys() & domain_paths.keys():
            raise ValueError(f"Duplicate OpenAPI paths in {fragment.name}: {sorted(duplicates)}")
        paths.update(domain_paths)
    if not paths:
        raise ValueError("No OpenAPI path sources")
    document["paths"] = paths
    document["components"] = read_yaml(SOURCE / "components.yaml")
    return "# Generated from openapi/. Run make bundle-api after editing the sources.\n" + yaml.safe_dump(
        document, sort_keys=False, width=120
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check that the published bundle matches its sources")
    args = parser.parse_args()
    output = CONTRACTS / "openapi.yaml"
    bundle = build_bundle()
    if args.check:
        if output.read_text() != bundle:
            raise SystemExit("OpenAPI bundle is out of date. Run make bundle-api.")
    else:
        output.write_text(bundle)


if __name__ == "__main__":
    main()
