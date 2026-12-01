#!/usr/bin/env python3
"""Move a running CLI process into the current tmux pane via reptyr, fixing Bun/Node epoll fds."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

POLL_ATTEMPTS = 100
POLL_INTERVAL_SECONDS = 0.1
POST_REPTYR_SETTLE_SECONDS = 0.5
EPOLL_EVENT_STRUCT_BYTES = 16
EPOLL_DATA_OFFSET_BYTES = 4
EPOLL_CTL_ADD = 1
MIRRORABLE_SHELLS = frozenset({"bash", "zsh", "sh", "dash"})


@dataclass(frozen=True)
class EpollRegistrationDto:
    epoll_fd: int
    target_fd: int
    events: int
    user_data: int
    inode: int


def run_gdb_batch(process_id: int, *commands: str) -> str:
    argv = ["gdb", "-p", str(process_id), "-batch"]
    for command in commands:
        argv.extend(["-ex", command])
    return subprocess.run(argv, capture_output=True, text=True).stdout


def find_pty_fds(process_id: int) -> set[int]:
    fd_dir = Path(f"/proc/{process_id}/fd")
    return {int(entry.name) for entry in fd_dir.iterdir() if os.readlink(entry).startswith("/dev/pts/")}


def read_pty_epoll_registrations(process_id: int, pty_fds: set[int]) -> list[EpollRegistrationDto]:
    registrations: list[EpollRegistrationDto] = []
    for fd_entry in Path(f"/proc/{process_id}/fd").iterdir():
        if "eventpoll" not in os.readlink(fd_entry):
            continue
        fdinfo_lines = Path(f"/proc/{process_id}/fdinfo/{fd_entry.name}").read_text().splitlines()
        for line in fdinfo_lines:
            if not line.startswith("tfd:"):
                continue
            tokens = line.split()
            target_fd = int(tokens[1])
            if target_fd not in pty_fds:
                continue
            inode_hex = line.split("ino:")[1].split()[0]
            registrations.append(
                EpollRegistrationDto(
                    epoll_fd=int(fd_entry.name),
                    target_fd=target_fd,
                    events=int(tokens[3], 16),
                    user_data=int(tokens[5], 16),
                    inode=int(inode_hex, 16),
                )
            )
    return registrations


def detach_process_group_siblings(target_pid: int) -> None:
    # reptyr refuses processes whose children (such as MCP servers) share the same process group.
    target_pgid = os.getpgid(target_pid)
    for proc_entry in Path("/proc").iterdir():
        if not proc_entry.name.isdigit():
            continue
        sibling_pid = int(proc_entry.name)
        if sibling_pid == target_pid:
            continue
        try:
            if os.getpgid(sibling_pid) == target_pgid:
                run_gdb_batch(sibling_pid, "call (int)setpgid(0,0)")
        except OSError:
            continue


def reregister_missing_epolls(process_id: int, previous_entries: list[EpollRegistrationDto]) -> None:
    # reptyr swaps tty file descriptors, but Bun/Node epoll instances keep watching the old PTY inode.
    new_inode = os.stat(os.readlink(f"/proc/{process_id}/fd/0")).st_ino
    active_pairs = {
        (entry.epoll_fd, entry.target_fd)
        for entry in read_pty_epoll_registrations(process_id, find_pty_fds(process_id))
        if entry.inode == new_inode
    }
    missing = [entry for entry in previous_entries if (entry.epoll_fd, entry.target_fd) not in active_pairs]
    if not missing:
        return

    gdb_commands = [f"set $ev = (unsigned char*)malloc({EPOLL_EVENT_STRUCT_BYTES})"]
    for entry in missing:
        gdb_commands.extend([
            f"set *(unsigned int*)$ev = {entry.events}",
            f"set *(unsigned long*)($ev+{EPOLL_DATA_OFFSET_BYTES}) = {entry.user_data}",
            f"call (int)epoll_ctl({entry.epoll_fd}, {EPOLL_CTL_ADD}, {entry.target_fd}, $ev)",
        ])
    run_gdb_batch(process_id, *gdb_commands)


def attach_mirror_in_old_shell(shell_pid: int, adopted_pid: int) -> None:
    socket_path = os.environ.get("TMUX", "").split(",")[0]
    pane_ref = os.environ.get("TMUX_PANE", "")
    if not socket_path or not pane_ref or shell_pid == adopted_pid:
        return
    if Path(f"/proc/{shell_pid}/comm").read_text().strip() not in MIRRORABLE_SHELLS:
        return

    session_name = subprocess.run(
        ["tmux", "-S", socket_path, "display-message", "-p", "-t", pane_ref, "#{session_name}"],
        capture_output=True,
        text=True,
    ).stdout.strip()

    quoted_socket = shlex.quote(socket_path)
    quoted_session = shlex.quote(session_name)
    quoted_pane = shlex.quote(pane_ref)
    # Grouped session without status bar zoomed onto the adopted pane; unzooms when closed.
    mirror_cmd = (
        f"env -u TMUX tmux -S {quoted_socket} new-session -t {quoted_session} -s spiegel{adopted_pid}"
        f" \\; set destroy-unattached on \\; set status off"
        f" \\; select-window -t {quoted_pane} \\; select-pane -t {quoted_pane} \\; resize-pane -Z -t {quoted_pane}"
        f'; [ "$(env -u TMUX tmux -S {quoted_socket} display-message -p -t {quoted_pane} \'#{{window_zoomed_flag}}\')" = 1 ]'
        f" && env -u TMUX tmux -S {quoted_socket} resize-pane -Z -t {quoted_pane}"
    )
    escaped_cmd = mirror_cmd.replace("\\", "\\\\").replace('"', '\\"')
    run_gdb_batch(shell_pid, f'call (int)system("{escaped_cmd}")')


def adopt_process(process_id: int) -> int:
    detach_process_group_siblings(process_id)
    epolls_before = read_pty_epoll_registrations(process_id, find_pty_fds(process_id))
    old_shell_pid = os.getsid(process_id)
    old_stdin_target = os.readlink(f"/proc/{process_id}/fd/0")

    reptyr_proc = subprocess.Popen(["reptyr", str(process_id)])
    for _ in range(POLL_ATTEMPTS):
        if reptyr_proc.poll() is not None:
            return reptyr_proc.returncode or 0
        try:
            if os.readlink(f"/proc/{process_id}/fd/0") != old_stdin_target:
                break
        except OSError:
            return 1
        time.sleep(POLL_INTERVAL_SECONDS)

    time.sleep(POST_REPTYR_SETTLE_SECONDS)
    reregister_missing_epolls(process_id, epolls_before)
    attach_mirror_in_old_shell(old_shell_pid, process_id)
    return reptyr_proc.wait()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].isdigit():
        sys.exit(adopt_process(int(sys.argv[1])))
    sys.exit("adopt.py PID")
