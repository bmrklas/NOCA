#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Configure only a new, dedicated NOCA operator. No OpenAI credentials enter WSL.
set +x
set -euo pipefail
umask 077
if (( $# == 0 )) || [[ ${1:-} == --help || ${1:-} == --dry-run ]]; then
    cat <<'HELP'
Dry run. No changes made. Use a dedicated WSL2 Linux user with stock noca and
python3 on PATH. Run as that user before creating any sandboxes or targets.

  bash setup-standard-plan.sh --install
      Create a private local key, configure noca/planning and noca/general
      to use vela-plan at http://127.0.0.1:18189 and start the NOCA router.
  bash setup-standard-plan.sh --start
      Verify the same routes and restart a stopped router using the saved key.

All sandboxes on this router share the two aliases. Keep this operator dedicated
to Vela. Use --start after a reboot instead of starting the router directly.
The local key stays in ~/.config/noca-vela/router.key and must stay private.
HELP
    exit 0
fi
if (( $# != 1 )) || [[ $1 != --install && $1 != --start ]]; then
    echo "Use --help, --install or --start." >&2
    exit 2
fi

exec python3 -I - "$1" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile

HOME = Path.home()
CONFIG = HOME / ".noca"
YAML = CONFIG / "router.yaml"
PRIVATE = HOME / ".config" / "noca-vela"
KEY = PRIVATE / "router.key"
STAMP = PRIVATE / "router.sha256"
NAME = "vela-plan"
URL = "http://127.0.0.1:18189"
ENV = "NOCA_VELA_LOCAL_KEY"
ALIASES = ("noca/general", "noca/planning")
CLI = shutil.which("noca")


def require(condition, problem):
    if not condition:
        raise SystemExit(problem)


def owned(path, mode):
    info = path.lstat()
    require(info.st_uid == os.getuid() and info.st_mode == mode,
            "Check ownership, permissions and file type of " + str(path))


def router(home, *args, key=None, read=False):
    # Pass only the local shared secret through the process environment.
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    if key is not None:
        env[ENV] = key
    prefix = [CLI, "--output", "json"] if read else [CLI]
    run = subprocess.run([*prefix, "router", *args], env=env, timeout=30,
                         stdin=subprocess.DEVNULL, capture_output=True)
    require(run.returncode == 0, "NOCA router command failed. Inspect noca router status.")
    if read:
        return json.loads(run.stdout)


def verify(home, key):
    providers = router(home, "provider", "list", key=key, read=True)["providers"]
    routes = router(home, "route", "list", read=True)["routes"]
    require(len(providers) == 1 and
            all(providers[0].get(k) == v for k, v in {
                "name": NAME, "type": "local", "endpoint": URL,
                "key_label": ENV, "status": "ok"}.items()),
            "Expected exactly one local Vela provider with the configured key.")
    expected = [dict(alias=a, provider=NAME, model=NAME, capability="chat", timeout=180)
                for a in ALIASES]
    require(routes == expected, "Expected only the Vela planning and general routes.")


def install():
    # NOCA's route add can overwrite an existing alias. Build its YAML in a
    # disposable HOME, then publish via an atomic no-replace hard link.
    for path in (YAML, CONFIG / "sandboxes.yaml", CONFIG / "vms.yaml", CONFIG / "router.pid",
                 KEY, STAMP):
        require(not os.path.lexists(path), "Existing installation detected. Use a clean operator.")
    require(router(HOME, "provider", "list", read=True)["providers"] == [] and
            router(HOME, "route", "list", read=True)["routes"] == [] and
            router(HOME, "status", read=True)["healthy"] is False,
            "Use a dedicated operator with no providers, aliases or running router.")
    CONFIG.mkdir(mode=0o700, exist_ok=True)
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    owned(PRIVATE, stat.S_IFDIR | 0o700)
    key = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(dir=CONFIG) as folder:
        root = Path(folder)
        router(root, "provider", "create", "--name", NAME, "--type", "local",
               "--base-url", URL, "--api-key-env", ENV, "--from-existing", key=key)
        for alias in ALIASES:
            router(root, "route", "add", "--alias", alias, "--provider", NAME,
                   "--model", NAME, "--timeout", "180")
        verify(root, key)
        staged = root / ".noca" / "router.yaml"
        owned(staged, stat.S_IFREG | 0o600)
        digest = hashlib.sha256(staged.read_bytes()).hexdigest()
        with KEY.open("x") as f:
            f.write(key)
        with STAMP.open("x") as f:
            f.write(digest)
        os.link(staged, YAML)
    print("Dedicated router installed. Use --start on later launches.")


def start():
    owned(PRIVATE, stat.S_IFDIR | 0o700)
    for path in (KEY, STAMP, YAML):
        owned(path, stat.S_IFREG | 0o600)
    require(hashlib.sha256(YAML.read_bytes()).hexdigest() == STAMP.read_text(),
            "The installed router configuration changed. Refusing to start.")
    key = KEY.read_text()
    require(re.fullmatch("[0-9a-f]{64}", key), "Invalid local router key.")
    verify(HOME, key)
    router(HOME, "start", key=key)
    status = router(HOME, "status", read=True)
    require(status["healthy"] is True and status["listen"] == "127.0.0.1:8090"
            and status["providers"] == 1 and status["routes"] == 2,
            "Expected one healthy NOCA router with two Vela routes. Check noca router status.")
    print("NOCA router is healthy. Test Vela sign-in and model access separately.")


try:
    require(sys.platform == "linux" and os.getuid() != 0, "Use a non-root WSL2 user.")
    require(CLI, "Install the stock Linux noca CLI on PATH first.")
    require(not os.environ.get("NOCA_CREDENTIAL_ROOT") and HOME.is_absolute()
            and not CONFIG.is_symlink(), "Use a dedicated default ~/.noca directory.")
    if sys.argv[1] == "--install":
        install()
    start()
except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
    raise SystemExit("Setup failed. Check noca router status and local file permissions.") from None
PY
