#!/usr/bin/env python3

import argparse
import base64
import getpass
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


GITHUB_API_URL = "https://api.github.com"
GITHUB_MAX_FILE_SIZE = 100 * 1024 * 1024
GITHUB_WARN_FILE_SIZE = 50 * 1024 * 1024


class CliError(Exception):
    """A user-facing error."""


class FolderJob:
    def __init__(self, link, folder_id, repo_name, folder_name=None):
        self.link = link
        self.folder_id = folder_id
        self.repo_name = repo_name
        self.folder_name = folder_name


class GitHubClient:
    def __init__(self, token, api_url=GITHUB_API_URL):
        self.token = token
        self.api_url = api_url.rstrip("/")

    def request(
        self,
        method,
        path,
        data=None,
        ok_statuses=(200, 201, 204),
    ):
        body = None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "gdrive-to-github-cli",
        }
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(
            f"{self.api_url}{path}", data=body, headers=headers, method=method
        )

        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read().decode("utf-8")
                payload = json.loads(raw) if raw else None
                return response.status, payload
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            payload = None
            try:
                payload = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                payload = {"message": raw}

            if exc.code in ok_statuses:
                return exc.code, payload

            message = payload.get("message") if isinstance(payload, dict) else raw
            raise CliError(f"GitHub API {method} {path} failed: {exc.code} {message}")
        except urllib.error.URLError as exc:
            raise CliError(f"Could not reach GitHub API: {exc.reason}") from exc

    def current_user(self):
        _, payload = self.request("GET", "/user")
        if not payload or "login" not in payload:
            raise CliError("GitHub did not return the current user login.")
        return str(payload["login"])

    def get_repo(self, owner, repo):
        path = f"/repos/{quote_path(owner)}/{quote_path(repo)}"
        status, payload = self.request("GET", path, ok_statuses=(200, 404))
        if status == 404:
            return None
        return payload

    def create_repo(
        self,
        owner,
        current_user,
        repo,
        private,
        description,
    ):
        if owner == current_user:
            path = "/user/repos"
        else:
            path = f"/orgs/{quote_path(owner)}/repos"

        _, payload = self.request(
            "POST",
            path,
            {
                "name": repo,
                "private": private,
                "description": description,
                "auto_init": False,
            },
        )
        if not payload:
            raise CliError("GitHub repository was created, but no repository payload was returned.")
        return payload


def quote_path(value):
    return urllib.parse.quote(value, safe="")


def supports_color():
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def style(text, code=None, bold=False, dim=False):
    if not supports_color():
        return text

    codes = []
    if bold:
        codes.append("1")
    if dim:
        codes.append("2")
    if code:
        codes.append(code)
    if not codes:
        return text
    return "\033[" + ";".join(codes) + "m" + text + "\033[0m"


def clear_line():
    if sys.stdout.isatty():
        width = shutil.get_terminal_size((80, 20)).columns
        sys.stdout.write("\r" + (" " * max(width - 1, 1)) + "\r")
        sys.stdout.flush()


class Spinner:
    def __init__(self, message, final_message=None):
        self.message = message
        self.final_message = final_message
        self._stop = threading.Event()
        self._thread = None
        self._started_at = None
        self.enabled = sys.stdout.isatty()

    def __enter__(self):
        self._started_at = time.time()
        if not self.enabled:
            print_info(f"{self.message}...")
            return self

        self._thread = threading.Thread(target=self._spin)
        self._thread.daemon = True
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        elapsed = time.time() - self._started_at if self._started_at else 0
        if self.enabled:
            self._stop.set()
            if self._thread:
                self._thread.join()
            clear_line()

        if exc_type is None and self.final_message:
            print_success(f"{self.final_message} ({elapsed:.1f}s)")
        return False

    def _spin(self):
        frames = "|/-\\"
        index = 0
        while not self._stop.is_set():
            elapsed = time.time() - self._started_at if self._started_at else 0
            text = f"{frames[index % len(frames)]} {self.message} ({elapsed:.0f}s)"
            sys.stdout.write("\r" + style(text, "36"))
            sys.stdout.flush()
            index += 1
            time.sleep(0.12)


