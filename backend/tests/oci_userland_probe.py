"""Runs INSIDE a throwaway Linux container as root after provision-users.sh (test infrastructure).

It starts the real broker socket code (`bind_socket`) and a stand-in "Docker daemon" socket as the
broker user, then asks each OS persona what it can reach. Output: one JSON document.
"""

import errno
import grp
import json
import os
import pwd
import socket
import stat
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from app.services.ai_oci_broker import bind_socket

BROKER_SOCK, DOCKER_SOCK = "/run/mg-broker/broker.sock", "/run/mg-docker/docker.sock"


def drop(user):
    pw = pwd.getpwnam(user)
    groups = {g.gr_gid for g in grp.getgrall() if user in g.gr_mem} | {pw.pw_gid}
    os.setgroups(sorted(groups))
    os.setgid(pw.pw_gid)
    os.setuid(pw.pw_uid)


def spawn(user, target):
    pid = os.fork()
    if pid == 0:
        try:
            drop(user)
            target()
        finally:
            os._exit(0)
    return pid


def serve_broker():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

    server = bind_socket(Path(BROKER_SOCK), Handler, group="mg-broker-clients", mode=0o660)
    server.serve_forever()


def serve_docker_standin():
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    listener.bind(DOCKER_SOCK)
    os.umask(old)
    os.chmod(DOCKER_SOCK, 0o600)
    listener.listen(8)
    while True:
        listener.accept()[0].close()


def attempt(fn):
    try:
        fn()
        return "ok"
    except OSError as error:
        return errno.errorcode.get(error.errno, str(error.errno))


def connect(path):
    def run():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3)
        try:
            s.connect(path)
        finally:
            s.close()

    return run


def read(path):
    return lambda: open(path, "rb").read(1)


def probe(user):
    uid = int(user) if user.isdigit() else None
    if uid is not None:
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)
    else:
        drop(user)
    return {
        "broker_socket": attempt(connect(BROKER_SOCK)),
        "docker_socket": attempt(connect(DOCKER_SOCK)),
        "docker_dir": attempt(lambda: os.listdir("/run/mg-docker")),
        "broker_config": attempt(read("/etc/mg/broker/broker.json")),
        "key_a": attempt(read("/etc/mg/supervisor-a/supervisor.key")),
        "key_b": attempt(read("/etc/mg/supervisor-b/supervisor.key")),
        "egress_key": attempt(read("/etc/mg/egress/openai.key")),
        "snapshots": attempt(lambda: os.listdir("/var/lib/mg/snapshots")),
        "uid": os.getuid(),
    }


def collect(user):
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.write(writer, json.dumps(probe(user)).encode())
        finally:
            os._exit(0)
    os.close(writer)
    data = b""
    while chunk := os.read(reader, 4096):
        data += chunk
    os.waitpid(pid, 0)
    return json.loads(data)


def main():
    servers = [spawn("mg-broker", serve_broker), spawn("mg-broker", serve_docker_standin)]
    deadline = time.monotonic() + 15
    while not (os.path.exists(BROKER_SOCK) and os.path.exists(DOCKER_SOCK)):
        if time.monotonic() > deadline:
            sys.exit("servers did not start")
        time.sleep(0.05)
    time.sleep(0.2)
    modes = {}
    for name, path in (("broker_sock", BROKER_SOCK), ("docker_sock", DOCKER_SOCK)):
        info = os.stat(path)
        modes[name] = {"mode": oct(stat.S_IMODE(info.st_mode)), "owner": pwd.getpwuid(info.st_uid).pw_name,
                       "group": grp.getgrgid(info.st_gid).gr_name}  # fmt: skip
    personas = {
        "supervisor_a": collect("mg-supervisor-a"),
        "supervisor_b": collect("mg-supervisor-b"),
        "api": collect("mg-api"),
        "worker": collect("10001"),
        "nobody": collect("nobody"),
        "broker": collect("mg-broker"),
    }
    for pid in servers:
        os.kill(pid, 15)
    print(json.dumps({"modes": modes, "personas": personas}))


if __name__ == "__main__":
    main()
