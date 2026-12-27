"""A real mail server, Dovecot, with one mailbox. It runs as whoever runs the tests.
Never imported by cbrain/.
"""

from __future__ import annotations

import grp
import os
import pwd
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sidecar_world import free_port, process

USER, OPEN_SESAME = "vendors@sharma-steel.example", "the-mailbox-password"
_NOBODY = "nobody"


# Dovecot has renamed its settings with 2.4, and starts with neither the other's.
_UNTIL_2_3 = """
ssl_cert = <@CERTIFICATE@
ssl_key = <@KEY@
mail_location = maildir:@FOLDER@/Maildir
passdb {
  driver = static
  args = password=@WORD@
}
userdb {
  driver = static
  args = uid=@UID@ gid=@GID@ home=@FOLDER@/home
}
"""
_FROM_2_4 = """
dovecot_config_version = 2.4.0
dovecot_storage_version = 2.4.0
ssl_server_cert_file = @CERTIFICATE@
ssl_server_key_file = @KEY@
mail_driver = maildir
mail_path = @FOLDER@/Maildir
passdb static {
  password = @WORD@
}
userdb static {
  fields {
    uid = @UID@
    gid = @GID@
    home = @FOLDER@/home
  }
}
"""
_COMMON = """
base_dir = @FOLDER@/run
state_dir = @FOLDER@/state
log_path = @FOLDER@/dovecot.log
protocols = imap
listen = 127.0.0.1
ssl = required
default_internal_user = @USER@
default_login_user = @USER@
default_internal_group = @GROUP@
first_valid_uid = 1
service imap-login {
  chroot =
  inet_listener imap {
    port = 0
  }
  inet_listener imaps {
    port = @PORT@
  }
}
service anvil {
  chroot =
}
service stats {
  chroot =
}
"""


def _version(program: str) -> tuple[int, ...]:
    said = subprocess.run([program, "--version"], capture_output=True, text=True)
    return tuple(int(part) for part in said.stdout.split()[0].split(".")[:2])


def dovecot() -> str:
    found = shutil.which("dovecot", path=f"{os.environ.get('PATH', '')}:/usr/sbin")
    if found is None:
        if os.environ.get("CBRAIN_DOVECOT"):
            raise RuntimeError("dovecot is not installed")
        pytest.skip("needs dovecot: apt-get install dovecot-imapd")
    return found


class MailServer:
    def __init__(self, certificate: str, key: str) -> None:
        self.program, self.port = dovecot(), free_port()
        # Not in pytest's folder, which only its owner can enter.
        self.folder = folder = Path(tempfile.mkdtemp(prefix="mail-"))
        # Dovecot gives no mail to root.
        me = pwd.getpwuid(os.geteuid())
        self.owner = pwd.getpwnam(_NOBODY) if me.pw_uid == 0 else me
        self.maildir = folder / "Maildir"
        self._count = 0
        self.empty()
        # Its name is not always the user's, for example on GitHub's machines.
        group = grp.getgrgid(self.owner.pw_gid).gr_name
        new = _version(self.program) >= (2, 4)
        settings = (_FROM_2_4 if new else _UNTIL_2_3) + _COMMON
        for name, value in {
            "FOLDER": str(folder),
            "CERTIFICATE": certificate,
            "KEY": key,
            "USER": self.owner.pw_name,
            "GROUP": group,
            "UID": str(self.owner.pw_uid),
            "GID": str(self.owner.pw_gid),
            "PORT": str(self.port),
            "WORD": OPEN_SESAME,
        }.items():
            settings = settings.replace(f"@{name}@", value)
        (folder / "dovecot.conf").write_text(settings)

    def empty(self) -> None:
        """A new mailbox, which numbers its mails anew."""
        shutil.rmtree(self.maildir, ignore_errors=True)
        for name in ("cur", "new", "tmp"):
            (self.maildir / name).mkdir(parents=True)
        self._give(self.maildir)
        self._give(self.folder)

    def deliver(self, *mails: bytes) -> None:
        for mail in mails:
            self._count += 1
            name = f"{int(time.time())}.{self._count:06}.test"
            path = self.maildir / "tmp" / name
            path.write_bytes(mail)
            self._give(path)
            path.rename(self.maildir / "new" / name)

    def files(self) -> dict[str, bytes]:
        """Name and content. A mail that was seen, or read, has another name."""
        return {
            f"{part}/{path.name}": path.read_bytes()
            for part in ("cur", "new")
            for path in (self.maildir / part).iterdir()
        }

    def _give(self, path: Path) -> None:
        if os.geteuid() == 0:
            for one in [path, *(path.rglob("*") if path.is_dir() else ())]:
                os.chown(one, self.owner.pw_uid, self.owner.pw_gid)


@contextmanager
def running(server: MailServer) -> Iterator[MailServer]:
    command = ["-F", "-c", str(server.folder / "dovecot.conf")]
    log = server.folder / "out.log"
    with process(command, server.port, {}, log, server.program):
        yield server
    shutil.rmtree(server.folder)


__all__ = ["OPEN_SESAME", "USER", "MailServer", "running"]
