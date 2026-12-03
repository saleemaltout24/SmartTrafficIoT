# Start here

SmartTrafficIoT is a COM469 project that simulates straight-through traffic at one four-way intersection. It compares fixed and adaptive signal timing, shows live queues and colors, and records enough data to explain the results. All vehicles, sensors, and signals are simulated.

GitHub is the source of truth for the team. Start with [AGENTS.md](../AGENTS.md) for repository rules, [CONTRACT.md](../CONTRACT.md) for the authoritative technical specification, [REQUIREMENTS.md](../REQUIREMENTS.md) for scope, and [PLANS.md](../PLANS.md) for milestones. The approved foundation commit is `90150dd5dc75cea66174612dfc60e13233ebdf1f`. Start from the same team-agreed `main` revision containing the foundation and these guides once they are merged.

## How the packages fit together

Main ticks the simulation. Virtual sensors build queue readings that main publishes through Mosquitto. The controller uses those readings to request a green duration, and the virtual actuator applies the signal sequence. Main gives the applied colors back to the simulator and saves each completed tick in SQLite. Streamlit reads SQLite to show the intersection and recent history. Evaluation compares saved runs.

| Work package | Responsibility | Estimated difficulty | Feature branch |
| --- | --- | --- | --- |
| [WP-01 Controller](WP01_CONTROLLER.md) | Controller, tick loop, lifecycle and integration | High · coordinates timing and several dependencies | `feature/controller` |
| [WP-02 Simulation](WP02_SIMULATION.md) | Seeded arrivals, queues, departures and sensor readings | Moderate · deterministic logic with a small API | `feature/simulation` |
| [WP-03 MQTT](WP03_MQTT.md) | Broker adapter, virtual lights and broker config | High · reconnect logic and signal safety | `feature/mqtt` |
| [WP-04 Dashboard](WP04_DASHBOARD.md) | Live intersection, queue chart and run status | Moderate · data display and refresh | `feature/dashboard` |
| [WP-05 Database](WP05_DATABASE.md) | SQLite, metrics, evaluation and integration tests | High · atomic storage, measurement and integration | `feature/database` |

Difficulty is a planning estimate. All five packages are unassigned. Each guide has a starting prompt for a fresh Codex session and explains how to use test doubles for unfinished components.

## Install and check your tools

