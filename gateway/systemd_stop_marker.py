"""Mark a systemd-managed gateway shutdown as intentional.

systemd runs ``ExecStop=`` before it sends ``KillSignal=`` to the service.
Writing the existing planned-stop marker in that window lets the gateway
distinguish an operator/reboot stop from an unexpected external SIGTERM.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from gateway.status import write_planned_stop_marker


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python -m gateway.systemd_stop_marker PID", file=sys.stderr)
        return 64

    try:
        target_pid = int(args[0])
    except ValueError:
        print(f"invalid gateway PID: {args[0]!r}", file=sys.stderr)
        return 64

    if target_pid <= 1:
        print(f"invalid gateway PID: {target_pid}", file=sys.stderr)
        return 64

    if not write_planned_stop_marker(target_pid):
        print(
            f"failed to write planned-stop marker for gateway PID {target_pid}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
