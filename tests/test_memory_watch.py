import tempfile
import unittest
from pathlib import Path

from coding_wand import memory_watch


class MemoryWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "proc" / "self").mkdir(parents=True)

    def place(self, line: str, *, events: str | None = "low 0\nhigh 0\nmax 12\noom 3\noom_kill 2\noom_group_kill 0\n") -> tuple[str, Path] | None:
        (self.root / "proc" / "self" / "cgroup").write_text(line + "\n")
        name = line.split("::", 1)[1].lstrip("/") if "::" in line else ""
        if events is not None and name:
            directory = self.root / "mount" / name
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "memory.events").write_text(events)
        return memory_watch.own_cgroup(self.root / "proc", self.root / "mount")

    def test_only_the_cgroup_of_a_service_is_watched(self) -> None:
        name, events = self.place("0::/system.slice/coding-wand.service")
        self.assertEqual(name, "/system.slice/coding-wand.service")
        self.assertEqual(events, self.root / "mount/system.slice/coding-wand.service/memory.events")
        self.assertEqual(memory_watch.oom_kills(events), 2)
        self.assertIsNotNone(self.place("0::/user.slice/user-1000.slice/user@1000.service/app.slice/my-bot.service"))
        self.assertIsNone(self.place("0::/user.slice/user-1000.slice/session-12.scope"))
        self.assertIsNone(self.place("0::/"))
        self.assertIsNone(self.place("5:memory:/system.slice/coding-wand.service"))
        self.assertIsNone(self.place("0::/system.slice/other.service", events=None))
        self.assertIsNone(memory_watch.own_cgroup(self.root / "nowhere", self.root / "mount"))

    def test_the_count_is_none_when_it_cannot_be_read(self) -> None:
        self.assertIsNone(memory_watch.oom_kills(self.root / "missing"))
        odd = self.root / "odd"
        odd.write_text("low 0\nhigh 7\n")
        self.assertIsNone(memory_watch.oom_kills(odd))
        odd.write_text("oom_kill many\n")
        self.assertIsNone(memory_watch.oom_kills(odd))

    def test_the_kernels_lines_name_what_was_killed_in_this_cgroup(self) -> None:
        ours, other = "/system.slice/coding-wand.service", "/user.slice/user-1000.slice/user@1000.service/app.slice/probe.service"

        def kill(cgroup: str, pid: int, name: str, sizes: str = "total-vm:9kB, anon-rss:64640kB, file-rss:6656kB, shmem-rss:0kB") -> str:
            return (f"{name} invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0, oom_score_adj=0\n"
                    f"oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,oom_memcg={cgroup},"
                    f"task_memcg={cgroup},task={name},pid={pid},uid=1000\n"
                    f"Memory cgroup out of memory: Killed process {pid} ({name}) {sizes}, UID:1000 pgtables:244kB oom_score_adj:0\n"
                    f"oom_reaper: reaped process {pid} ({name}), now anon-rss:0kB, file-rss:0kB, shmem-rss:0kB\n")

        journal = (kill(ours, 11, "node") + kill(other, 12, "python")
                   + kill(ours, 13, "python3", "total-vm:2903972kB, anon-rss:1468006kB, file-rss:0kB")
                   + kill(ours, 14, "chrome (renderer), a,b"))
        self.assertEqual(memory_watch.killed(journal, ours),
                         [(11, "node", 64640 * 1024), (13, "python3", 1468006 * 1024), (14, "chrome (renderer), a,b", 64640 * 1024)])
        self.assertEqual(memory_watch.killed(journal, other), [(12, "python", 64640 * 1024)])
        machine = ("oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/,mems_allowed=0,global_oom,"
                   f"task_memcg={ours},task=python3,pid=21,uid=1000\n")
        self.assertEqual(memory_watch.killed(machine, ours), [(21, "python3", None)])
        self.assertEqual(memory_watch.killed("", ours), [])
        self.assertEqual(memory_watch.killed("Out of memory: Killed process 77 (x) total-vm:1kB, anon-rss:5kB\n", ours), [])


if __name__ == "__main__":
    unittest.main()
