import os
import unittest

from llama_xui import backend
from tests.helpers import TmpCase


class Memory(TmpCase):
    def proc(self, pid, ppid, rss, gtt=()):
        self.touch("%s/%d/stat" % (self.root, pid), "%d (llama (x)) S %d 0 0" % (pid, ppid))
        self.touch("%s/%d/status" % (self.root, pid), "VmRSS:\t9999 kB\nRssAnon:\t%d kB\nRssFile:\t5000 kB\n" % rss)
        for fd, (client, kib) in enumerate(gtt):
            self.touch("%s/%d/fdinfo/%d" % (self.root, pid, fd),
                       "drm-pdev:\t0000:c4:00.0\ndrm-client-id:\t%d\ndrm-memory-gtt:\t%d KiB\n" % (client, kib))

    def test_the_services_processes_without_counting_a_client_twice(self):
        self.touch(os.path.join(self.root, "meminfo"), "MemTotal: 1000 kB\nMemAvailable: 400 kB\n")
        self.proc(10, 1, 100, [(1, 5), (1, 5)])
        self.proc(11, 10, 200, [(2, 300)])
        self.proc(12, 1, 999, [(3, 999)])           # not the server's
        self.touch(self.root + "/10/cgroup", "0::/system.slice/llama-server.service\n")
        self.touch(self.root + "/system.slice/llama-server.service/cgroup.procs", "10\n11\n")
        self.assertEqual(backend.get_memory(10, self.root, self.root),
                         {"total": 1024000, "used": 614400, "process": 307200, "gpu": 312320})

    def test_not_running_or_unreadable(self):
        self.assertEqual(backend.get_memory(0, self.root), {"total": None, "used": None, "process": None, "gpu": None})


if __name__ == "__main__":
    unittest.main()