def print_header(title, subtitle=None):
    print()
    print(style(title, "36", bold=True))
    if subtitle:
        print(style(subtitle, dim=True))


def print_step(message):
    print()
    print(style("==> ", "36", bold=True) + style(message, bold=True))


def print_info(message):
    print(f"  {style('-', dim=True)} {message}")


def print_detail(label, value):
    print(f"  {style(label + ':', '36')} {value}")


def print_command(message):
    print(f"  {style('$', dim=True)} {style(message, dim=True)}")


def print_success(message):
    print(f"  {style('OK', '32', bold=True)} {message}")


def print_warning(message):
    print(style(f"Warning: {message}", "33"), flush=True)


def fail(message):
    raise CliError(message)


def split_links(values):
    links = []
    for value in values:
        normalized = value.replace(",", "\n")
        for line in normalized.splitlines():
            item = line.strip()
            if item:
                links.append(item)
    return links


def parse_google_drive_folder_id(link):
    text = link.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", text):
        return text

    parsed = urllib.parse.urlparse(text)
    query = urllib.parse.parse_qs(parsed.query)
    if "id" in query and query["id"]:
        return query["id"][0]

    patterns = (
        r"/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]+)",
        r"/folders/([A-Za-z0-9_-]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, parsed.path)
        if match:
            return match.group(1)

    fail(f"Could not find a Google Drive folder ID in: {link}")


def default_repo_name(folder_id, index):
    return slugify_repo_name(f"gdrive-folder-{index}-{folder_id[:8]}")


def slugify_repo_name(value):
    value = value.strip()
    if value.endswith(".git"):
        value = value[:-4]
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value)
    value = re.sub(r"-{2,}", "-", value)
    value = value.strip(" .-_")
    if not value:
        fail("Repository name cannot be empty.")
    if len(value) > 100:
        fail(f"Repository name is too long: {value}")
    return value


def unique_repo_name(base_name, seen_repos):
    candidate = base_name
    counter = 2
    while candidate.lower() in seen_repos:
        suffix = f"-{counter}"
        trimmed = base_name[: 100 - len(suffix)].rstrip(" .-_")
        candidate = f"{trimmed}{suffix}"
        counter += 1
    return candidate


def prompt(message, default=None, secret=False):
    suffix = f" [{default}]" if default else ""
    full_message = f"{message}{suffix}: "
    if secret:
        value = getpass.getpass(full_message).strip()
    else:
        value = input(style("? ", "36") + full_message).strip()
    return value or (default or "")


def confirm(message, default=False):
    suffix = "Y/n" if default else "y/N"
    answer = input(style("? ", "36") + f"{message} [{suffix}]: ").strip().lower()
    if not answer:
        return default
    return answer in {"y", "yes"}


def command_exists(name):
    return shutil.which(name) is not None


def require_command(name, install_hint):
    if not command_exists(name):
        fail(f"`{name}` is not installed or not on PATH. {install_hint}")


def shell_join(command):
    return " ".join(shlex.quote(str(part)) for part in command)


def redacted_command(command, redact=()):
    parts = []
    for item in command:
        redacted = item
        for secret in redact:
            if secret:
                redacted = redacted.replace(secret, "***")
        parts.append(redacted)
    return shell_join(parts)


def run(
    command,
    cwd=None,
    env=None,
    dry_run=False,
    redact=(),
):
    printable = redacted_command(command, redact)
    location = f" in {cwd}" if cwd else ""
    if dry_run:
        print_command(f"{printable}{location}")
        return

    if os.environ.get("GDRIVE_TO_GITHUB_VERBOSE"):
        print_command(f"{printable}{location}")

    try:
        subprocess.run(command, cwd=cwd, env=env, check=True)
    except FileNotFoundError as exc:
        fail(f"Command not found: {command[0]}")
    except subprocess.CalledProcessError as exc:
        fail(f"Command failed with exit code {exc.returncode}: {printable}")


