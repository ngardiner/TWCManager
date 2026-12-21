# Development Guide

## Introduction

Welcome to TWCManager development, and a very big thank you for your contribution to the project. This guide is intended to kick-start development efforts by acting as a knowledgebase for useful details about developing for TWCManager.

## Testing & Developing

Run TWCManager directly from a clone of the repository. You do not need to install it.

### Cloning Git Repository

```
git clone https://github.com/ngardiner/TWCManager
cd TWCManager
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-test.txt
```

`make venv-build` does the same, and also installs the package in editable mode.

### Running from the clone

```
.venv/bin/python ./twcmanager-cli.py
```

- TWCManager reads `/etc/twcmanager/config.json`. If that file does not exist, it reads `config.json` in the current directory. To start from the example, copy `etc/twcmanager/config.json`.
- `etc/twcmanager/.testconfig.json` uses the Dummy interface, so it runs with no TWC connected. It keeps its settings in `/tmp/twcmanager`; create `/tmp/twcmanager/log` and `/tmp/twcmanager/csv` first.
- When run as root, TWCManager switches to the `twcmanager` user. That user must exist. Run it as your own user to skip this.
- `PYTHONPATH=lib .venv/bin/python -m TWCManager` also works.

### Running the tests

See [tests/README.md](../tests/README.md). It lists the commands CI runs.

### Adding new python dependencies

List a new dependency in both `requirements.txt` and `install_requires` in `setup.py`. pip installs a package from `setup.py`; CI and the Docker image install from `requirements.txt`. Test-only dependencies go in `requirements-test.txt`.

### Release notes

A pull request that changes what users see adds its changelog line as a file in [changes/](../changes/README.md), rather than editing CHANGELOG.md, so pull requests never conflict over the changelog. The PR number and author are filled in when a release is cut.

### Cutting a release

1. Set the version in `setup.py`, `lib/TWCManager/__init__.py` and `lib/TWCManager/TWCMaster.py`.
2. Run `python3 contrib/release_notes.py build --version X.Y.Z`. It writes the release's section into CHANGELOG.md from the files in `changes/` and removes them. With the [GitHub CLI](https://cli.github.com/) logged in, each note is credited to the author of the pull request GitHub links its commit to, however it was merged; without it, the merge commit's subject names the PR and the branch owner.
3. Commit, then tag `vX.Y.Z` to publish the PyPI package and Docker image.

### Cutting a post release

A post release (`X.Y.Z.postN`) ships fixes from the `release/X.Y.Z` branch. Each fix reaches that branch as a pull request that cherry-picks the fix from main, note file included.

1. On `release/X.Y.Z`, run `python3 contrib/release_notes.py build --version X.Y.Z.postN`. It lists the notes under the `vX.Y.Z` section, after that release's own entries, as `### vX.Y.Z.postN`, and removes the note files. Commit only this change.
2. Cherry-pick that commit onto main. Main's changelog then records the post release, and the fixes it shipped are not listed again in the next release.
3. On `release/X.Y.Z`, set the version, commit and tag `vX.Y.Z.postN`.

## Conventions

### Log levels

TWCManager uses Python `logging`, with extra levels between `INFO` and `DEBUG`. `lib/TWCManager/LoggingLevels.py` defines them. The `logLevel` setting in `config.json` selects the lowest level that is shown.

| Level | Number | Use for |
|---|---|---|
| `ERROR` | 40 | A fault the user must fix, such as a module with a wrong configuration |
| `WARNING` | 30 | A problem TWCManager can work around |
| `INFO` | 20 | Messages a user wants in a normal log: start-up, policy changes, charging starts and stops |
| `INFO2` to `INFO8` | 19 to 13 | More detail, step by step. Lower numbers are more detailed |
| `INFO9` | 12 | Raw RS-485 messages, sent and received |
| `DEBUG` | 10 | All other detail |
| `DEBUG2` | 9 | More than all detail |

Log the custom levels with `logger.log(logging.INFO4, ...)`. When `logLevel` is not set, TWCManager reads the older `debugLevel` setting: 0 is `ERROR`, 1 is `INFO`, 2 to 9 are `INFO2` to `INFO9`, 10 is `DEBUG` and 11 is `DEBUG2`.

### When working with persistent values (config/settings)

The config and settings dicts are loaded from JSON at each start. JSON changes some Python types: dictionary keys become strings, and tuples become lists. A value can look different after a restart from the value that was saved. Code that reads a stored value must accept the form that JSON gives back.
