# Google Drive to GitHub

A small CLI to migrate one or more Google Drive folders into matching GitHub repositories.

It asks for Google Drive folder links, reads each Drive folder name, downloads each folder with `rclone`, creates a matching GitHub repository for each folder, commits the downloaded files, and pushes them to GitHub.

## Requirements

- Python 3.6+
- `git`
- `rclone`
- A GitHub token in `GITHUB_TOKEN` or `GH_TOKEN`

On macOS with Homebrew:

```bash
brew install rclone git
```

Configure Google Drive once:

```bash
rclone config
```

Create a remote named `drive` when prompted. If you choose a different remote name, pass it with `--rclone-remote`.

Set your GitHub token:

```bash
export GITHUB_TOKEN="your_token_here"
```

The token needs permission to create repositories and push repository contents.

## Usage

Run a quick prerequisite check:

```bash
python3 gdrive_to_github.py doctor
```

Run the interactive migrator:

```bash
python3 gdrive_to_github.py migrate
```

Paste one or more Google Drive folder links, then press Enter on a blank line.

The default repository name is the Google Drive folder name. Spaces and unsupported characters are converted to GitHub-safe characters, so `Client Docs 2026` becomes `Client-Docs-2026`. In interactive mode, the CLI shows that default and lets you edit it before creating the repo.

After you finish entering links, the CLI shows live status while it reads Drive folder details and prepares the repo names.

Non-interactive example:

```bash
python3 gdrive_to_github.py migrate \
  --link "https://drive.google.com/drive/folders/FOLDER_ID_1" \
  --link "https://drive.google.com/drive/folders/FOLDER_ID_2" \
  --repo-name "project-one" \
  --repo-name "project-two" \
  --github-owner "your-github-user-or-org" \
  --visibility private \
  --yes
```

You can also put links in a text file:

```bash
python3 gdrive_to_github.py migrate --links-file links.txt
```

## Notes

- Google Docs, Sheets, and Slides are exported through `rclone`. The default export formats are `docx,xlsx,pptx,pdf`.
- If the Drive folder name cannot be read, the CLI falls back to a generated name like `gdrive-folder-1-abc123`.
- GitHub rejects files larger than 100 MB. The CLI checks for those files before pushing.
- Downloaded folders are kept under `.gdrive-to-github-work/` by default so you have a local copy after migration. Add `--cleanup` to remove each local checkout after a successful push.
- Existing GitHub repositories are not reused unless you pass `--use-existing`.
