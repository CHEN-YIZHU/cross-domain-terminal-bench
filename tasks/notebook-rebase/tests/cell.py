"""Offline one-case child. Only a bounded stdin/stdout protocol survives lockdown."""

import ctypes as C
import errno
import importlib
import importlib.util
import json
import platform
import resource
import sys
import types


def isolate():
    # Native Linux seccomp-BPF. Check the ABI before checking syscall numbers.
    # A positive list excludes open*, sockets, task creation, ptrace, and signals
    # to other processes. Write is safe only because all inherited fds are pipes
    # or /dev/null. No filesystem descriptor is inherited from the parent.
    platform_ids = {
        "x86_64": (
            0xC000003E,
            (
                0,
                1,
                3,
                5,
                8,
                9,
                10,
                11,
                12,
                13,
                14,
                15,
                16,
                19,
                20,
                24,
                25,
                28,
                35,
                39,
                60,
                63,
                72,
                96,
                102,
                104,
                107,
                108,
                131,
                158,
                186,
                202,
                228,
                229,
                230,
                231,
                318,
            ),
        ),
        "aarch64": (
            0xC00000B7,
            (
                25,
                29,
                57,
                62,
                63,
                64,
                65,
                66,
                80,
                93,
                94,
                98,
                101,
                113,
                114,
                115,
                124,
                132,
                134,
                135,
                139,
                160,
                169,
                172,
                174,
                175,
                176,
                177,
                178,
                214,
                215,
                216,
                222,
                226,
                233,
                278,
            ),
        ),
    }
    arch, allowed = platform_ids[platform.machine()]

    class Op(C.Structure):
        _fields_ = [("code", C.c_ushort), ("jt", C.c_ubyte), ("jf", C.c_ubyte), ("k", C.c_uint)]

    class Program(C.Structure):
        _fields_ = [("len", C.c_ushort), ("filter", C.POINTER(Op))]

    ops = [Op(32, 0, 0, 4), Op(21, 1, 0, arch), Op(6, 0, 0, 0x80000000), Op(32, 0, 0, 0)]
    for n in allowed:
        ops += [Op(21, 0, 1, n), Op(6, 0, 0, 0x7FFF0000)]
    ops.append(Op(6, 0, 0, 0x50000 | errno.EPERM))
    prog = Program(len(ops), (Op * len(ops))(*ops))
    libc = C.CDLL(None, use_errno=True)
    for kind, lim in [
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, 10),
        (resource.RLIMIT_AS, 512 * 1024**2),
        (resource.RLIMIT_FSIZE, 0),
    ]:
        resource.setrlimit(kind, (lim, lim))
    if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(22, 2, C.byref(prog), 0, 0):
        raise OSError(C.get_errno(), "cannot activate syscall filter")


for name in (
    "csv io collections collections.abc copy dataclasses datetime calendar decimal fractions math "
    "itertools functools operator bisect heapq re json string statistics typing enum sys "
    "random unicodedata __future__ _strptime codecs io pprint inspect time socket"
).split():
    importlib.import_module(name)
"".encode("utf-16-le")
"".encode("utf-8")
spec = json.loads(sys.stdin.buffer.readline())
if "helper" in spec:
    api = types.ModuleType("workbench")
    sys.modules["workbench"] = api
    exec(compile(spec["helper"], "workbench.py", "exec"), api.__dict__)
mod = types.ModuleType("answer")
sys.modules["answer"] = mod
callback = spec["callback"]
code = spec["source"]
del spec
isolate()
# This acknowledgement comes from trusted startup, before any submission runs.
sys.stdout.write("READY\n")
sys.stdout.flush()

class MemoryModules:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in sources:
            return importlib.util.spec_from_loader(fullname, self, is_package=fullname == prefix)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        module.__file__ = "/app/" + name.replace(".", "/") + ("/__init__" if name == prefix else "") + ".py"
        exec(compile(sources[name], module.__file__, "exec"), module.__dict__)


for index, line in enumerate(sys.stdin.buffer):
    if index == 0:
        if isinstance(code, dict):
            prefix, entry = ("inkbook","plugin") if callback == "handle" else ("desk","settle")
            sources = {prefix if k=="__init__" else prefix+"."+k:v for k,v in code.items()}
            sys.meta_path.insert(0, MemoryModules())
            mod = importlib.import_module(prefix+"."+entry)
        else:
            exec(compile(code, "answer.py", "exec"), mod.__dict__)
    outcome = getattr(mod, callback)(json.loads(line))
    print(
        json.dumps(outcome, ensure_ascii=False, allow_nan=False, separators=(",", ":")), flush=True
    )
