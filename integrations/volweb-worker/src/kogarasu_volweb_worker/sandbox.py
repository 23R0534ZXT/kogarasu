"""One-way filesystem and syscall restrictions for the Linux memory worker."""

import ctypes
import errno
import os
import platform
import resource
import stat
import sys
from pathlib import Path

_CREATE_RULESET = 444
_ADD_RULE = 445
_RESTRICT_SELF = 446
_RULESET_VERSION = 1
_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_WRITE_FILE = 1 << 1
_READ_FILE = 1 << 2
_READ_DIR = 1 << 3
_REMOVE_DIR = 1 << 4
_REMOVE_FILE = 1 << 5
_MAKE_DIR = 1 << 7
_MAKE_REG = 1 << 8
_REFER = 1 << 13
_TRUNCATE = 1 << 14
_READ_TREE = _READ_FILE | _READ_DIR
_WRITE_TREE = _WRITE_FILE | _MAKE_DIR | _MAKE_REG | _REMOVE_DIR | _REMOVE_FILE | _REFER | _TRUNCATE

_SourceIdentity = tuple[int, int, int, int, int]

_BLOCKED_SYSCALLS = (
    # Prevent any new network connection, including Unix domain sockets.
    "socket",
    "socketpair",
    "connect",
    "bind",
    "listen",
    "accept",
    "accept4",
    "sendto",
    "sendmsg",
    "sendmmsg",
    "recvfrom",
    "recvmsg",
    "recvmmsg",
    # Do not let a same-UID worker inspect or signal the Host or another worker.
    "ptrace",
    "process_vm_readv",
    "process_vm_writev",
    "pidfd_getfd",
    "pidfd_send_signal",
    "kill",
    "tkill",
    "tgkill",
    "rt_sigqueueinfo",
    "rt_tgsigqueueinfo",
    # Landlock protects file contents and directory updates. These calls can still
    # change the metadata of files owned by the worker's UID, regardless of path.
    "chmod",
    "fchmod",
    "fchmodat",
    "fchmodat2",
    "chown",
    "fchown",
    "lchown",
    "fchownat",
    "setxattr",
    "lsetxattr",
    "fsetxattr",
    "removexattr",
    "lremovexattr",
    "fremovexattr",
    "utime",
    "utimes",
    "futimesat",
    "utimensat",
    # Keep restrictions in the current process and its threads; do not allow alternate I/O paths.
    "execve",
    "execveat",
    "fork",
    "vfork",
    "open_by_handle_at",
    "io_uring_setup",
    "io_uring_enter",
    "io_uring_register",
)


class _PathRule(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _failure(operation: str) -> RuntimeError:
    return RuntimeError(
        f"Memory worker sandbox could not {operation}: {os.strerror(ctypes.get_errno())}."
    )


def landlock_abi() -> int:
    """Return the available Landlock ABI, or zero when it is unavailable."""
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64"):
        return 0
    libc = ctypes.CDLL(None, use_errno=True)
    return max(0, libc.syscall(_CREATE_RULESET, None, 0, _RULESET_VERSION))


def _checked_path(path: Path) -> Path:
    original = Path(path)
    resolved = original.resolve(strict=True)
    if original != resolved:
        raise ValueError(
            f"The memory worker requires an absolute path without symlinks: {original}"
        )
    return resolved


def _runtime_paths() -> set[Path]:
    paths = (
        Path(sys.prefix),
        Path(sys.base_prefix),
        Path(__file__).resolve().parent,
        Path("/usr/lib"),
        Path("/usr/lib64"),
        Path("/usr/share/zoneinfo"),
        Path("/etc/ld.so.cache"),
        Path("/etc/localtime"),
    )
    return {path.resolve() for path in paths if path.exists()}


def _restrict_filesystem(
    read_only: set[Path],
    output: Path | None,
    abi: int,
    *,
    verified_source: tuple[Path, _SourceIdentity] | None = None,
) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    # Rights through TRUNCATE (ABI 3). ABI 5 added IOCTL_DEV, which remains denied.
    rights = ctypes.c_uint64(((1 << 15) - 1) | ((1 << 15) if abi >= 5 else 0))
    ruleset = libc.syscall(_CREATE_RULESET, ctypes.byref(rights), ctypes.sizeof(rights), 0)
    if ruleset == -1:
        raise _failure("create the Landlock ruleset")
    try:
        allowed_paths = read_only | {output} if output is not None else read_only
        for path in sorted(allowed_paths):
            with_fd = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW)
            try:
                if verified_source is not None and path == verified_source[0]:
                    # Landlock binds the rule to this descriptor, even if the path is replaced.
                    info = os.fstat(with_fd)
                    identity = (
                        info.st_dev,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    )
                    if not stat.S_ISREG(info.st_mode) or identity != verified_source[1]:
                        raise ValueError(
                            "The memory capture file identity changed after verification."
                        )
                    allowed = _READ_FILE
                else:
                    allowed = _READ_TREE if path.is_dir() else _READ_FILE
                if path == output:
                    allowed |= _WRITE_TREE
                rule = _PathRule(allowed, with_fd)
                if libc.syscall(_ADD_RULE, ruleset, _PATH_BENEATH, ctypes.byref(rule), 0) == -1:
                    raise _failure("set allowed Landlock paths")
            finally:
                os.close(with_fd)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == -1:
            raise _failure("set no_new_privs")
        if libc.syscall(_RESTRICT_SELF, ruleset, 0) == -1:
            raise _failure("enable Landlock")
    finally:
        os.close(ruleset)


