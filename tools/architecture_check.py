"""Compare the Structurizr architecture model with graphify's map of the code.

docs/architecture/workspace.dsl names the parts of the control service, the files
each one owns (its "code" property) and which parts depend on which. graphify's
graph.json records the real imports and calls between files. This check reports:

- code files that no part of the model owns, or that two parts both claim;
- dependencies the code has between two parts that the model does not draw;
- dependencies the model draws that the code no longer has;
- a "Shared" part (a layer everything may use, drawn without arrows into it)
  that depends on a part above it and is not drawn as a known exception
  (a relationship tagged "Reaches up", which the diagrams show in red).

A relationship tagged "Runtime" is one the code makes only while running (for
example loading app hooks by path), so graphify cannot see it; it is never
reported as gone. Only links graphify read directly from the code count, not
ones it guessed.

Run `graphify update .` first so the map matches the code, then `make architecture-check`.
Structurizr itself runs in Docker to turn the DSL into JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "docs" / "architecture" / "workspace.dsl"
GRAPH = ROOT / "graphify-out" / "graph.json"
STRUCTURIZR_IMAGE = "structurizr/structurizr:2026.10.26"

# Edges that mean one file depends on another; structural edges such as
# "contains" or "rationale_for" stay inside a file and are ignored.
DEPENDENCY_RELATIONS = {
    "imports",
    "imports_from",
    "calls",
    "indirect_call",
    "inherits",
    "uses",
    "references",
    "re_exports",
    "dynamic_import",
}
# Files whose ownership the model must account for.
OWNED_PREFIXES = ("ctl/",)
OWNED_SUFFIXES = (".py",)


def export_workspace(dsl: Path) -> dict:
    """Turn the DSL into Structurizr's workspace JSON with the pinned Structurizr image."""
    with tempfile.TemporaryDirectory() as out:
        command = [
            "docker",
            "run",
            "--rm",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-v",
            f"{dsl.parent}:/usr/local/structurizr:ro",
            "-v",
            f"{out}:/out",
            STRUCTURIZR_IMAGE,
            "export",
            "-w",
            f"/usr/local/structurizr/{dsl.name}",
            "-f",
            "json",
            "-o",
            "/out",
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        exported = Path(out) / (dsl.stem + ".json")
        if result.returncode != 0 or not exported.exists():
            sys.exit(f"Structurizr could not read {dsl.relative_to(ROOT)}:\n{result.stdout}{result.stderr}")
        return json.loads(exported.read_text())


def tags(element: dict) -> set[str]:
    return {t.strip() for t in element.get("tags", "").split(",")}


def components(workspace: dict) -> tuple[dict[str, dict], dict[tuple[str, str], set[str]]]:
    """Every component with its code patterns, and the component-to-component relationships the model draws."""
    found: dict[str, dict] = {}
    for system in workspace["model"].get("softwareSystems", []):
        for container in system.get("containers", []):
            for component in container.get("components", []):
                patterns = component.get("properties", {}).get("code", "")
                found[component["id"]] = {
                    "name": component["name"],
                    "patterns": [p.strip() for p in patterns.split(",") if p.strip()],
                    "shared": "Shared" in tags(component),
                    "relationships": component.get("relationships", []),
                }
    drawn = {
        (source, rel["destinationId"]): tags(rel)
        for source, component in found.items()
        for rel in component["relationships"]
        if rel["destinationId"] in found and not rel.get("linkedRelationshipId")
    }
    return found, drawn


def owner_of(path: str, found: dict[str, dict]) -> list[str]:
    return [cid for cid, c in found.items() if any(fnmatchcase(path, p) for p in c["patterns"])]


def check(workspace: dict, graph: dict, min_edges: int) -> list[str]:
    found, drawn = components(workspace)
    names = {cid: c["name"] for cid, c in found.items()}
    node_file = {n["id"]: n.get("source_file") for n in graph["nodes"]}
    files = {f for f in node_file.values() if f}

    problems: list[str] = []
    owners: dict[str, str] = {}
    for path in sorted(files):
        claimed = owner_of(path, found)
        if len(claimed) > 1:
            problems.append(f"claimed twice: {path} by {', '.join(names[c] for c in claimed)}")
        if claimed:
            owners[path] = claimed[0]
        elif path.startswith(OWNED_PREFIXES) and path.endswith(OWNED_SUFFIXES):
            problems.append(f"not in the model: {path}")

    edges: Counter[tuple[str, str]] = Counter()
    for link in graph.get("links", []):
        if link.get("relation") not in DEPENDENCY_RELATIONS or link.get("confidence") != "EXTRACTED":
            continue
        source = owners.get(node_file.get(link["source"]) or "")
        target = owners.get(node_file.get(link["target"]) or "")
        if source and target and source != target:
            edges[(source, target)] += 1

    for (source, target), count in sorted(edges.items(), key=lambda item: -item[1]):
        if (source, target) in drawn or found[target]["shared"]:
            continue
        if found[source]["shared"]:
            problems.append(
                f"shared layer reaches up: {names[source]} -> {names[target]} ({count} code links); "
                'remove it from the code, or draw it tagged "Reaches up"'
            )
        elif count >= min_edges:
            problems.append(f"missing from the model: {names[source]} -> {names[target]} ({count} code links)")
    for (source, target), rel_tags in sorted(drawn.items()):
        if not edges.get((source, target)) and "Runtime" not in rel_tags:
            problems.append(f"no longer in the code: {names[source]} -> {names[target]}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", type=Path, default=WORKSPACE)
    parser.add_argument("--graph", type=Path, default=GRAPH)
    parser.add_argument(
        "--min-edges",
        type=int,
        default=10,
        help="code links needed before a dependency must be drawn (default 10; 1 shows every one)",
    )
    args = parser.parse_args()

    if not args.graph.exists():
        sys.exit(f"No graphify map at {args.graph}. Run `graphify update .` first.")
    graph = json.loads(args.graph.read_text())
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    built = str(graph.get("built_at_commit") or "")
    if built and head and not head.startswith(built) and not built.startswith(head):
        print(
            f"note: the graphify map was built at {built[:8]}, the checkout is at {head[:8]}; "
            "run `graphify update .` if code changed since."
        )

    problems = check(export_workspace(args.workspace), graph, args.min_edges)
    print("\n".join(problems) if problems else "The architecture model matches the code.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
