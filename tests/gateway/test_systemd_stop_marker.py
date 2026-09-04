"""Tests for the systemd ExecStop planned-stop marker helper."""

from gateway import systemd_stop_marker


def test_main_writes_marker_for_target_pid(monkeypatch):
    seen = []
    monkeypatch.setattr(
        systemd_stop_marker,
        "write_planned_stop_marker",
        lambda pid: seen.append(pid) or True,
    )

    assert systemd_stop_marker.main(["4321"]) == 0
    assert seen == [4321]


def test_main_rejects_invalid_pid_without_writing_marker(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(
        systemd_stop_marker,
        "write_planned_stop_marker",
        lambda pid: seen.append(pid) or True,
    )

    assert systemd_stop_marker.main(["not-a-pid"]) == 64
    assert systemd_stop_marker.main(["1"]) == 64
    assert systemd_stop_marker.main([]) == 64
    assert seen == []
    assert "invalid gateway PID" in capsys.readouterr().err


def test_main_reports_marker_write_failure(monkeypatch, capsys):
    monkeypatch.setattr(
        systemd_stop_marker,
        "write_planned_stop_marker",
        lambda _pid: False,
    )

    assert systemd_stop_marker.main(["4321"]) == 1
    assert "failed to write planned-stop marker" in capsys.readouterr().err