def capture(command, cwd=None):
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            check=True,
            universal_newlines=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        fail(f"Command not found: {command[0]}")
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip()
        detail = f": {stderr}" if stderr else ""
        fail(f"Command failed with exit code {exc.returncode}: {shell_join(command)}{detail}")
    return result.stdout


def run_quiet(command):
    try:
        subprocess.run(
            command,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
    except FileNotFoundError:
        fail(f"Command not found: {command[0]}")
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip()
        detail = f": {stderr}" if stderr else ""
        fail(f"Command failed with exit code {exc.returncode}: {shell_join(command)}{detail}")


def get_github_token(non_interactive, dry_run=False):
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token

    if dry_run:
        return "dry-run-token"

    if non_interactive:
        fail("Set GITHUB_TOKEN or GH_TOKEN before running with --yes.")

    token = prompt("GitHub token (not stored)", secret=True)
    if not token:
        fail("A GitHub token is required.")
    return token


def ensure_rclone_remote(remote, dry_run=False):
    if dry_run:
        return

    output = capture(["rclone", "listremotes"])
    remotes = {line.strip().rstrip(":") for line in output.splitlines() if line.strip()}
    if remote not in remotes:
        fail(
            f"rclone remote `{remote}` was not found. Run `rclone config` and create it, "
            "or pass the correct name with --rclone-remote."
        )


def load_rclone_remote_config(remote):
    output = capture(["rclone", "config", "dump"])
    try:
        config = json.loads(output)
    except json.JSONDecodeError as exc:
        raise CliError(f"Could not parse rclone config dump: {exc}") from exc

    remote_config = config.get(remote.rstrip(":"))
    if not isinstance(remote_config, dict):
        return {}
    return remote_config


def get_rclone_access_token(remote):
    remote_config = load_rclone_remote_config(remote)
    token_value = remote_config.get("token")
    if not token_value:
        return None

    if isinstance(token_value, dict):
        token_data = token_value
    else:
        try:
            token_data = json.loads(token_value)
        except json.JSONDecodeError:
            return None

    return token_data.get("access_token")


def fetch_drive_folder_name_with_token(folder_id, access_token):
    query = urllib.parse.urlencode(
        {
            "fields": "name,mimeType",
            "supportsAllDrives": "true",
        }
    )
    url = f"https://www.googleapis.com/drive/v3/files/{quote_path(folder_id)}?{query}"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "gdrive-to-github-cli",
        },
        method="GET",
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403, 404}:
            return None
        raw = exc.read().decode("utf-8", errors="replace")
        raise CliError(f"Google Drive metadata lookup failed: {exc.code} {raw}")
    except urllib.error.URLError as exc:
        raise CliError(f"Could not reach Google Drive API: {exc.reason}") from exc

    if payload.get("mimeType") != "application/vnd.google-apps.folder":
        return None
    return payload.get("name")


def refresh_rclone_drive_token(remote, folder_id):
    remote_path = f"{remote.rstrip(':')}:"
    try:
        run_quiet(["rclone", "about", remote_path])
        return
    except CliError:
        pass

    run_quiet(
        [
            "rclone",
            "lsf",
            "--max-depth",
            "1",
            f"--drive-root-folder-id={folder_id}",
            remote_path,
        ]
    )


def discover_drive_folder_name(folder_id, remote, dry_run=False):
    if dry_run:
        return None

    access_token = get_rclone_access_token(remote)
    if access_token:
        folder_name = fetch_drive_folder_name_with_token(folder_id, access_token)
        if folder_name:
            return folder_name

    refresh_rclone_drive_token(remote, folder_id)
    access_token = get_rclone_access_token(remote)
    if access_token:
        return fetch_drive_folder_name_with_token(folder_id, access_token)

    return None


