"""Regresión de los ejemplos públicos del anillo. Nunca abre conexiones LAN."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from bcm.cli import load_snapshot
from bcm.errors import BCMError
from bcm.identity import find_openssl
from bcm.snapshot import create_snapshot
from bcm.store import history
from bcm.vm import VirtualMachine
from examples.anillo.nodo import addresses


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/anillo"


class RingTests(unittest.TestCase):
    def run_demo(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, str(DEMO / "probar.py"), *map(str, args)],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
            text=True, encoding="utf-8", env=dict(os.environ, PYTHONUTF8="1"),
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("OK ", result.stdout)
        return result.stdout

    def test_both_physical_traces_replay_exactly(self):
        for version in ("v1", "v2"):
            folder = DEMO / version
            args = ["--vuelta"] if version == "v2" else []
            self.assertIn("OK ARCHIVOS", self.run_demo("--verificar", folder, *args))
            previous = None
            rows = history(folder)
            self.assertEqual(len(rows), 5)
            for i, row in enumerate(rows):
                current = load_snapshot(folder / (row["content_hash"] + ".snapshot.json"))
                self.assertEqual(current.block_id, "anillo-suma-4-" + version)
                self.assertEqual(current.state.pc, 2 * i)
                self.assertEqual(current.state.executed_total, 2 * i)
                self.assertEqual(current.state.stack, ((), (2,), (2, 2), (4,), ())[i])
                self.assertEqual(current.state.halted, i == 4)
                self.assertEqual(dict(current.state.heap), {0: 4} if i == 4 else {})
                if previous is not None:
                    block = previous.thaw()
                    VirtualMachine().run(block)
                    self.assertEqual(create_snapshot(block, parent=previous), current)
                previous = current

    def test_wrong_variant_rejected(self):
        self.run_demo("--verificar", DEMO / "v1", "--vuelta", success=False)

    def test_missing_state_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = shutil.copytree(DEMO / "v2", Path(tmp) / "incomplete")
            digest = history(directory)[3]["content_hash"]
            (directory / (digest + ".snapshot.json")).unlink()
            self.run_demo("--verificar", directory, "--vuelta", success=False)

    def test_modified_state_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = shutil.copytree(DEMO / "v1", Path(tmp) / "modified")
            path = directory / (history(directory)[4]["content_hash"] + ".snapshot.json")
            data = json.loads(path.read_text(encoding="utf-8"))
            data["payload"]["block"]["state"]["heap"]["0"] = 5
            path.write_text(json.dumps(data), encoding="utf-8")
            self.run_demo("--verificar", directory, success=False)

    def test_rejects_lan_configuration_before_opening_ssh(self):
        hosts = dict(A="10.0.0.1", B="10.0.0.2", C="10.0.0.3", D="10.0.0.4")
        self.assertEqual(addresses(hosts), hosts)
        for bad in ("127.0.0.1", "192.0.2.1", "10.0.0.2", "nombre.local"):
            with self.subTest(bad=bad), self.assertRaises((ValueError, BCMError)):
                addresses(dict(hosts, A=bad))
        with self.assertRaises(ValueError):
            addresses(dict(hosts, unexpected="extra"))
        with self.assertRaises(ValueError):
            addresses(hosts, local=True)

    def test_no_default_lan_and_no_incompatible_modes(self):
        for args in ((), ("--local", "--mac-ssh"), ("--local", "--reanudar", "old"),
                     ("--lan", "unused", "--simular-corte")):
            with self.subTest(args=args):
                self.run_demo(*args, success=False)

    @unittest.skipUnless(find_openssl(), "OpenSSL no disponible")
    def test_continuous_four_process_ring(self):
        output = self.run_demo("--local", "--vuelta")
        self.assertIn("OK LOCAL", output)
        self.assertEqual(output.count("(nuevo, TLSv1.3)"), 3)
        self.assertIn("D → A TLSv1.3", output)
        self.assertIn("memoria[0]=4", output)

    @unittest.skipUnless(find_openssl(), "OpenSSL no disponible")
    def test_restart_from_kali_state_only(self):
        output = self.run_demo("--local", "--simular-corte")
        self.assertIn("Corte simulado", output)
        self.assertIn("Reanudación desde B3", output)
        self.assertEqual(output.count("C produjo B3"), 1)
        self.assertEqual(output.count("D produjo B4"), 1)
        self.assertIn("OK LOCAL", output)
