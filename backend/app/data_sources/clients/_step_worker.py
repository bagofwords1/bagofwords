"""Convert one STEP file to GLB inside a sandbox. Run as an isolated subprocess.

    python -I _step_worker.py <workdir>

Reads ``<workdir>/model.step`` and writes ``<workdir>/model.glb``. The file is
content we do not control and OpenCASCADE is a large native parser, so once it
is loaded the process loses its sockets, its ability to start processes and
every path but its own work directory, before it reads a byte of the file.

Kept free of application imports: it must not load settings or credentials.
"""

import os
import resource
import sys

# Must match _step_model.
CONFINEMENT_UNAVAILABLE_EXIT = 78
UNREADABLE_EXIT = 65
CPU_LIMIT_SECONDS = 90
MEMORY_LIMIT_BYTES = 3 << 30
MAX_OUTPUT_BYTES = 256 << 20


def limit():
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_SECONDS, CPU_LIMIT_SECONDS + 5))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))


def confine(workdir):
    if sys.platform != "linux":
        raise RuntimeError("unsupported platform")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _tshark_worker import deny_sockets, sandbox_modules

    landlock, seccomp = sandbox_modules()
    landlock.set_no_new_privs()
    deny_sockets()
    report = landlock.restrict_self(read_paths=[], rw_paths=[workdir])
    if not report.applied or report.rule_errors:
        raise RuntimeError(f"filesystem confinement unavailable: {report.reason or report.rule_errors}")
    seccomp.install_no_process_creation()


def main():
    workdir, unconfined = sys.argv[1], "--unconfined" in sys.argv[2:]
    import cascadio

    limit()
    if not unconfined:
        try:
            confine(workdir)
        except Exception as exc:  # nothing was converted
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            os._exit(CONFINEMENT_UNAVAILABLE_EXIT)
    # The tolerance is a share of each edge's length, so a watch screw and a
    # ship hull both come out smooth and neither explodes in triangles.
    result = cascadio.step_to_glb(
        os.path.join(workdir, "model.step"), os.path.join(workdir, "model.glb"),
        tol_linear=0.01, tol_angular=0.5, tol_relative=True, use_parallel=False,
    )
    os._exit(0 if result == 0 else UNREADABLE_EXIT)


if __name__ == "__main__":
    main()