def read_drive_folder_name(folder_id, remote, dry_run=False):
    if dry_run:
        return None

    return discover_drive_folder_name(folder_id, remote, dry_run=dry_run)


def prompt_for_links():
    print_step("Google Drive links")
    print_info("Paste one folder link per line. Press Enter on a blank line when you are done.")
    links = []
    while True:
        line = input(style("> ", "36")).strip()
        if not line:
            break
        new_links = split_links([line])
        links.extend(new_links)
        if new_links:
            count = len(links)
            label = "link" if count == 1 else "links"
            print_info(f"{count} {label} queued")
    return links


def collect_links(args):
    values = []
    values.extend(args.link or [])

    if args.links_file:
        path = Path(args.links_file)
        if not path.exists():
            fail(f"Links file does not exist: {path}")
        values.append(path.read_text(encoding="utf-8"))

    links = split_links(values)
    if links:
        return links

    if args.yes:
        fail("Provide at least one --link or --links-file when using --yes.")

    links = prompt_for_links()

    if not links:
        fail("No Google Drive folder links were provided.")
    return links


def collect_jobs(args):
    links = collect_links(args)
    repo_names = args.repo_name or []

    if repo_names and len(repo_names) != len(links):
        fail("If you pass --repo-name, pass exactly one --repo-name for each link.")

    jobs = []
    seen_repos = set()
    if not args.dry_run:
        print_step("Reading Google Drive folder details")

    for index, link in enumerate(links, start=1):
        folder_id = parse_google_drive_folder_id(link)
        folder_name = None
        if not args.dry_run:
            try:
                with Spinner(f"Fetching folder name {index}/{len(links)}") as spinner:
                    folder_name = read_drive_folder_name(
                        folder_id,
                        args.rclone_remote,
                        dry_run=args.dry_run,
                    )
                    if folder_name:
                        spinner.final_message = f"Drive folder: {folder_name}"
            except CliError as exc:
                print_warning(f"Could not read Google Drive folder name for {folder_id}: {exc}")

        fallback_name = default_repo_name(folder_id, index)
        try:
            default_name = slugify_repo_name(folder_name) if folder_name else fallback_name
        except CliError:
            default_name = fallback_name
        default_name = unique_repo_name(default_name, seen_repos)

        if repo_names:
            repo_name = slugify_repo_name(repo_names[index - 1])
        elif args.yes:
            repo_name = default_name
        else:
            repo_name = slugify_repo_name(
                prompt(f"Repository name for folder {index}", default=default_name)
            )
        if folder_name:
            print_detail("Repo", repo_name)

        if repo_name.lower() in seen_repos:
            fail(f"Duplicate repository name in this run: {repo_name}")
        seen_repos.add(repo_name.lower())
        jobs.append(
            FolderJob(
                link=link,
                folder_id=folder_id,
                repo_name=repo_name,
                folder_name=folder_name,
            )
        )
    return jobs


def download_drive_folder(
    job,
    destination,
    remote,
    export_formats,
    overwrite,
    dry_run,
):
    if destination.exists() and any(destination.iterdir()):
        if overwrite:
            print_info(f"Removing existing download directory: {destination}")
            if not dry_run:
                shutil.rmtree(destination)
        else:
            fail(
                f"Download directory already exists and is not empty: {destination}. "
                "Use --overwrite-download to replace it."
            )

    if not dry_run:
        destination.mkdir(parents=True, exist_ok=True)

    command = [
        "rclone",
        "copy",
        "--progress",
        f"--drive-root-folder-id={job.folder_id}",
        f"--drive-export-formats={export_formats}",
        f"{remote}:",
        str(destination),
    ]
    run(command, dry_run=dry_run)

    if not dry_run and not any(destination.iterdir()):
        fail(f"Google Drive folder downloaded no files: {job.link}")


