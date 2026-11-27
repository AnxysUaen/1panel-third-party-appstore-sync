#!/usr/bin/env python3
from __future__ import annotations

import html
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


UPSTREAM_REPO = os.environ["UPSTREAM_REPO"]
UPSTREAM_BRANCH = os.environ["UPSTREAM_BRANCH"]
TARGET_BRANCH = os.environ.get("TARGET_BRANCH", "main")
EXCLUDED_FILE = Path(os.environ["EXCLUDED_APPS_FILE"])
APP_DIR = os.environ.get("APP_DIR", "apps")
APP_CUSTOMIZATIONS_DIR = Path(
    os.environ.get("APP_CUSTOMIZATIONS_DIR", ".github/app-customizations")
)
CUSTOMIZATION_RUNNERS = {
    ".py": ["python3"],
    ".sh": ["bash"],
}


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


DRY_RUN = env_bool("DRY_RUN")
ALLOW_EMPTY_TARGET = env_bool("ALLOW_EMPTY_TARGET")


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def run(
    command: list[str],
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    print(f"+ {shlex.join(command)}", flush=True)
    result = subprocess.run(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0 and check:
        if result.stdout:
            print(result.stdout, file=sys.stderr)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        fail(f"command failed with exit code {result.returncode}")
    return result


def validate_app_name(name: str) -> None:
    if not name or name in {".", ".."}:
        fail(f"invalid app name: {name!r}")
    if "/" in name or "\\" in name or "\x00" in name:
        fail(f"app name contains a path separator or NUL: {name!r}")


def load_excluded() -> set[str]:
    if not EXCLUDED_FILE.exists():
        fail(f"blacklist file does not exist: {EXCLUDED_FILE}")

    try:
        payload = json.loads(EXCLUDED_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read blacklist {EXCLUDED_FILE}: {exc}")

    if not isinstance(payload, list):
        fail("blacklist must be a JSON array")

    excluded: set[str] = set()
    for item in payload:
        if not isinstance(item, str):
            fail(f"blacklist item must be a string: {item!r}")
        name = item.strip()
        validate_app_name(name)
        if name in excluded:
            print(f"WARNING: duplicate blacklist item ignored: {name}", file=sys.stderr)
        excluded.add(name)
    return excluded


def load_customizations() -> dict[str, Path]:
    if not APP_CUSTOMIZATIONS_DIR.exists():
        fail(f"customizations directory does not exist: {APP_CUSTOMIZATIONS_DIR}")
    if not APP_CUSTOMIZATIONS_DIR.is_dir():
        fail(f"customizations path is not a directory: {APP_CUSTOMIZATIONS_DIR}")

    customizations: dict[str, Path] = {}
    for script in sorted(APP_CUSTOMIZATIONS_DIR.iterdir()):
        if script.suffix not in CUSTOMIZATION_RUNNERS:
            continue
        if script.is_symlink() or not script.is_file():
            fail(f"customization must be a regular file: {script}")

        app = script.stem
        validate_app_name(app)
        if app in customizations:
            fail(f"multiple customizations configured for app: {app}")
        customizations[app] = script

    return customizations


def list_apps(ref: str, *, required: bool) -> set[str]:
    tree = f"{ref}:{APP_DIR}"
    probe = run(["git", "cat-file", "-t", tree], check=False)
    if probe.returncode != 0:
        if required:
            fail(f"cannot read upstream app directory: {tree}")
        return set()

    if probe.stdout.strip() != "tree":
        fail(f"upstream app path is not a directory: {tree}")

    result = run(["git", "ls-tree", "-d", "-z", "--name-only", tree])
    apps: set[str] = set()
    for item in result.stdout.split("\0"):
        if not item:
            continue
        name = item.rstrip("/").rsplit("/", 1)[-1]
        validate_app_name(name)
        apps.add(name)
    return apps


def tree_hash(ref: str, app: str) -> str | None:
    result = run(
        ["git", "rev-parse", "--verify", f"{ref}:{APP_DIR}/{app}"],
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def sync_app(app: str, upstream_ref: str) -> None:
    path = Path(APP_DIR) / app
    remove_path(path)
    run(["git", "checkout", upstream_ref, "--", path.as_posix()])


def apply_customizations(
    apps: list[str],
    customizations: dict[str, Path],
) -> None:
    for app in apps:
        script = customizations[app]
        app_path = Path(APP_DIR) / app
        if not app_path.is_dir():
            fail(f"cannot customize missing app directory: {app_path}")

        runner = CUSTOMIZATION_RUNNERS[script.suffix]
        print(f"Applying customization for {app}: {script}", flush=True)
        run([*runner, script.as_posix(), app_path.as_posix()])


def app_differs_from(ref: str, app: str) -> bool:
    path = (Path(APP_DIR) / app).as_posix()
    result = run(
        ["git", "diff", "--quiet", ref, "--", path],
        check=False,
    )
    if result.returncode == 1:
        return True
    if result.returncode != 0:
        fail(f"git diff failed with exit code {result.returncode}")

    untracked = run(
        ["git", "ls-files", "--others", "--exclude-standard", "--", path]
    )
    return bool(untracked.stdout.strip())


def code_span(value: str) -> str:
    return f"<code>{html.escape(value)}</code>"


def write_summary(
    *,
    upstream_sha: str,
    upstream_apps: set[str],
    excluded: set[str],
    added: list[str],
    updated: list[str],
    removed: list[str],
    customizations: dict[str, Path],
    customized: list[str],
    unmatched_customizations: list[str],
    customizations_applied: bool,
) -> None:
    output = Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") \
        if os.environ.get("GITHUB_STEP_SUMMARY") else None
    if output is None:
        return

    effective_excluded = sorted(upstream_apps & excluded)
    unknown_excluded = sorted(excluded - upstream_apps)

    try:
        output.write("## 上游应用同步结果\n\n")
        if DRY_RUN:
            output.write("> **DRY RUN**：仅分析，没有修改、提交或推送。\n\n")
        output.write(f"- 上游仓库：{UPSTREAM_REPO}\n")
        output.write(f"- 上游分支：`{UPSTREAM_BRANCH}`\n")
        output.write(f"- 上游提交：`{upstream_sha}`\n")
        output.write(f"- 上游应用总数：{len(upstream_apps)}\n")
        output.write(f"- 黑名单条目：{len(excluded)}\n")
        output.write(f"- 实际排除：{len(effective_excluded)}\n")
        output.write(
            f"- 自定义脚本：配置 {len(customizations)} / 匹配 {len(customized)}\n"
        )
        output.write(
            f"- 本次变更：新增 {len(added)} / 更新 {len(updated)} / 移除 {len(removed)}\n\n"
        )

        for title, apps in (
            ("新增应用", added),
            ("更新应用", updated),
            ("移除应用", removed),
        ):
            if apps:
                output.write(f"### {title}\n\n")
                for app in apps:
                    output.write(f"- {code_span(app)}\n")
                output.write("\n")

        if customized:
            action = "已应用" if customizations_applied else "DRY RUN 计划应用"
            output.write(f"### 自定义处理（{action}）\n\n")
            for app in customized:
                output.write(f"- {code_span(app)}：{customizations[app]}\n")
            output.write("\n")

        if unmatched_customizations:
            output.write("### 未匹配到上游应用的自定义脚本\n\n")
            for app in unmatched_customizations:
                output.write(f"- {code_span(app)}\n")
            output.write("\n")

        if unknown_excluded:
            output.write("### 黑名单中不存在于上游的名称\n\n")
            for app in unknown_excluded:
                output.write(f"- {code_span(app)}\n")
            output.write("\n")

        if not (added or updated or removed) and not customized:
            output.write("没有检测到需要同步的变更。\n")
    finally:
        output.close()


def compact_list(apps: list[str], limit: int = 20) -> str:
    if len(apps) <= limit:
        return ", ".join(apps)
    return ", ".join(apps[:limit]) + f" 等共 {len(apps)} 个"


def commit_and_push(
    *,
    upstream_sha: str,
    added: list[str],
    updated: list[str],
    removed: list[str],
) -> None:
    run(["git", "add", "-A", "--", APP_DIR])
    diff = run(["git", "diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        print("No staged changes; skip commit and push.")
        return
    if diff.returncode != 1:
        fail(f"git diff failed with exit code {diff.returncode}")

    run(["git", "config", "user.name", "github-actions[bot]"])
    run(
        [
            "git",
            "config",
            "user.email",
            "github-actions[bot]@users.noreply.github.com",
        ]
    )

    title = (
        "chore: sync upstream apps "
        f"({len(added)} added, {len(updated)} updated, {len(removed)} removed)"
    )
    body_parts = [f"Upstream: {UPSTREAM_REPO}@{upstream_sha}"]
    if added:
        body_parts.append(f"Added: {compact_list(added)}")
    if updated:
        body_parts.append(f"Updated: {compact_list(updated)}")
    if removed:
        body_parts.append(f"Removed: {compact_list(removed)}")

    run(["git", "commit", "-m", title, "-m", "\n".join(body_parts)])
    run(["git", "push", "origin", f"HEAD:refs/heads/{TARGET_BRANCH}"])
    print("Synchronization committed and pushed.")


def ensure_clean_worktree() -> None:
    result = run(["git", "status", "--porcelain", "--untracked-files=all"])
    if result.stdout.strip():
        fail("worktree is not clean; refusing to overwrite local changes")


def main() -> None:
    excluded = load_excluded()
    customizations = load_customizations()
    print(f"Blacklist: {sorted(excluded)}")
    print(f"Customizations: {sorted(customizations)}")

    if not DRY_RUN:
        ensure_clean_worktree()

    upstream_ref = f"refs/remotes/upstream/{UPSTREAM_BRANCH}"
    run(
        [
            "git",
            "fetch",
            "--no-tags",
            "--depth=1",
            UPSTREAM_REPO,
            f"+refs/heads/{UPSTREAM_BRANCH}:{upstream_ref}",
        ]
    )
    upstream_sha = run(["git", "rev-parse", upstream_ref]).stdout.strip()

    upstream_apps = list_apps(upstream_ref, required=True)
    if not upstream_apps:
        fail("upstream app list is empty; refusing destructive synchronization")

    local_apps = list_apps("HEAD", required=False)
    target_apps = upstream_apps - excluded
    if not target_apps and not ALLOW_EMPTY_TARGET:
        fail("target app list is empty; set ALLOW_EMPTY_TARGET=1 only if intentional")

    added: list[str] = []
    upstream_updated: list[str] = []
    for app in sorted(target_apps):
        upstream_hash = tree_hash(upstream_ref, app)
        if upstream_hash is None:
            fail(f"cannot read upstream app tree: {APP_DIR}/{app}")

        local_hash = tree_hash("HEAD", app) if app in local_apps else None
        if local_hash is None:
            added.append(app)
        elif local_hash != upstream_hash:
            upstream_updated.append(app)

    removed = sorted(local_apps - target_apps)
    customized = sorted(target_apps & customizations.keys())
    unmatched_customizations = sorted(customizations.keys() - target_apps)
    for app in unmatched_customizations:
        print(
            f"WARNING: customization configured for missing or excluded app: {app}",
            file=sys.stderr,
        )

    if not DRY_RUN:
        for app in sorted(set(added + upstream_updated + customized)):
            sync_app(app, upstream_ref)
        apply_customizations(customized, customizations)
        for app in removed:
            remove_path(Path(APP_DIR) / app)

        updated = [
            app
            for app in sorted(set(upstream_updated + customized) - set(added))
            if app_differs_from("HEAD", app)
        ]
        customizations_applied = True
    else:
        updated = upstream_updated
        customizations_applied = False

    write_summary(
        upstream_sha=upstream_sha,
        upstream_apps=upstream_apps,
        excluded=excluded,
        added=added,
        updated=updated,
        removed=removed,
        customizations=customizations,
        customized=customized,
        unmatched_customizations=unmatched_customizations,
        customizations_applied=customizations_applied,
    )

    if DRY_RUN:
        print("Dry run completed; no working-tree or repository changes were made.")
        return

    commit_and_push(
        upstream_sha=upstream_sha,
        added=added,
        updated=updated,
        removed=removed,
    )


if __name__ == "__main__":
    main()
