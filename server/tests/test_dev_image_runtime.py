"""What a command run through server/tools/dev.sh finds in the dev image
(#627). These run only in the image."""

import os
import pwd
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("DERBYNET_DEV_TOOLS") != "1", reason="runs in the dev image only"
)


def test_the_runtime_user_s_passwd_home_is_home():
    """The entrypoint gives the host's uid a passwd entry whose home is HOME
    (#549). Ubuntu's base ships a `ubuntu` user at uid 1000, the owner's
    uid, and with it there the entrypoint added none, so getpwuid gave
    /home/ubuntu."""
    assert pwd.getpwuid(os.getuid()).pw_dir == os.environ["HOME"] == "/home/dev"


def test_no_account_but_the_entrypoint_s_and_nobody_holds_a_login_uid():
    """Any host uid gets the entrypoint's entry, not only the one this run
    has: CI's runner is uid 1001, where a uid-1000 account would not show.
    Login uids start at 1000, login.defs' UID_MIN."""
    login = {e.pw_name for e in pwd.getpwall() if e.pw_uid >= 1000}
    assert login - {"dev"} == {"nobody"}


def test_uv_can_make_the_venv_again_and_leaves_the_old_venv_volume_alone():
    """uv makes the venv again when its interpreter is gone, as one an image
    on another base made, by removing its folder: so the venv is a folder in
    a volume the user owns, never a volume's root, a mount point. It is not
    on the venv volume (/venv), whose root an image before #627 needs to be
    its own venv or empty."""
    venv = Path(os.environ["UV_PROJECT_ENVIRONMENT"])
    assert Path(sys.prefix) == venv
    assert os.path.ismount(venv.parent)
    assert os.access(venv.parent, os.W_OK)
    assert not venv.is_relative_to("/venv")