def scan_large_files(root, allow_large_files):
    too_large = []
    warnings = []

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if ".git" in path.parts:
            continue
        size = path.stat().st_size
        if size > GITHUB_MAX_FILE_SIZE:
            too_large.append(path)
        elif size > GITHUB_WARN_FILE_SIZE:
            warnings.append(path)

    for path in warnings:
        print_warning(f"Large file over 50 MB: {path.relative_to(root)}")

    if too_large and not allow_large_files:
        lines = "\n".join(f"  - {path.relative_to(root)}" for path in too_large[:20])
        extra = "" if len(too_large) <= 20 else f"\n  ... and {len(too_large) - 20} more"
        fail(
            "GitHub blocks regular Git pushes with files larger than 100 MB.\n"
            f"{lines}{extra}\n"
            "Remove those files, use Git LFS manually, or rerun with --allow-large-files "
            "if you intentionally want GitHub to reject the push."
        )


def initialize_git_repo(repo_dir, branch, commit_message, dry_run):
    if (repo_dir / ".git").exists():
        fail(f"Download directory already contains a .git folder: {repo_dir}")

    run(["git", "init"], cwd=repo_dir, dry_run=dry_run)
    run(["git", "checkout", "-B", branch], cwd=repo_dir, dry_run=dry_run)
    run(["git", "add", "-A"], cwd=repo_dir, dry_run=dry_run)

    if dry_run:
        run(["git", "commit", "-m", commit_message], cwd=repo_dir, dry_run=True)
        return

    status = capture(["git", "status", "--porcelain"], cwd=repo_dir)
    if not status.strip():
        fail(f"No files were staged for commit in: {repo_dir}")

    run(["git", "commit", "-m", commit_message], cwd=repo_dir)


def configure_origin(repo_dir, remote_url, dry_run):
    if dry_run:
        run(["git", "remote", "add", "origin", remote_url], cwd=repo_dir, dry_run=True)
        return

    remotes = {line.strip() for line in capture(["git", "remote"], cwd=repo_dir).splitlines()}
    if "origin" in remotes:
        run(["git", "remote", "set-url", "origin", remote_url], cwd=repo_dir)
    else:
        run(["git", "remote", "add", "origin", remote_url], cwd=repo_dir)


def push_repo(repo_dir, branch, token, dry_run):
    auth = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    command = [
        "git",
        "-c",
        f"http.https://github.com/.extraHeader=AUTHORIZATION: Basic {auth}",
        "push",
        "-u",
        "origin",
        branch,
    ]
    run(command, cwd=repo_dir, dry_run=dry_run, redact=(auth,))


def ensure_github_repo(
    client,
    owner,
    current_user,
    job,
    private,
    use_existing,
    yes,
    dry_run,
):
    description = f"Imported from Google Drive folder {job.folder_id}"
    remote_url = f"https://github.com/{owner}/{job.repo_name}.git"

    if dry_run:
        print_info(f"Would create or verify GitHub repo: {owner}/{job.repo_name}")
        return remote_url

    with Spinner(f"Checking GitHub repository {owner}/{job.repo_name}"):
        existing = client.get_repo(owner, job.repo_name)
    if existing:
        if not use_existing:
            if yes or not confirm(f"Repository {owner}/{job.repo_name} exists. Use it anyway?"):
                fail(
                    f"Repository already exists: {owner}/{job.repo_name}. "
                    "Pass --use-existing to reuse it without prompting."
                )
        print_success(f"Using existing repository: {owner}/{job.repo_name}")
        return str(existing.get("clone_url") or remote_url)

    with Spinner(
        f"Creating GitHub repository {owner}/{job.repo_name}",
        final_message=f"Created repository: {owner}/{job.repo_name}",
    ):
        created = client.create_repo(owner, current_user, job.repo_name, private, description)
    if created.get("html_url"):
        print_detail("GitHub", created.get("html_url"))
    return str(created.get("clone_url") or remote_url)


