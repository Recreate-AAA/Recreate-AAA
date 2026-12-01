"""Bring Recreate-AAA's code up to date from gamedev-bench-builder.

    uv run python tools/sync_from_bench.py PATH/TO/gamedev-bench-builder [--ref main] [--init] [--check]

The build workflow is developed in gamedev-bench-builder (the benchmark's repository). Recreate-AAA carries its
build pipeline (video projects, the Video Agent's tools and contract, Agent Build's workspace, instructions and tools,
the reconstruction and every workflow feature) and none of the benchmark around it: no web interface, no evaluation,
no experiment management, and no harness: nothing that starts an agent, since the agent that runs the skill does
the work. This script decides that part and copies it, so a later
change upstream arrives by running it again instead of by hand.

What it does, reading the committed tree at ``--ref`` (never the upstream working tree, where other work may
be half done):

1. Starts from the entry points below and follows every import, the ones inside functions included, through
   ``bench_builder`` and ``scripts``. It stops at the engine modules in ``CUT``, and leaves ``DROPPED`` out.
2. Where a kept module imports names from an engine module, those names, and what they need inside that
   module, are written into a slim module of the same name ("lifted"), so the import still works.
3. Copies the kept modules, the data files they read, the tests that exercise only kept code, and the vendored
   GameGym backend. ``upstream.json`` records the source commit, every file and what was lifted.

Files Recreate-AAA owns (README, pyproject, setup scripts, tools/, vendor/, and skills/ after ``--init``) are
never written. A file synced before and no longer in the set is removed. ``--check`` reports without writing.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]

# Where the workflow is entered: what recreate/ imports, the tool servers its builds and analyses bind, the
# plugins found by name, and the scripts the skill tells the agent to run. Everything else of the pipeline comes
# only as far as these reach it.
ENTRY_MODULES = (
    # recreate/: prepare, analyze and handoff, build, tool, status, deliver, and the pages
    "bench_builder.video_recreation", "bench_builder.video_agent", "bench_builder.video_agent_inventory",
    "bench_builder.video_agent_skill", "bench_builder.program_bench", "bench_builder.development_inputs",
    "bench_builder.video_build_task", "bench_builder.workflow_features", "bench_builder.usage_policy",
    "bench_builder.build_progress", "bench_builder.builder_progress", "bench_builder.contract_audit",
    "bench_builder.independent_review", "bench_builder.controls_probe", "bench_builder.gl_backend",
    "bench_builder.reconstruction", "bench_builder.render_kit", "bench_builder.asset_manifest",
    "bench_builder.asset_pregen", "bench_builder.recording_media", "bench_builder.recording_tasks",
    "bench_builder.runtime_adapter", "bench_builder.lite_runtime", "bench_builder.checkpoints",
    "bench_builder.task_workflow", "bench_builder.wiki_research",
    "bench_builder.wiki_storage",
    # tool servers, started by file path: footage, progress, replays, Tripo
    "bench_builder.video_agent_tools", "bench_builder.builder_progress_tools", "bench_builder.replay_compare_tools",
    "bench_builder.tripo_tools",
    # found by name at run time: the video sources and the frame processor
    "bench_builder.video_source_plugins.providers", "bench_builder.video_reference_processors.ffmpeg_frames",
    # the skill's reconstruction (skills/recording-to-game/references)
    "scripts.direct_build", "scripts.splat_build", "scripts.decide", "scripts.mirror", "scripts.probe",
    "scripts.model", "scripts.sounds", "scripts.to_run",
)
# Started by file path, or read at run time: no import names them.
ENTRY_FILES = ("bench_builder/cv_inventory.py", "bench_builder/cv_spatial.py", "bench_builder/cv_detect_pairs.py")
ENTRY_DIRS = ("scripts/splat/", "bench_builder/render_kit/", "bench_builder/task_workflows/", "bench_builder/harness_scripts/")
DATA_FILES = ("bench_builder/play_ceilings.json",)
# The harness: what starts an agent and runs its session (the harness plugins, acpx among them, the Video Agent's
# runners, the build jobs and their workers, the harness settings, the ChatGPT-subscription check). Recreate-AAA starts
# no agent: the agent that runs the skill does the work with the pipeline's instructions and tools.
HARNESS = (
    "bench_builder.harness_plugins", "bench_builder.video_agent_goal_runner", "bench_builder.video_agent_harness_runner",
    "bench_builder.benchmark_pipeline", "bench_builder.harness_settings", "bench_builder.subscription_auth",
    "bench_builder.chromium_broker", "bench_builder.metrics",          # its screenshot helper, its usage records
)
# Not carried and not stood in for: the harness runtime package. Kept code imports it only inside the functions that
# start an agent, which Recreate-AAA never calls; tests that import it are left out.
DROPPED = ("gamedev_bench_harness",)
# What the benchmark has besides the pipeline: the web interface, evaluation (judge cases, judges, runs), experiment
# management and exports, and the NitroGen dataset import. Imports into these are lifted, never followed.
CUT = (
    "bench_builder.web", "bench_builder.evaluation.jobs", "bench_builder.evaluation.cases", "bench_builder.evaluation.judge",
    "bench_builder.evaluation.docker_judge", "bench_builder.evaluation.eval_runs", "bench_builder.evaluation.claude_judge",
    "bench_builder.nitrogen", "bench_builder.experiments", "bench_builder.experiment_deletion", "bench_builder.lite_judge",
    "bench_builder.metrics.backfill", "bench_builder.benchmark_export", "bench_builder.prompt_batch", "bench_builder.wiki_rubrics",
    "bench_builder.judge_monitor", "bench_builder.reference_build_jobs", "bench_builder.authoring_repository",
    "bench_builder.runtime_bootstrap",              # the Docker runtimes evaluation and calibration run in
    *HARNESS,
)
# Names lifted although no kept module imports them: what recreate/ needs to start a build the way experiments.start_build does.
EXTRA_LIFT: dict[str, tuple[str, ...]] = {"bench_builder.authoring_repository": ("RepositoryIndexRecord",),
                                          # tests/conftest.py patches it for every test: its stand-in must exist
                                          "bench_builder.harness_plugins.acpx": ("_claude_signed_out",),
                                          # tests/test_builder_progress_tools.py imports them at the top (CARRIED_TESTS)
                                          "bench_builder.harness_plugins": ("HarnessRunResult", "get_harness_plugin")}
# Evaluation is not carried at all: where the pipeline names something of it (its benchmark runs, the judges), a stub of
# the same name is written instead of the code. Importing works; calling one says evaluation is not here. Simple
# constants keep their values.
STUBBED = ("bench_builder.evaluation", "bench_builder.lite_judge", "bench_builder.judge_monitor",
           "bench_builder.runtime_bootstrap", *HARNESS)
# Copied by --init only; Recreate-AAA edits its own skills from then on (the taxonomy reads one JSON of them).
SKILLS = ("skills/video-to-game-understanding/", "skills/tripo3d/", "skills/builder-progress/")
VENDOR = ("third_party/gamegym/", "third_party/gamegym.vendor.json", "third_party/gamegym-patches/")
TEST_SUPPORT = ("tests/conftest.py", "tests/fixtures/")
# Test files carried although some of their tests reach the harness, which is not here: the rest test kept code
# (preparing a video project and a build's draft, the review, the progress tools, Tripo pre-generation, the replay
# clock). Their harness tests are deselected by name in pyproject.toml.
CARRIED_TESTS = ("tests/test_video_recreation.py", "tests/test_video_build_task.py", "tests/test_independent_review.py",
                 "tests/test_builder_progress_tools.py", "tests/test_asset_pregen.py", "tests/test_replay_clock.py")
# Tests of the benchmark itself that only look like ours: the container recipes (containers/ is not here) and the
# evaluation's taxonomy wiring (its fixture runs the evaluation's own tests).
EXCLUDE = ("tests/test_container_recipes.py", "tests/test_runtime_bootstrap.py", "tests/test_taxonomy_judge_wiring.py", "tests/fixtures/taxonomy_judge_wiring.py")
# Recreate-AAA's own files: never written or removed here, whatever an earlier manifest listed.
OWNED = ("README.md", "README_zh.md", "pyproject.toml", "uv.lock", "setup.sh", "setup.ps1", ".gitignore", ".gitattributes",
         "tools/", "vendor/", "recreate/", "skills/recording-to-game/",
         "bench_builder/self_check.py", "tests/test_self_check.py",
         "bench_builder/inferred_input.py", "tests/test_inferred_input.py", "tests/test_direct_build_turns.py")
# Synced files that carry Recreate-AAA's own changes (the Wiki checklist, inputs read from footage without a
# recorded trace, and the build's own checks: see bench_builder/self_check.py and inferred_input.py): never copied
# over. When upstream changes one, the sync names it and the change is merged by hand.
LOCAL = ("bench_builder/wiki_systems.py", "bench_builder/builder_progress.py", "bench_builder/replay_compare_tools.py",
         "bench_builder/video_build_task.py", "bench_builder/video_agent_inventory.py",
         "bench_builder/builder_progress_tools.py", "bench_builder/tripo_tools.py",     # their tools go to own-agent builds
         "scripts/direct_build.py",                                                 # its builder turns go to the agent
         "tests/test_wiki_systems.py", "tests/test_replay_compare_tools.py",
         "tests/test_video_agent_inventory.py", "tests/test_wiki_evidence.py", "tests/test_source_evidence_io.py",
         "tests/test_fast_verification.py", "tests/test_tripo_tools.py",
         "tests/test_asset_pregen.py", "tests/test_builder_progress_tools.py", "tests/test_independent_review.py")
# Kept code names other files of the repository in string literals (a worker started by its path, a page, a table):
# those under these folders come along.
REFERENCED_UNDER = ("bench_builder/", "scripts/")
LITERAL = re.compile(r"""["']\.?/?([A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|json|md|js|mjs|html|sh|txt|example))["']""")
GENERATED = "# Generated by tools/sync_from_bench.py from {source}: only the names Recreate-AAA needs. Edit upstream.\n"


def is_cut(name: str) -> bool:
    return any(name == c or name.startswith(c + ".") for c in CUT)


def is_dropped(name: str) -> bool:
    return any(name == d or name.startswith(d + ".") for d in DROPPED)


def is_harness(name: str) -> bool:
    return any(name == h or name.startswith(h + ".") for h in HARNESS)


def export(repo: Path, ref: str, target: Path) -> str:
    """The committed tree at ``ref`` with LF line endings, and its commit."""
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", ref], capture_output=True, text=True, check=True).stdout.strip()
    data = subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", commit],
                          capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(target, filter="data")
    return commit


def modules(root: Path) -> dict[str, Path]:
    found = {}
    for top, base in (("bench_builder", root), ("scripts", root)):
        for path in (base / top).rglob("*.py"):
            name = ".".join(path.relative_to(base).with_suffix("").parts)
            found[name.removesuffix(".__init__")] = path
    return found


def imports(path: Path, name: str) -> list[tuple[str, tuple[str, ...]]]:
    """(module, imported names) for every import in the file, at any depth; relative ones resolved."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(alias.name, ()) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                base = ".".join(parts + ([node.module] if node.module else []))
            out.append((base, tuple(alias.name for alias in node.names)))
    return out


def resolve(name: str, known: dict[str, Path]) -> str | None:
    while name:
        if name in known:
            return name
        name = name.rpartition(".")[0]
    return None


def closure(known: dict[str, Path], starts) -> tuple[set[str], dict[str, set[str]], set[str]]:
    """Kept modules, names wanted from each cut module, and third-party top-level imports."""
    kept, wanted, external, todo = set(), {}, set(), list(starts)
    while todo:
        name = todo.pop()
        if name in kept or name not in known:
            continue
        kept.add(name)
        parent = name.rpartition(".")[0]
        if parent in known:
            todo.append(parent)
        for module, names in imports(known[name], name):
            targets = [(resolve(f"{module}.{n}", known) or resolve(module, known), n) for n in names] or [(resolve(module, known), None)]
            for target, imported in targets:
                if target is None:
                    if not module.startswith(("bench_builder", "scripts")) and not is_dropped(module):
                        external.add(module.split(".")[0])
                    continue
                if is_cut(target):
                    if imported and target == resolve(module, known):
                        wanted.setdefault(target, set()).add(imported)
                    elif not imported or target != resolve(module, known):
                        wanted.setdefault(target, set())          # the module itself, or a submodule of it
                    continue
                todo.append(target)
    return kept, wanted, external


def lift(path: Path, names: set[str]) -> tuple[str, set[str]]:
    """Source of a slim module holding ``names`` and the module-level definitions and imports they use."""
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    defs, imported = {}, {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                for leaf in ast.walk(target):
                    if isinstance(leaf, ast.Name):
                        defs[leaf.id] = node
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                imported[(alias.asname or alias.name).split(".")[0]] = node

    def used(node) -> set[str]:
        return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
            n.value.id for n in ast.walk(node) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}

    keep, todo = set(), list(names)
    while todo:
        name = todo.pop()
        if name in keep or name not in defs:
            continue
        keep.add(name)
        todo.extend(used(defs[name]) - keep)
    missing = names - keep
    nodes = {id(defs[n]): defs[n] for n in keep}
    needed = {id(imported[n]): imported[n] for node in nodes.values() for n in used(node) & imported.keys()}
    lines = ["from __future__ import annotations", ""]
    lines += [ast.get_source_segment(text, n) for n in sorted(needed.values(), key=lambda n: n.lineno)
              if not (isinstance(n, ast.ImportFrom) and n.module == "__future__")]
    lines.append("")
    source = text.splitlines()
    for node in sorted(nodes.values(), key=lambda n: n.lineno):
        first = node.decorator_list[0].lineno if getattr(node, "decorator_list", None) else node.lineno
        lines += ["", "\n".join(source[first - 1: node.end_lineno])]
    return "\n".join(lines) + "\n", missing


def stub(path: Path, names: set[str], module: str) -> str:
    """A module with ``names`` that refuse to run: evaluation and the harness are not part of Recreate-AAA."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    literal = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in names and node.value is not None:
                    try:
                        literal[target.id] = ast.literal_eval(node.value)
                    except ValueError:
                        pass
    what = ("the harness that starts the benchmark's agents" if is_harness(module) else "the benchmark's evaluation")
    lines = [
        f'"""Stand-ins for {what}, which Recreate-AAA does not carry: the pipeline imports these',
        'names and never needs them to build a game."""',
        "",
        "",
        "class _NotCarried:",
        "    def __init__(self, name):",
        "        self.__name__ = name",
        "",
        "    def __call__(self, *args, **kwargs):",
        "        raise RuntimeError(f\"{self.__name__} belongs to " + what + " (" + module
        + "), which Recreate-AAA does not carry\")",
        "",
        "",
    ]
    for name in sorted(names):
        lines.append(f"{name} = {literal[name]!r}" if name in literal else f"{name} = _NotCarried({name!r})")
    return "\n".join(lines) + "\n"


def wanted_tests(root: Path, known: dict[str, Path], kept: set[str], lifted: dict[str, set[str]]) -> list[str]:
    """Tests whose imports of this project's code all land in what is kept (or in names lifted), with the helper
    modules beside them that they import (``glb_samples``); a test that imports another test goes only with it."""
    local = {path.stem: path for path in (root / "tests").glob("*.py")}
    own_ok, siblings = {}, {}
    for stem, path in local.items():
        ok, near = True, set()
        for module, names in imports(path, "tests." + stem):
            head = module.split(".")[0]
            if head in local or (head == "tests" and module.count(".") == 1):
                near.add(module.split(".")[-1] if head == "tests" else head)
                continue
            if is_dropped(module):
                ok = False
                continue
            if not module.startswith(("bench_builder", "scripts")):
                continue
            target = resolve(module, known)
            if target is None:
                ok = False
            elif is_cut(target):
                ok = ok and target in lifted and set(names) <= lifted[target] and bool(names)
            elif target not in kept:
                ok = False
            for n in names:
                sub = resolve(f"{module}.{n}", known)
                if sub and sub != target and (is_cut(sub) or sub not in kept):
                    ok = False
        own_ok[stem], siblings[stem] = ok, near & local.keys()
    eligible = {stem for stem, ok in own_ok.items() if ok or f"tests/{stem}.py" in CARRIED_TESTS}
    while True:                                     # a file whose sibling is not eligible is not eligible either
        dropped = {stem for stem in eligible if not siblings[stem] <= eligible}
        if not dropped:
            break
        eligible -= dropped
    chosen = {stem for stem in eligible if stem.startswith("test_")}
    todo = list(chosen)
    while todo:                                     # helpers the chosen tests reach
        for near in siblings[todo.pop()]:
            if near not in chosen:
                chosen.add(near); todo.append(near)
    return sorted(local[stem].relative_to(root).as_posix() for stem in chosen if stem != "conftest")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("upstream", type=Path, help="a clone of gamedev-bench-builder")
    parser.add_argument("--ref", default="main", help="the commit, branch or tag to take (default main)")
    parser.add_argument("--init", action="store_true", help="also copy the skills (first import only)")
    parser.add_argument("--check", action="store_true", help="say what would change and write nothing")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="recreate-sync-") as temporary:
        root = Path(temporary)
        commit = export(args.upstream, args.ref, root)
        known = modules(root)
        starts = list(ENTRY_MODULES) + [".".join(Path(f).with_suffix("").parts) for f in ENTRY_FILES]
        starts += [m for m, p in known.items() if any(p.relative_to(root).as_posix().startswith(d) for d in ENTRY_DIRS)]

        tracked = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        # Lifted code can import further, and kept code can name files by path: follow until nothing new is wanted.
        lifted_source: dict[str, str] = {}
        extra = {m: set(n) for m, n in EXTRA_LIFT.items()}
        referenced: set[str] = set()
        while True:
            kept, wanted, external = closure(known, starts)
            for module, names in extra.items():
                wanted.setdefault(module, set()).update(names)
            unnamed = sorted(m for m, n in wanted.items() if not n)
            if unnamed:
                raise SystemExit("kept code imports whole engine modules, which cannot be lifted: " + ", ".join(unnamed)
                                 + "\nadd the importer's names to EXTRA_LIFT, or cut the importer")
            grown = False
            for module, names in sorted(wanted.items()):
                if module.startswith(STUBBED):
                    lifted_source[module] = stub(known[module], names, module)
                    continue
                source, missing = lift(known[module], names)
                if missing:
                    raise SystemExit(f"{module} has no top-level {sorted(missing)}")
                lifted_source[module] = source
                scratch = root / ".lifted" / (module + ".py"); scratch.parent.mkdir(exist_ok=True); scratch.write_text(source, encoding="utf-8")
                for imported_module, imported_names in imports(scratch, module):
                    target = resolve(imported_module, known)
                    if target and not is_cut(target) and target not in kept:
                        starts.append(target); grown = True
                    elif target and is_cut(target) and target != module and imported_names:
                        before = set(extra.get(target, set()))
                        extra.setdefault(target, set()).update(imported_names)
                        grown = grown or extra[target] != before
            sources = [(known[m], known[m].read_text(encoding="utf-8")) for m in kept]
            sources += [(known[m], text) for m, text in lifted_source.items()]
            for path, text in sources:
                for literal in LITERAL.findall(text):
                    for candidate in (literal, (path.parent / literal).relative_to(root).as_posix()):
                        named = ".".join(Path(candidate).with_suffix("").parts)
                        if candidate in tracked and candidate.startswith(REFERENCED_UNDER) and candidate not in EXCLUDE \
                                and candidate not in referenced and not (candidate.endswith(".py") and is_cut(named)):
                            referenced.add(candidate)
                            module = ".".join(Path(candidate).with_suffix("").parts)
                            if candidate.endswith(".py") and module in known and not is_cut(module) and module not in kept:
                                starts.append(module); grown = True
            if not grown:
                break

        files = {known[m].relative_to(root).as_posix() for m in kept}
        files |= {f for f in tracked if f.startswith(ENTRY_DIRS)} | set(ENTRY_FILES) | set(DATA_FILES) | referenced
        files |= {f for f in tracked if f.startswith(VENDOR) or f.startswith(TEST_SUPPORT)}
        tests = [t for t in wanted_tests(root, known, kept, wanted) if t not in EXCLUDE]
        files |= set(tests)
        lifted_files = {known[m].relative_to(root).as_posix(): m for m in lifted_source}
        files -= set(lifted_files) | set(EXCLUDE)
        if args.init:
            files |= {f for f in tracked if f.startswith(SKILLS)}
        files = {f for f in files if not f.startswith(OWNED)}

        manifest_path = HERE / "upstream.json"
        old = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        before = set(old.get("files") or ())
        after = files | set(lifted_files)
        # Files with Recreate-AAA's own changes stay as they are; upstream's newer version is merged by hand.
        local = sorted(f for f in LOCAL if f in files)
        upstream_was = {**(old.get("files") or {}), **(old.get("local") or {})}
        for f in local:
            if sha(root / f) != upstream_was.get(f):
                print(f"  upstream changed {f}, which carries Recreate-AAA's own changes: merge it by hand")
        files -= set(LOCAL)
        added = sorted(after - before)
        removed = sorted(f for f in before - after if not f.startswith(SKILLS) and not f.startswith(OWNED))
        lifted_counts = ", ".join("%s: %d" % (m.rsplit(".", 1)[-1], len(n)) for m, n in sorted(wanted.items()))
        print(f"upstream {commit[:12]} ({args.ref}): {len(kept)} modules kept, {len(lifted_files)} lifted "
              f"({lifted_counts}), {len(tests)} test files, {len(after)} files in all; {len(added)} new, {len(removed)} gone")
        external = {e for e in external if f"bench_builder.{e}" not in known and e not in sys.stdlib_module_names}
        print("third-party imports of kept code:", ", ".join(sorted(external)))
        if args.check:
            for module, names in sorted(wanted.items()):
                print(f"  lifted from {module}: {', '.join(sorted(names))}")
            for f in added[:40]:
                print("  +", f)
            for f in removed[:40]:
                print("  -", f)
            return 0

        for f in removed:
            (HERE / f).unlink(missing_ok=True)
        for f in sorted(files):
            dest = HERE / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / f, dest)
        for f, module in lifted_files.items():
            dest = HERE / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(GENERATED.format(source=f"{module} at {commit[:12]}") + lifted_source[module],
                            encoding="utf-8", newline="\n")   # LF on Windows too, as .gitattributes asks
        manifest = {
            "upstream": "gamedev-bench-builder", "commit": commit, "ref": args.ref,
            "lifted": {m: sorted(n) for m, n in sorted(wanted.items())},
            "third_party_imports": sorted(external),
            "files": {f: sha(HERE / f) for f in sorted(after)},
            "local": {f: sha(root / f) for f in local},   # upstream's version of each, as of this sync
        }
        manifest_path.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