- **Python** · Install Python 3.10 or newer. On Windows, use the installer or install manager that provides the `py` command. If a newly released Python version lacks wheels for the pinned dependencies, use a supported Python 3.12 installation for this project. [Python downloads](https://www.python.org/downloads/)
- **Git** · Install Git if it is missing. The Windows setup can include Git Credential Manager for browser sign-in. [Git installation](https://git-scm.com/install/) · [GitHub credential setup](https://docs.github.com/en/get-started/git-basics/caching-your-github-credentials-in-git)
- **Visual Studio Code** · Install the build for your operating system. [VS Code downloads](https://code.visualstudio.com/download)
- **Mosquitto** · Install when you need live MQTT checks. On macOS with Homebrew, run `brew install mosquitto`. On Windows, use the official installer, then reopen the terminal or use the installed executable's full path. Check with `mosquitto -h`. The foundation tests and mocked package work can begin before the broker is available. [Mosquitto downloads](https://mosquitto.org/download/)

## Sign in to GitHub and clone

Sign in to GitHub in your browser and confirm you can open the repository and have permission to push a feature branch. Accept the repository invitation if one was sent. For HTTPS Git operations, use an existing Git credential setup or configure Git Credential Manager using the instructions for your OS. Complete the browser sign-in when Git prompts. GitHub CLI is an alternative if you already use it. Keep credentials out of source files and Codex prompts. [GitHub credential setup](https://docs.github.com/en/get-started/git-basics/caching-your-github-credentials-in-git)

Run these commands in Terminal on macOS or PowerShell on Windows.

```sh
git --version
git clone https://github.com/saleemaltout24/SmartTrafficIoT.git
cd SmartTrafficIoT
git status --short --branch
git remote -v
```

If Git needs a commit identity, set it in this clone with `git config user.name "Your Name"` and `git config user.email "YOUR_COMMIT_EMAIL"`. Use the email associated with your GitHub account or your GitHub-provided no-reply address. Commit identity and GitHub authentication are separate.

## Open the workspace and set up Python

In VS Code, choose **File → Open Folder** and open the cloned `SmartTrafficIoT` folder. Open an integrated terminal at the folder root. If the approval prompt asks whether to trust the folder, review the checkout before trusting it.

### macOS Terminal

```sh
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -p test_contracts.py -v
```

### Windows PowerShell

```powershell
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -s tests -p test_contracts.py -v
```

If activation is restricted on Windows, use the environment's interpreter directly.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_contracts.py -v
```

Expect **13 tests** and `OK` at the approved foundation. They use the standard library and can run without a broker or application modules. If imports fail, check `python --version` and confirm the terminal is in the directory containing `config.py`.

## Start Codex in VS Code

Install the official Codex IDE extension from the OpenAI documentation, open the Codex sidebar, and follow its ChatGPT sign-in prompt. Open a fresh local session in the cloned workspace. After selecting your package and switching to its branch, paste the prompt at the top of that package guide. The first pass checks your environment and explains your responsibilities. Review the result before asking for the first implementation phase. [OpenAI Codex IDE extension guide](https://learn.chatgpt.com/docs/codex/ide)

## Choose a package and create its branch

Agree on package ownership with the team before creating a branch. Check that your working tree is clean or that your current work is safely committed on its own feature branch. Replace `<feature-branch>` with the exact branch from the table and omit the angle brackets.

```sh
git switch main
git pull --ff-only origin main
git switch -c <feature-branch>
git status --short --branch
```

Use `git checkout main` and `git checkout -b <feature-branch>` if your Git version has no `switch` command. If the team already created the branch remotely, fetch it and track it with `git switch --track origin/<feature-branch>` instead of creating a new branch from main.

## Develop with unfinished dependencies

A fixture is sample input saved in a file. A fake is a small test-only object that responds like a dependency using the same public methods and data shapes. Load the JSON examples from `tests/fixtures/`, use copies when a test needs to change a field, and validate MQTT records with the helpers in `contracts.py`. For example, from the repository root a test can load one reading as follows.

```python
import json
from pathlib import Path

from contracts import validate_sensor_reading

path = Path("tests/fixtures/sensor_reading.json")
reading = json.loads(path.read_text(encoding="utf-8"))
assert validate_sensor_reading(reading)
```

Use the package guide to decide which dependency to replace in a test. Keep a fake in the package's test directory and program it to return a specific result for the case under test. Verify the result or the calls it received. A passing test with fakes checks your package in isolation. Record live integration separately after the other packages are available.

## Commit, push and open a pull request

1. Work through the phases in your package guide. Review the diff and run the foundation and package tests from the repository root.
2. Run `git status --short` and `git diff`. Stage the files you reviewed with `git add --` followed by their paths. Check `git diff --cached` before committing.
3. Commit with a short message describing the change. Push your branch with `git push -u origin <feature-branch>`. After it tracks the remote branch, `git push` suffices from that branch.
4. On GitHub, open a pull request from your feature branch to `main`. Include scope, test commands and outcomes, fakes used, and remaining integration checks. Incorporate review through additional commits on the same branch.

## Receive updates safely

Use a clean worktree before updating. From your feature branch, check status, fetch remote refs, and merge from `origin/main`.

```sh
git status --short --branch
git fetch origin
git merge origin/main
```

If a merge conflicts, review the conflicting files. Resolve conflicts in your owned paths and coordinate shared conflicts with the affected packages. From a clean starting worktree, `git merge --abort` lets you back out and ask for help. Rerun your tests after a successful merge. If a pull or push rejects because your branch diverged, inspect the remote changes and coordinate with the team before proceeding. Avoid force-pushes.

## Team rules

- Keep implementation changes within your package. For a change to shared contracts, config, dependencies, fixtures, foundation tests, or setup docs, open a separate pull request and coordinate with affected packages.
- Keep mocks in test code and preserve the contract's signatures, message schemas and data shapes. Record integration blockers in the pull request or a GitHub issue so the next session can pick them up from the repository.
- Keep generated databases, virtual environments, caches, credentials, and the privately distributed Word proposal out of commits. Review changes on feature branches and merge through GitHub pull requests.