def migrate(args):
    print_header("Google Drive to GitHub", "Move Drive folders into one GitHub repo per folder.")

    if args.dry_run:
        if not command_exists("git"):
            print_warning("git is missing. It will be required for a real migration.")
        if not command_exists("rclone"):
            print_warning("rclone is missing. It will be required for a real migration.")
    else:
        require_command("git", "Install Git and try again.")
        require_command("rclone", "Install rclone, then run `rclone config` to connect Google Drive.")

    token = get_github_token(non_interactive=args.yes, dry_run=args.dry_run)
    client = GitHubClient(token)
    current_user = args.github_owner or "dry-run-user"
    if not args.dry_run:
        with Spinner("Checking GitHub authentication", final_message="GitHub authentication ready"):
            current_user = client.current_user()
        print_detail("GitHub user", current_user)

    owner = args.github_owner or current_user
    if args.dry_run:
        ensure_rclone_remote(args.rclone_remote, dry_run=args.dry_run)
    else:
        with Spinner(
            f"Checking rclone remote `{args.rclone_remote}`",
            final_message=f"rclone remote `{args.rclone_remote}` ready",
        ):
            ensure_rclone_remote(args.rclone_remote, dry_run=args.dry_run)
    jobs = collect_jobs(args)

    default_work_dir = Path(__file__).resolve().parent / ".gdrive-to-github-work"
    work_dir = Path(args.work_dir).expanduser().resolve() if args.work_dir else default_work_dir
    if not args.dry_run:
        work_dir.mkdir(parents=True, exist_ok=True)

    visibility_private = args.visibility == "private"
    print_step("Migration plan")
    print_detail("Folders", len(jobs))
    print_detail("GitHub owner", owner)
    print_detail("Visibility", args.visibility)

    for number, job in enumerate(jobs, start=1):
        repo_dir = work_dir / job.repo_name
        message = args.commit_message or f"Import Google Drive folder {job.folder_id}"

        print_step(f"Folder {number}/{len(jobs)}: {job.repo_name}")
        if job.folder_name:
            print_detail("Drive name", job.folder_name)
        print_detail("Folder ID", job.folder_id)
        print_detail("Local path", repo_dir)

        print_step("Downloading Google Drive folder")
        download_drive_folder(
            job=job,
            destination=repo_dir,
            remote=args.rclone_remote,
            export_formats=args.export_formats,
            overwrite=args.overwrite_download,
            dry_run=args.dry_run,
        )

        if not args.dry_run:
            scan_large_files(repo_dir, allow_large_files=args.allow_large_files)

        print_step("Creating Git commit")
        initialize_git_repo(repo_dir, args.branch, message, dry_run=args.dry_run)

        print_step("Creating GitHub repository")
        remote_url = ensure_github_repo(
            client=client,
            owner=owner,
            current_user=current_user,
            job=job,
            private=visibility_private,
            use_existing=args.use_existing,
            yes=args.yes,
            dry_run=args.dry_run,
        )

        print_step("Pushing to GitHub")
        configure_origin(repo_dir, remote_url, dry_run=args.dry_run)
        push_repo(repo_dir, args.branch, token, dry_run=args.dry_run)

        if args.cleanup:
            print_info(f"Cleaning up local checkout: {repo_dir}")
            if not args.dry_run:
                shutil.rmtree(repo_dir)

    print_step("Done")
    if args.dry_run:
        print_success("Dry run complete. No files, repositories, or commits were changed.")
    else:
        print_success("All requested Google Drive folders have been migrated.")


