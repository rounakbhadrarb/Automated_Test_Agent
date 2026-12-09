#!/usr/bin/env python3
"""
step_catalog.py — Scans all *StepDef.java files and builds a catalog of
existing @Given/@When/@Then/@And step regexes.

Usage:
    from core.step_catalog import StepCatalog
    catalog = StepCatalog()
    if catalog.step_exists("I create an order for {string}"):
        print("step already defined!")
"""
import re
import json
import sys
from pathlib import Path

from core import config
from core.validator import extract_step_patterns

CATALOG_FILE = Path(__file__).parent.parent / "step_catalog.json"

CLASS_PATTERN = re.compile(r'class\s+(\w+)')
PACKAGE_PATTERN = re.compile(r'^package\s+([\w.]+)\s*;', re.MULTILINE)


def _module_for_package(package: str) -> str:
    """Map a Java package to a configured module (falls back to the segment after base_package)."""
    configured = {name: info.get("java_package", "") for name, info in config.modules().items()}
    for name, pkg in configured.items():
        if pkg and (package == pkg or package.startswith(pkg + ".")):
            return name
    # Layout <module>.stepdefinitions: also accept sibling packages of the same module
    for name, pkg in configured.items():
        if pkg.endswith(".stepdefinitions"):
            root = pkg[: -len(".stepdefinitions")]
            if root != config.base_package() and (package == root or package.startswith(root + ".")):
                return name
    base = config.base_package()
    if package.startswith(base + "."):
        return package[len(base) + 1:].split(".")[0]
    return "unknown"


class StepCatalog:
    def __init__(self, refresh=False):
        if not refresh and CATALOG_FILE.exists():
            with open(CATALOG_FILE) as f:
                self._data = json.load(f)
        else:
            self._data = self._build()
            self._save()

    def _build(self) -> dict:
        """Scan all StepDef Java files and extract step regexes."""
        catalog = {}
        base = config.test_module_root()
        java_root = config.java_root()
        if not java_root.exists():
            print(f"  ⚠ Java source root not found: {java_root}")
            return catalog

        for java_file in java_root.rglob("*StepDef*.java"):
            content = java_file.read_text(errors="ignore")
            pkg_match = PACKAGE_PATTERN.search(content)
            cls_match = CLASS_PATTERN.search(content)
            class_name = cls_match.group(1) if cls_match else java_file.stem
            package = pkg_match.group(1) if pkg_match else "?"

            steps = extract_step_patterns(content)
            if steps:
                catalog[class_name] = {
                    "file": str(java_file.relative_to(base)),
                    "package": package,
                    "module": _module_for_package(package),
                    "steps": steps
                }

        return catalog

    def _save(self):
        CATALOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CATALOG_FILE, "w") as f:
            json.dump(self._data, f, indent=2)
        print(f"  Catalog saved → {CATALOG_FILE}")

    def get_module_steps(self, module: str, include_shared: bool = False) -> list[str]:
        """Return all step patterns for a module (optionally plus the shared modules' steps)."""
        wanted = {module.lower()}
        if include_shared:
            wanted |= {m.lower() for m in config.shared_modules()}
        steps = []
        for cls, info in self._data.items():
            if info.get("module", "").lower() in wanted:
                steps.extend(info.get("steps", []))
        return steps

    def get_class_steps(self, class_name: str) -> list[str]:
        """Return step regexes for a specific StepDef class."""
        return self._data.get(class_name, {}).get("steps", [])

    def step_exists(self, regex: str, module: str = None) -> bool:
        """Check if a step regex already exists (exact or close match)."""
        target = regex.strip('"').lower()
        pool = self.get_module_steps(module) if module else self.all_steps()
        return any(s.lower() == target for s in pool)

    def fuzzy_exists(self, regex: str, module: str = None) -> bool:
        """Fuzzy match — same step text ignoring {string}/{int} placeholders."""
        def normalize(s):
            return re.sub(r'\{[^}]+\}|\([^)]+\)', '{}', s.lower().strip())
        target = normalize(regex)
        pool = self.get_module_steps(module) if module else self.all_steps()
        return any(normalize(s) == target for s in pool)

    def all_steps(self) -> list[str]:
        steps = []
        for info in self._data.values():
            steps.extend(info.get("steps", []))
        return steps

    def summary(self) -> str:
        lines = [f"Step Catalog — {len(self._data)} StepDef classes\n"]
        for cls, info in self._data.items():
            lines.append(f"  {cls:50s} {len(info['steps']):3d} steps  ({info['module']})")
        return "\n".join(lines)

    def to_context_string(self, module: str) -> str:
        """Return a compact string for use in LLM prompts."""
        steps = self.get_module_steps(module)
        if not steps:
            return f"(no existing steps found for module '{module}')"
        return "\n".join(f'  "{s}"' for s in steps[:60])  # cap at 60 to save tokens


if __name__ == "__main__":
    refresh = "--refresh" in sys.argv
    catalog = StepCatalog(refresh=refresh)
    print(catalog.summary())
    print()
    # Test fuzzy matching
    test_step = "I make a GET request to {string}"
    print(f"Fuzzy exists '{test_step}': {catalog.fuzzy_exists(test_step)}")
