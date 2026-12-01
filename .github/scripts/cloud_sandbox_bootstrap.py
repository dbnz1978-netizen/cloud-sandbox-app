from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST_NAME = "INSTALLATION_MANIFEST.json"
DISTRIBUTION_MANIFEST_NAME = "DISTRIBUTION_MANIFEST.json"
VERSION_NAME = "VERSION.json"
OUTPUT_DIR_NAME = "cloud-sandbox-output/bootstrap-install"
BOOTSTRAP_WORKFLOW = ".github/workflows/cloud-sandbox-bootstrap.yml"
EXCLUDED_PARTS = {".git", "__pycache__", ".venv", "venv", "cloud-sandbox-output", "cloud-sandbox-inputs", "control-output"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".sqlite", ".sqlite3", ".db"}


class BootstrapError(RuntimeError):
    pass


def run_git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(root), *args], text=True, encoding="utf-8",
        errors="replace", capture_output=True, check=False,
    )
    if check and result.returncode:
        raise BootstrapError(
            f"git {' '.join(args)} failed ({result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def safe_relative_path(raw: str) -> PurePosixPath:
    normalized = raw.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (
        not normalized or normalized.startswith("/") or "//" in normalized
        or (len(normalized) >= 2 and normalized[1] == ":")
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
        or path.is_absolute()
    ):
        raise BootstrapError(f"Unsafe source path rejected: {raw!r}")
    return path


def safe_target_path(root: Path, relative: str) -> Path:
    rel = safe_relative_path(relative)
    candidate = root.joinpath(*rel.parts)
    if not candidate.resolve(strict=False).is_relative_to(root.resolve()):
        raise BootstrapError(f"Target path escapes repository root: {relative!r}")
    return candidate


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path, description: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise BootstrapError(f"Cannot read {description} ({path}): {exc}") from exc
    if not isinstance(value, dict):
        raise BootstrapError(f"{description} must be a JSON object.")
    return value


def collect_source_files(source_root: Path) -> list[tuple[str, Path, str]]:
    result = run_git(source_root, "ls-files", "-z")
    entries: list[tuple[str, Path, str]] = []
    for raw in result.stdout.split("\0"):
        if not raw:
            continue
        relative = safe_relative_path(raw)
        if relative.as_posix() in {
            ".github/workflows/publish-distribution.yml",
            ".github/scripts/publish_cloud_sandbox_distribution.py",
            ".github/distribution/README.md",
            "docs/PUBLISH_TO_DISTRIBUTION_RU.md",
        }:
            continue  # Maintainer-only publishing assets are never installed into target repositories.
        if set(relative.parts) & EXCLUDED_PARTS or relative.suffix.lower() in EXCLUDED_SUFFIXES:
            continue
        if relative.name == MANIFEST_NAME:
            continue  # Generated separately for each installed repository.
        source_path = source_root.joinpath(*relative.parts)
        if source_path.is_symlink() or not source_path.resolve().is_relative_to(source_root.resolve()):
            raise BootstrapError(f"Symbolic links or paths outside the source are not allowed: {raw}")
        if not source_path.is_file():
            raise BootstrapError(f"Tracked package entry is not a regular file: {raw}")
        entries.append((relative.as_posix(), source_path, sha256_file(source_path)))
    if not entries:
        raise BootstrapError("The source package contains no tracked files.")
    return sorted(entries, key=lambda item: item[0].casefold())



def verify_distribution_manifest(
    source_root: Path,
    entries: list[tuple[str, Path, str]],
    expected_repository: str,
    expected_branch: str,
    source_version: dict[str, Any],
) -> None:
    manifest_path = source_root / DISTRIBUTION_MANIFEST_NAME
    if not manifest_path.exists():
        return  # Compatibility with the first candidate snapshot before manifest publication.
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise BootstrapError("DISTRIBUTION_MANIFEST.json is not a regular file.")
    payload = load_json(manifest_path, DISTRIBUTION_MANIFEST_NAME)
    if payload.get("schema") != "cloud-agent-cloud-sandbox.distribution-manifest":
        raise BootstrapError("DISTRIBUTION_MANIFEST.json has an unknown schema.")
    if payload.get("distribution_repository") != expected_repository:
        raise BootstrapError("Distribution manifest repository does not match the configured source.")
    if payload.get("distribution_branch") != expected_branch:
        raise BootstrapError("Distribution manifest branch does not match the configured source.")
    if payload.get("version") != source_version.get("version"):
        raise BootstrapError("Distribution manifest version does not match VERSION.json.")
    expected_files = payload.get("files")
    if not isinstance(expected_files, dict):
        raise BootstrapError("Distribution manifest files map is invalid.")

    actual_files = {
        path: digest
        for path, _source_path, digest in entries
        if path != DISTRIBUTION_MANIFEST_NAME
    }
    normalized_expected: dict[str, str] = {}
    for raw_path, raw_digest in expected_files.items():
        relative = safe_relative_path(str(raw_path)).as_posix()
        digest = str(raw_digest).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise BootstrapError(f"Distribution manifest has an invalid SHA-256 value for {relative}.")
        normalized_expected[relative] = digest

    if set(normalized_expected) != set(actual_files):
        missing = sorted(set(normalized_expected) - set(actual_files))
        unexpected = sorted(set(actual_files) - set(normalized_expected))
        raise BootstrapError(
            f"Distribution manifest file list mismatch; missing={missing}; unexpected={unexpected}"
        )
    mismatches = sorted(
        path for path, digest in normalized_expected.items()
        if actual_files.get(path) != digest
    )
    if mismatches:
        raise BootstrapError(f"Distribution SHA-256 verification failed for: {mismatches}")

def load_previous_manifest(target_root: Path) -> dict[str, Any] | None:
    path = target_root / MANIFEST_NAME
    if not path.exists():
        return None
    manifest = load_json(path, "previous installation manifest")
    if manifest.get("schema") != "cloud-agent-cloud-sandbox.installation-manifest":
        raise BootstrapError(f"{MANIFEST_NAME} has an unknown schema; no files were changed.")
    if not isinstance(manifest.get("files"), dict):
        raise BootstrapError(f"{MANIFEST_NAME} has no valid files map.")
    return manifest


def load_source_version(source_root: Path) -> dict[str, Any]:
    metadata = load_json(source_root / VERSION_NAME, VERSION_NAME)
    if not isinstance(metadata.get("version"), str) or not metadata["version"].strip():
        raise BootstrapError(f"{VERSION_NAME} must contain a non-empty version.")
    return metadata


def write_report(output_dir: Path, report: dict[str, Any]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely stage a Cloud Sandbox installation or update.")
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--target-root", default=Path.cwd(), type=Path)
    parser.add_argument("--source-repository", required=True)
    parser.add_argument("--source-branch", required=True)
    parser.add_argument("--dry-run", action="store_true", help="Prepare files without pushing a branch.")
    args = parser.parse_args()

    source_root = args.source_root.resolve()
    target_root = args.target_root.resolve()
    output_dir = target_root / OUTPUT_DIR_NAME
    report: dict[str, Any] = {
        "status": "running", "source_repository": args.source_repository,
        "source_branch": args.source_branch,
        "target_repository": os.environ.get("GITHUB_REPOSITORY", "local"),
        "target_branch": os.environ.get("GITHUB_REF_NAME", "local"),
        "dry_run": args.dry_run, "conflicts": [], "preserved_user_files": [],
        "user_removed_files": [], "deleted_obsolete_files": [],
        "source_commit": None, "version": None, "changed_files": [],
        "pull_request_url": None, "notes": [],
    }

    try:
        if not source_root.is_dir() or not target_root.is_dir():
            raise BootstrapError("Source and target directories must both exist.")
        current_branch = os.environ.get("GITHUB_REF_NAME")
        if current_branch and current_branch != "main":
            raise BootstrapError(f"Run this installer from main, not {current_branch!r}.")
        if run_git(target_root, "rev-parse", "--show-toplevel").stdout.strip() != str(target_root):
            raise BootstrapError("The target directory is not the root of a Git repository.")

        source_commit = run_git(source_root, "rev-parse", "HEAD").stdout.strip()
        if len(source_commit) != 40 or any(ch not in "0123456789abcdef" for ch in source_commit.lower()):
            raise BootstrapError("Could not determine the immutable source commit SHA.")
        version = load_source_version(source_root)
        previous = load_previous_manifest(target_root)
        report["source_commit"] = source_commit
        report["version"] = version["version"]

        # Verify the fetched distribution snapshot before any early-return path.
        source_files = collect_source_files(source_root)
        verify_distribution_manifest(source_root, source_files, args.source_repository, args.source_branch, version)

        if previous:
            old_source = previous.get("source", {})
            if isinstance(old_source, dict) and old_source.get("commit") == source_commit:
                report["status"] = "up_to_date"
                report["notes"].append("The installed source commit is already current.")
                write_report(output_dir, report)
                print("CLOUD_SANDBOX_BOOTSTRAP=UP_TO_DATE")
                return 0

        source_paths = {path for path, _, _ in source_files}
        previous_files = previous.get("files", {}) if previous else {}
        if not isinstance(previous_files, dict):
            raise BootstrapError("The previous manifest files field is invalid.")

        operations: list[tuple[str, Path | None, str]] = []
        conflicts: list[dict[str, str]] = []
        preserved: list[str] = []
        user_removed: list[str] = []
        deleted_obsolete: list[str] = []
        installed_hashes: dict[str, str] = {}

        for relative, source_path, source_hash in source_files:
            destination = safe_target_path(target_root, relative)
            previous_entry = previous_files.get(relative)
            previous_hash = previous_entry.get("sha256") if isinstance(previous_entry, dict) else previous_entry
            if not isinstance(previous_hash, str):
                previous_hash = None

            if not destination.exists():
                if previous and previous_hash:
                    user_removed.append(relative)
                    installed_hashes[relative] = previous_hash
                else:
                    operations.append(("copy", source_path, relative))
                    installed_hashes[relative] = source_hash
                continue

            if not destination.is_file() or destination.is_symlink():
                conflicts.append({"path": relative, "reason": "Destination exists but is not a regular file."})
                continue

            destination_hash = sha256_file(destination)
            if destination_hash == source_hash:
                installed_hashes[relative] = source_hash
                continue

            if previous is None:
                if relative == BOOTSTRAP_WORKFLOW:
                    operations.append(("copy", source_path, relative))
                    installed_hashes[relative] = source_hash
                else:
                    conflicts.append({"path": relative, "reason": "A different file already exists at this package path."})
                continue

            if previous_hash is None:
                conflicts.append({"path": relative, "reason": "This path is not managed by the previous installation; refusing to overwrite it."})
            elif destination_hash == previous_hash:
                operations.append(("copy", source_path, relative))
                installed_hashes[relative] = source_hash
            elif source_hash == previous_hash:
                preserved.append(relative)
                installed_hashes[relative] = previous_hash
            else:
                conflicts.append({"path": relative, "reason": "Both the user copy and upstream package changed since the previous installation."})

        if previous:
            for relative, previous_entry in previous_files.items():
                if relative in source_paths:
                    continue
                previous_hash = previous_entry.get("sha256") if isinstance(previous_entry, dict) else previous_entry
                if not isinstance(previous_hash, str):
                    continue
                destination = safe_target_path(target_root, relative)
                if not destination.exists():
                    continue
                if destination.is_file() and not destination.is_symlink() and sha256_file(destination) == previous_hash:
                    operations.append(("delete", None, relative))
                    deleted_obsolete.append(relative)
                else:
                    conflicts.append({"path": relative, "reason": "Upstream removed this file, but the local copy has changes; it was not deleted."})

        if conflicts:
            report["status"] = "conflict"
            report["conflicts"] = conflicts
            report["preserved_user_files"] = sorted(preserved)
            report["user_removed_files"] = sorted(user_removed)
            report["notes"].append("No repository files were changed. Resolve conflicts and rerun the workflow.")
            write_report(output_dir, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print("::error::Cloud Sandbox installation/update stopped because of file conflicts.")
            return 2

        required = {BOOTSTRAP_WORKFLOW, ".github/workflows/cloud-sandbox-setup-check.yml",
                    "sandbox/setup_preflight.py", "README.md", "CHATGPT_INSTRUCTIONS.md"}
        missing_required = sorted(required - source_paths)
        if missing_required:
            raise BootstrapError(f"The source package is incomplete; missing: {missing_required}")

        changed: list[str] = []
        for operation, source_path, relative in operations:
            destination = safe_target_path(target_root, relative)
            if operation == "copy":
                assert source_path is not None
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_path, destination)
            elif operation == "delete":
                destination.unlink()
            changed.append(relative)

        installation_manifest = {
            "schema": "cloud-agent-cloud-sandbox.installation-manifest",
            "manifest_version": 1,
            "installed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": {"repository": args.source_repository, "branch": args.source_branch,
                       "commit": source_commit, "version": version["version"],
                       "channel": version.get("channel", "candidate")},
            "files": {path: {"sha256": digest} for path, digest in sorted(installed_hashes.items())},
            "preserved_user_files": sorted(preserved), "user_removed_files": sorted(user_removed),
            "deleted_obsolete_files": sorted(deleted_obsolete),
        }
        manifest_path = target_root / MANIFEST_NAME
        manifest_path.write_text(json.dumps(installation_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        changed.append(MANIFEST_NAME)

        output_dir.mkdir(parents=True, exist_ok=True)
        prepared_root = output_dir / "prepared-files"
        if prepared_root.exists():
            shutil.rmtree(prepared_root)
        prepared_root.mkdir(parents=True)
        for relative, source_path, _ in source_files:
            staged = prepared_root.joinpath(*safe_relative_path(relative).parts)
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, staged)
        shutil.copy2(manifest_path, prepared_root / MANIFEST_NAME)

        report["changed_files"] = sorted(set(changed))
        report["preserved_user_files"] = sorted(preserved)
        report["user_removed_files"] = sorted(user_removed)
        report["deleted_obsolete_files"] = sorted(deleted_obsolete)
        for relative in report["changed_files"]:
            run_git(target_root, "add", "-A", "--", relative)
        staged_diff = run_git(target_root, "diff", "--cached", "--quiet", check=False)
        if staged_diff.returncode == 0:
            report["status"] = "up_to_date"
            report["notes"].append("No file differences remain after comparison.")
            write_report(output_dir, report)
            print("CLOUD_SANDBOX_BOOTSTRAP=UP_TO_DATE")
            return 0
        if staged_diff.returncode != 1:
            raise BootstrapError(f"Could not inspect staged changes: {staged_diff.stderr}")

        if args.dry_run:
            report["status"] = "dry_run_prepared"
            report["notes"].append("Dry run completed; no branch was pushed.")
            write_report(output_dir, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print("CLOUD_SANDBOX_BOOTSTRAP=DRY_RUN_SUCCESS")
            return 0

        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            raise BootstrapError("No installation token is available (GH_TOKEN/GITHUB_TOKEN).")
        run_git(target_root, "config", "user.name", "github-actions[bot]")
        run_git(target_root, "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        branch = (f"cloud-sandbox/install-{source_commit[:12]}-"
                  f"{os.environ.get('GITHUB_RUN_ID', 'local')}-"
                  f"{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}")
        run_git(target_root, "switch", "-c", branch)
        run_git(target_root, "commit", "-m", f"Install/update Cloud Sandbox {version['version']} ({source_commit[:12]})")
        auth = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        push = subprocess.run(
            ["git", "-C", str(target_root), "-c",
             f"http.https://github.com/.extraheader=AUTHORIZATION: basic {auth}",
             "push", "origin", branch],
            text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
        )
        if push.returncode:
            report["status"] = "push_blocked"
            report["branch"] = branch
            report["push_error"] = (push.stderr or push.stdout).strip()[-4000:]
            report["notes"].append(
                "Files are prepared in the workflow artifact, but GitHub rejected the branch push. "
                "Check Contents: write and Workflows: write on CLOUD_SANDBOX_INSTALL_TOKEN."
            )
            write_report(output_dir, report)
            print("::error::GitHub rejected the installation branch. See the report artifact.")
            print(report["notes"][-1])
            return 3

        repository = os.environ.get("GITHUB_REPOSITORY", "")
        report["branch"] = branch
        report["branch_url"] = f"https://github.com/{repository}/tree/{branch}" if repository else None
        title = f"Cloud Sandbox: install/update {version['version']}"
        body = (
            "## Cloud Sandbox installation/update\n\n"
            f"- Source: {args.source_repository}@{args.source_branch}\n"
            f"- Source commit: {source_commit}\n"
            f"- Package version: {version['version']}\n"
            f"- Updated/added/deleted files: {len(report['changed_files'])}\n"
            f"- User-modified files preserved: {len(preserved)}\n\n"
            "The installer does not change main directly. Review the diff and merge when ready. "
            "After merge, confirm that Cloud sandbox - First install and readiness check passes.\n"
        )
        gh = shutil.which("gh")
        if gh:
            pr = subprocess.run(
                [gh, "pr", "create", "--base", "main", "--head", branch, "--title", title, "--body", body],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
                env={**os.environ, "GH_TOKEN": token},
            )
            if pr.returncode == 0:
                report["pull_request_url"] = pr.stdout.strip().splitlines()[-1]
                report["status"] = "pull_request_created"
            else:
                report["status"] = "branch_pushed_pr_manual"
                report["pr_error"] = (pr.stderr or pr.stdout).strip()[-3000:]
                report["notes"].append("The update branch was pushed, but automatic Pull Request creation was blocked. Open it manually.")
                print("::warning::Branch was pushed; create the Pull Request manually.")
        else:
            report["status"] = "branch_pushed_pr_manual"
            report["notes"].append("GitHub CLI is not installed; open the Pull Request manually.")

        write_report(output_dir, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"CLOUD_SANDBOX_BOOTSTRAP={report['status'].upper()}")
        return 0

    except BootstrapError as exc:
        report["status"] = "failed"
        report["error"] = str(exc)
        write_report(output_dir, report)
        print(f"::error::{exc}")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
        write_report(output_dir, report)
        print(f"::error::{report['error']}")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
