import json
import tempfile
import unittest
from pathlib import Path

from watch_test_support import FakeAttentionSource, FakeTerminal, watch


class AttentionStateReaderTests(unittest.TestCase):
    def test_read_ignores_malformed_and_nested_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "sessions": [
                            {"source_pid": 41, "session_id": "root"},
                            {"source_pid": 42, "parent_id": "root"},
                            {"source_pid": 43, "parentID": "root"},
                            {"session_id": "missing pid"},
                            "not a session",
                        ]
                    }
                )
            )

            records_by_pid = watch.AttentionStateReader(state_file).read()

        self.assertEqual(
            records_by_pid, {41: {"source_pid": 41, "session_id": "root"}}
        )

    def test_read_returns_empty_mapping_for_invalid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            state_file.write_text("not json")

            self.assertEqual(watch.AttentionStateReader(state_file).read(), {})

    def test_read_accepts_per_process_records_in_a_status_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            status_file = Path(directory) / "101.json"
            status_file.write_text(
                json.dumps(
                    {
                        "source_pid": 101,
                        "state": "WORKING",
                        "session_id": "alpha",
                    }
                )
            )

            self.assertEqual(
                watch.AttentionStateReader(directory).read(),
                {
                    101: {
                        "source_pid": 101,
                        "state": "WORKING",
                        "session_id": "alpha",
                    }
                },
            )


class ProcessSourceTests(unittest.TestCase):
    @staticmethod
    def write_stat(path, parent, start_ticks):
        tail = " ".join(["S", str(parent), *(["0"] * 17), str(start_ticks)])
        path.write_text(f"123 (opencode){tail}")

    def test_v2_terminal_clients_are_counted_but_shared_services_are_not(self):
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory)
            processes = [
                (101, "opencode", ["opencode", "--auto"]),
                (102, "opencode.exe", ["/bin/opencode.exe", "--standalone"]),
                (103, "opencode", ["opencode", "serve", "--service"]),
                (104, "opencode.exe", ["/bin/opencode.exe", "serve", "--service"]),
                (105, "opencode", ["opencode", "api", "get", "/api/info"]),
                (106, "opencode", ["opencode", "service", "status"]),
            ]
            for pid, comm, arguments in processes:
                process_dir = proc_root / str(pid)
                process_dir.mkdir()
                (process_dir / "comm").write_text(comm)
                (process_dir / "cmdline").write_bytes("\0".join(arguments).encode() + b"\0")
                self.write_stat(process_dir / "stat", 1, 200)
                (process_dir / "cwd").symlink_to(proc_root, target_is_directory=True)

            source = watch.ProcProcessSource(proc_root, lambda: 1000, 100)
            self.assertEqual(source.opencode_pids(), {101, 102})
            self.assertIsNotNone(source.inspect(102))
            for pid in [103, 104, 105, 106]:
                self.assertIsNone(source.inspect(pid))

    def test_headless_runs_do_not_produce_missing_bridge_warnings(self):
        for executable in ["opencode", "opencode.exe"]:
            with self.subTest(executable=executable), tempfile.TemporaryDirectory() as directory:
                proc_root = Path(directory)
                process_dir = proc_root / "101"
                process_dir.mkdir()
                (process_dir / "comm").write_text(executable)
                arguments = [executable, "run", "--agent", "build", "Implement the issue"]
                (process_dir / "cmdline").write_bytes("\0".join(arguments).encode() + b"\0")
                self.write_stat(process_dir / "stat", 1, 200)
                (process_dir / "cwd").symlink_to(proc_root, target_is_directory=True)
                source = watch.ProcProcessSource(proc_root, lambda: 1000, 100)
                snapshots = watch.SnapshotService(watch.SessionCollector(
                    source, FakeAttentionSource({}), FakeTerminal(),
                ))

                snapshot = snapshots.snapshot()

                self.assertEqual(snapshot.get("warnings", []), [])
                self.assertEqual(snapshot["sessions"], [])
                self.assertEqual(source.opencode_pids(), set())
                self.assertIsNone(source.inspect(101))

    def test_proc_source_discovers_and_inspects_opencode_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory)
            project = proc_root / "project"
            project.mkdir()
            process_dir = proc_root / "101"
            process_dir.mkdir()
            (process_dir / "comm").write_text("opencode\n")
            self.write_stat(process_dir / "stat", 1, 200)
            (process_dir / "cwd").symlink_to(project, target_is_directory=True)

            ignored_dir = proc_root / "102"
            ignored_dir.mkdir()
            (ignored_dir / "comm").write_text("bash\n")

            source = watch.ProcProcessSource(
                proc_root=proc_root,
                boot_time_reader=lambda: 1000,
                clock_ticks=100,
            )

            self.assertEqual(source.opencode_pids(), {101})
            self.assertEqual(source.inspect(101), watch.ProcessInfo(101, str(project), 1002.0, 200, True))
            self.assertEqual(source.ancestors(101), [101])

            (process_dir / "stat").write_text("malformed")
            self.assertIsNone(source.inspect(101))

    def test_snapshot_freezes_known_lifetime_during_a_failed_proc_inspection(self):
        with tempfile.TemporaryDirectory() as directory:
            proc_root = Path(directory)
            process_dir = proc_root / "101"
            process_dir.mkdir()
            (process_dir / "comm").write_text("opencode\n")
            (process_dir / "cwd").symlink_to(proc_root, target_is_directory=True)
            stat = process_dir / "stat"
            self.write_stat(stat, 1, 200)
            records = {101: {"state": "WORKING", "process_start_ticks": 200}}
            source = watch.ProcProcessSource(proc_root, lambda: 1000, 100)
            source._bridge_required = lambda pid: False  # This fixture models V1.
            snapshots = watch.SnapshotService(watch.SessionCollector(
                source,
                FakeAttentionSource(records), FakeTerminal(),
            ))
            original = snapshots.snapshot()["sessions"][0]
            stat.write_text("malformed")
            # An uncertain inspection must not apply a new tickless idle record
            # against cached process information and finish the old lifetime.
            records[101] = {"state": "IDLE", "process_started_at": 1002}
            uncertain = snapshots.snapshot()["sessions"][0]
            self.assertEqual(uncertain["state"], "WORKING")
            self.assertEqual(uncertain["tracking_id"], original["tracking_id"])
            self.assertEqual(uncertain["project"], original["project"])
            records.clear()
            self.write_stat(stat, 1, 200)
            self.assertEqual(snapshots.snapshot()["sessions"][0]["state"], "WORKING")
            self.write_stat(stat, 1, 300)
            replacement = snapshots.snapshot()["sessions"][0]
            self.assertEqual(replacement["state"], "IDLE")
            self.assertNotEqual(replacement["tracking_id"], original["tracking_id"])
            self.assertTrue(replacement["project"].endswith(" II"))


if __name__ == "__main__":
    unittest.main()