def _seccomp_library():
    try:
        lib = ctypes.CDLL("libseccomp.so.2")
    except OSError as exc:
        raise RuntimeError("Memory worker sandbox requires libseccomp.so.2.") from exc
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.restype = None
    return lib


def _restrict_syscalls(lib) -> None:
    context = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError("Memory worker sandbox could not initialize seccomp.")
    try:
        for name in _BLOCKED_SYSCALLS:
            number = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
            deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
            if number == -1 or lib.seccomp_rule_add(context, deny, number, 0) != 0:
                raise RuntimeError(f"Memory worker sandbox could not block the {name} syscall.")
        if lib.seccomp_load(context) != 0:
            raise RuntimeError("Memory worker sandbox could not load its seccomp filter.")
    finally:
        lib.seccomp_release(context)


def _limit(resource_kind: int, maximum: int) -> None:
    soft, hard = resource.getrlimit(resource_kind)
    bounds = [limit for limit in (soft, hard, maximum) if limit != resource.RLIM_INFINITY]
    limit = min(bounds)
    resource.setrlimit(resource_kind, (limit, limit))


def _activate(
    read_only: set[Path],
    output: Path | None,
    *,
    verified_source: tuple[Path, _SourceIdentity] | None = None,
) -> None:
    read_only |= _runtime_paths()
    if output is not None and any(path.is_relative_to(output) for path in read_only):
        raise ValueError(
            "The writable worker output cannot include a read-only input or runtime path."
        )
    abi = landlock_abi()
    if abi < 3:
        raise RuntimeError(
            "Memory analysis requires Linux Landlock ABI 3 or newer accessible to the worker. "
            "The filesystem sandbox could not be enabled."
        )
    if len(os.listdir("/proc/self/task")) != 1:
        raise RuntimeError("Memory worker sandbox must start before the worker creates threads.")
    lib = _seccomp_library()
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_NOFILE, 256)
    _limit(resource.RLIMIT_CPU, 3600)
    _limit(resource.RLIMIT_FSIZE, 64 * 1024**3)
    _restrict_filesystem(read_only, output, abi, verified_source=verified_source)
    _restrict_syscalls(lib)


def restrict(
    source_path: Path,
    output_path: Path,
    symbol_paths: tuple[Path, ...],
    *,
    read_paths: tuple[Path, ...] = (),
    source_identity: _SourceIdentity | None = None,
) -> None:
    """Constrain this dedicated process before opening the dump or running a plugin."""
    source, output = _checked_path(source_path), _checked_path(output_path)
    if not source.is_file() or not output.is_dir() or source.is_relative_to(output):
        raise ValueError("The memory dump must be a file outside the writable worker output.")
    symbols = {_checked_path(path) for path in symbol_paths}
    for path in symbols:
        if path.is_relative_to(output) or output.is_relative_to(path):
            raise ValueError("Memory symbols cannot overlap the writable worker output.")
    verified_source = (source, source_identity) if source_identity is not None else None
    _activate(
        {source, *symbols, *map(_checked_path, read_paths)}, output, verified_source=verified_source
    )


def restrict_validation() -> None:
    """Give rule validation read-only access to the runtime and nothing else."""
    _activate(set(), None)
