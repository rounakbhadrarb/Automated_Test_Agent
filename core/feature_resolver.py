#!/usr/bin/env python3
"""
feature_resolver.py — Decides APPEND vs CREATE for each classified module.

Given a module name (and optional story hints), returns:
  - mode: "append" | "create"
  - feature_file: path to target .feature file
  - stepdef_class: name of the StepDef class to append to
  - stepdef_file: path to the StepDef .java file
  - util_file: path to the *Util or *Helper class (if configured)

The module → file inventory comes from the "modules" section of agent_config.json.
"""
from core import config


def resolve(module: str, story_text: str = "", story_id: str = "") -> dict:
    """
    Resolve which feature file / stepdef to use for this module + story.

    Returns a dict with:
      mode, feature_file, stepdef_class, stepdef_file, util_file,
      java_package, module_dir, story_id
    """
    info = config.modules().get(module)
    if not info:
        return _create_new(module, story_id)

    text_lower = story_text.lower()

    # Check variant overrides first
    chosen_feature = info["default_feature"]
    chosen_stepdef = info["default_stepdef"]
    for variant in info.get("variants", []):
        if any(kw in text_lower for kw in variant["keywords"]):
            chosen_feature = variant["feature"]
            chosen_stepdef = variant["stepdef"]
            break

    base = config.test_module_root()
    feature_path = base / chosen_feature
    stepdef_path = base / chosen_stepdef

    # Both files exist → APPEND mode
    if feature_path.exists() and stepdef_path.exists():
        stepdef_class = stepdef_path.stem
        return {
            "mode": "append",
            "feature_file": str(feature_path),
            "stepdef_class": stepdef_class,
            "stepdef_file": str(stepdef_path),
            "util_file": str(base / info["util_file"]) if info.get("util_file") else None,
            "java_package": info["java_package"],
            "module_dir": info["module_dir"],
            "story_id": story_id,
        }

    # Module configured but its files do not exist yet → CREATE them at the configured paths
    if not feature_path.exists() and not stepdef_path.exists():
        return {
            "mode": "create",
            "feature_file": str(feature_path),
            "stepdef_class": stepdef_path.stem,
            "stepdef_file": str(stepdef_path),
            "util_file": None,
            "java_package": info["java_package"],
            "module_dir": info["module_dir"],
            "story_id": story_id,
        }

    # Only one of the two files exists → create a story-specific pair beside them
    return _create_new(module, story_id, info)


def _create_new(module: str, story_id: str, info: dict = None) -> dict:
    slug = story_id.replace("-", "").title() if story_id else "New"
    module_dir = info["module_dir"] if info else module
    pkg = info["java_package"] if info else f"{config.base_package()}.{module}.stepdefinitions"
    return {
        "mode": "create",
        "feature_file": str(config.features_root() / module_dir / f"{slug}.feature"),
        "stepdef_class": f"{slug}StepDef",
        "stepdef_file": str(config.java_root() / pkg.replace(".", "/") / f"{slug}StepDef.java"),
        "util_file": None,
        "java_package": pkg,
        "module_dir": module_dir,
        "story_id": story_id,
    }


if __name__ == "__main__":
    import sys
    module = sys.argv[1] if len(sys.argv) > 1 else config.default_module()
    story_text = sys.argv[2] if len(sys.argv) > 2 else ""
    result = resolve(module, story_text, "US-12345")
    print(f"Module   : {module}")
    print(f"Text     : {story_text}")
    for k, v in result.items():
        print(f"  {k:15s}: {v}")