def doctor(args):
    print_header("Google Drive to GitHub Doctor", "Checks local tools and authentication.")

    print_step("Local tools")
    for name, hint in (
        ("git", "Install Git."),
        ("rclone", "Install rclone and configure a Google Drive remote."),
    ):
        if command_exists(name):
            print_success(f"{name}: found at {shutil.which(name)}")
        else:
            print_warning(f"{name}: missing. {hint}")

    print_step("GitHub token")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        print_success("GitHub token found in environment")
        try:
            with Spinner("Checking GitHub API", final_message="GitHub API ready"):
                user = GitHubClient(token).current_user()
            print_detail("GitHub user", user)
        except CliError as exc:
            print_warning(str(exc))
    else:
        print_warning("GitHub token: missing. Export GITHUB_TOKEN or GH_TOKEN.")

    if command_exists("rclone"):
        print_step("rclone remote")
        try:
            with Spinner(
                f"Checking `{args.rclone_remote}`",
                final_message=f"rclone remote `{args.rclone_remote}` exists",
            ):
                ensure_rclone_remote(args.rclone_remote)
        except CliError as exc:
            print_warning(str(exc))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gdrive_to_github.py",
        description="Migrate Google Drive folders into GitHub repositories.",
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.required = True

    migrate_parser = subparsers.add_parser("migrate", help="Download folders and push them to GitHub")
    migrate_parser.add_argument(
        "-l",
        "--link",
        action="append",
        help="Google Drive folder link or folder ID. Repeat for multiple folders.",
    )
    migrate_parser.add_argument("--links-file", help="Text file containing folder links or IDs.")
    migrate_parser.add_argument(
        "-r",
        "--repo-name",
        action="append",
        help="Repository name. Repeat once for each link.",
    )
    migrate_parser.add_argument(
        "-o",
        "--github-owner",
        help="GitHub user or organization that will own the repositories. Defaults to the token user.",
    )
    migrate_parser.add_argument(
        "--visibility",
        choices=("private", "public"),
        default="private",
        help="Visibility for newly created repositories. Default: private.",
    )
    migrate_parser.add_argument(
        "--rclone-remote",
        default=os.environ.get("GDRIVE_RCLONE_REMOTE", "drive"),
        help="Configured rclone Google Drive remote name. Default: drive.",
    )
    migrate_parser.add_argument(
        "--work-dir",
        default=None,
        help="Where folders are downloaded and committed. Default: script directory/.gdrive-to-github-work.",
    )
    migrate_parser.add_argument("--branch", default="main", help="Branch to create and push. Default: main.")
    migrate_parser.add_argument("--commit-message", help="Commit message to use for every imported folder.")
    migrate_parser.add_argument(
        "--export-formats",
        default="docx,xlsx,pptx,pdf",
        help="rclone export formats for Google Docs files. Default: docx,xlsx,pptx,pdf.",
    )
    migrate_parser.add_argument(
        "--use-existing",
        action="store_true",
        help="Reuse a GitHub repository if it already exists.",
    )
    migrate_parser.add_argument(
        "--overwrite-download",
        action="store_true",
        help="Replace an existing non-empty local download directory for a repo.",
    )
    migrate_parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Delete each local checkout after a successful push.",
    )
    migrate_parser.add_argument(
        "--allow-large-files",
        action="store_true",
        help="Skip the local 100 MB GitHub file-size guard.",
    )
    migrate_parser.add_argument("-y", "--yes", action="store_true", help="Run without interactive prompts.")
    migrate_parser.add_argument("--dry-run", action="store_true", help="Print actions without running them.")
    migrate_parser.set_defaults(func=migrate)

    doctor_parser = subparsers.add_parser("doctor", help="Check required tools and authentication")
    doctor_parser.add_argument(
        "--rclone-remote",
        default=os.environ.get("GDRIVE_RCLONE_REMOTE", "drive"),
        help="Configured rclone Google Drive remote name. Default: drive.",
    )
    doctor_parser.set_defaults(func=doctor)
    return parser


def normalize_argv(argv):
    args = list(argv)
    if not args:
        return ["migrate"]
    commands = {"migrate", "doctor"}
    if args[0] in commands:
        return args
    if args[0].startswith("-"):
        return ["migrate", *args]
    return args


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(normalize_argv(argv if argv is not None else sys.argv[1:]))
    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
