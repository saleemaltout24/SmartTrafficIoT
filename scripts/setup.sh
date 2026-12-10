#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# Mosquitto may be installed in an sbin directory outside PATH.
export PATH="$PATH:/opt/homebrew/sbin:/usr/local/sbin:/usr/sbin:/sbin"

check_python() {
    "$1" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'
}

if [[ ! -e .venv && ! -L .venv ]]; then
    if ! command -v python3 >/dev/null || ! check_python python3; then
        echo "Install Python 3.10 or newer and put python3 on PATH." >&2
        exit 1
    fi

    if ! python3 -m venv .venv; then
        echo "Could not create .venv. Install Python's venv support (python3-venv on Debian/Ubuntu)." >&2
        echo "If a partial .venv was created, move it aside before retrying." >&2
        exit 1
    fi
elif [[ ! -f .venv/pyvenv.cfg || ! -x .venv/bin/python ]] || ! check_python .venv/bin/python; then
    echo "The existing .venv is unusable or uses Python older than 3.10. Move it aside and rerun setup." >&2
    exit 1
fi

if ! command -v mosquitto >/dev/null; then
    cat >&2 <<'GUIDANCE'
Mosquitto 2.x is required to start the demo.
On macOS with Homebrew, run: brew install mosquitto
On Debian or Ubuntu, install the mosquitto package with apt.
On other Linux distributions, use your system package manager.
After installing Mosquitto, rerun ./scripts/setup.sh.
GUIDANCE
    exit 1
fi

if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
    echo "The existing .venv lacks pip. Install Python's venv support, move .venv aside, and rerun setup." >&2
    exit 1
fi

.venv/bin/python -m pip install -r requirements.txt
echo "Setup complete. Run ./scripts/start.sh to launch SmartTrafficIoT."
