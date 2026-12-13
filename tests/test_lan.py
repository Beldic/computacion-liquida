import copy
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bcm.codec import loads_json
from bcm.errors import (
    BCMError, GenealogyError, IntegrityError, RemoteRejectedError,
    TransportError, WireProtocolError,
)
from bcm.identity import (
    Node, check_address, create_identity, exchange, find_openssl, fingerprint, pair,
)
from bcm.lan import (
    CHUNK_SIZE, MAX_BYTES, _receive_chunks, _validate_offer, collect, offer, transmit,
)
from bcm.migration import DEMO_FINAL, DEMO_YIELD, demo_genesis, migrate, start_demo, work
from bcm.service import serve
from bcm.snapshot import BlockSnapshot, create_snapshot
from bcm.store import history, store_snapshot
from bcm.transport import (
    create_listener, receive_document, receive_local, send_document, send_snapshot,
)
from bcm.vm import VirtualMachine


class ValidationTests(unittest.TestCase):
    def test_only_numeric_private_networks(self):
        for addr in ("127.0.0.1", "10.1.1.1", "172.16.0.8", "172.31.0.1", "192.168.3.8"):
            check_address(addr)
        for addr in ("0.0.0.0", "bcm.local", "172.32.0.1", "169.254.1.1",
                     "100.64.0.1", "192.0.2.1", "::1", "224.1.1.1", "255.255.255.255"):
            with self.subTest(addr=addr), self.assertRaises(WireProtocolError):
                check_address(addr)

    def test_plaintext_keeps_loopback_restriction(self):
        with self.assertRaises(WireProtocolError):
            create_listener("192.168.1.2")
        with self.assertRaises(WireProtocolError):
            send_snapshot(demo_genesis(), host="192.168.1.2")

    def test_deep_json_and_surrogates_are_controlled_errors(self):
        for document in ("[" * 40 + "]" * 40, "[" * 2000 + "]" * 2000,
                         r'"\ud800"', r'{"\udfff":0}'):
            with self.assertRaises(BCMError):
                loads_json(document)

    def test_snapshot_rejects_unhashed_transformations(self):
        doc = demo_genesis().to_document()
        doc["payload"]["block"]["code"][0]["op"] = "push"
        with self.assertRaises(IntegrityError):
            BlockSnapshot.from_document(doc)

    def test_boolean_cannot_replace_integer_in_code(self):
        mutable = demo_genesis().thaw()
        first = mutable.code[0]
        mutable.code = (replace(first, args=(1,)), *mutable.code[1:])
        parent = create_snapshot(mutable)
        mutable.code = (replace(first, args=(True,)), *mutable.code[1:])
        with self.assertRaises(GenealogyError):
            create_snapshot(mutable, parent=parent)

    def test_yield_off_end_cannot_be_frozen(self):
        block = demo_genesis().thaw()
        block.code = block.code[:3]
        with self.assertRaises(BCMError):
            VirtualMachine().run(block)

    def test_counter_cannot_overflow_snapshot(self):
        block = demo_genesis().thaw()
        block.state.executed_total = (1 << 4096) - 1
        with self.assertRaises(BCMError):
            VirtualMachine().run(block)
        self.assertEqual(block.state.pc, 0)


class FragmentTests(unittest.TestCase):
    def setUp(self):
        block = demo_genesis().thaw()
        block.state.registers["texto"] = "á" * CHUNK_SIZE
        self.snapshot = create_snapshot(block)
        self.manifest, self.data = offer(self.snapshot, "store", MAX_BYTES)
        self.assertEqual(len(self.manifest["chunks"]), 3)

    def _read(self, order, *, data=None):
        data = self.data if data is None else data
        sender, receiver = socket.socketpair()

        def feed():
            with sender:
                sender.settimeout(3)
                for i in order:
                    sender.sendall(struct.pack("!I", i) + data[i * CHUNK_SIZE:(i + 1) * CHUNK_SIZE])

        with ThreadPoolExecutor(1) as pool, receiver:
            receiver.settimeout(3)
            future = pool.submit(feed)
            result = _receive_chunks(receiver, self.manifest)
            future.result()
            return result

    def test_reassemble_out_of_order(self):
        self.assertEqual(self._read([2, 0, 1]), self.snapshot)

    def test_reject_duplicate_and_out_of_range(self):
        for order in ([2, 2], [3]):
            with self.assertRaises(WireProtocolError):
                self._read(order)

    def test_reject_truncated(self):
        with self.assertRaises(TransportError):
            self._read([0, 1, 2], data=self.data[:-3])

    def test_reject_corrupt_fragment(self):
        with self.assertRaises(IntegrityError):
            self._read([2], data=self.data[:-1] + b"!")

    def test_reject_corrupt_root(self):
        self.manifest["root_hash"] = "0" * 64
        with self.assertRaises(IntegrityError):
            self._read([0, 1, 2])

    def test_reject_wrong_snapshot_identity(self):
        self.manifest["content_hash"] = "0" * 64
        with self.assertRaises(IntegrityError):
            self._read([0, 1, 2])

    def test_reject_bad_offer_before_payload(self):
        for key, value in [("total_size", -1), ("total_size", True),
                           ("total_size", MAX_BYTES + 1), ("chunks", []),
                           ("chunks", ["x"] * 3), ("purpose", "migrate")]:
            manifest = copy.deepcopy(self.manifest)
            manifest[key] = value
            with self.subTest(key=key), self.assertRaises(WireProtocolError):
                _validate_offer(manifest, "store", MAX_BYTES, None)
        with self.assertRaises(WireProtocolError):
            offer(self.snapshot, "store", 100)


class StoreTests(unittest.TestCase):
    def test_concurrent_publication_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            snapshot = demo_genesis()
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: store_snapshot(snapshot, path), range(10)))
            self.assertEqual(sum(new for _, new in results), 1)
            target = results[0][0]
            target.write_bytes(b"corrupt")
            with self.assertRaises(IntegrityError):
                store_snapshot(snapshot, path)
            self.assertEqual(target.read_bytes(), b"corrupt")

    def test_missing_parent_then_restored(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            start_demo(path)
            genesis = demo_genesis()
            (path / f"{genesis.content_hash}.snapshot.json").unlink()
            self.assertEqual(history(path)[0]["parent"], "missing")
            store_snapshot(genesis, path)
            self.assertEqual(history(path)[1]["parent"], "verified")

    def test_server_survives_invalid_connection_and_keeps_listening(self):
        stop = threading.Event()
        errors = []
        with tempfile.TemporaryDirectory() as temp, create_listener(port=0) as listener:
            def handle(raw):
                try:
                    receive_local(raw, Path(temp), 2, MAX_BYTES)
                except BCMError as error:
                    errors.append(error)

            port = listener.getsockname()[1]
            with ThreadPoolExecutor(1) as pool:
                task = pool.submit(serve, listener, handle, timeout=1, continuous=True, stop=stop)
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=3) as channel:
                        channel.sendall(b"\0\0\0\0")
                        self.assertEqual(receive_document(channel)["message_type"], "rejected")
                    self.assertTrue(send_snapshot(demo_genesis(), port=port).stored)
                    self.assertFalse(send_snapshot(demo_genesis(), port=port).stored)
                finally:
                    stop.set()
                task.result(timeout=3)
            self.assertEqual(len(errors), 1)


@unittest.skipUnless(find_openssl(), "OpenSSL solo es necesario para crear identidades de prueba")
class NetworkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.a, self.b = Path(temp.name) / "a", Path(temp.name) / "b"
        create_identity(self.a)
        create_identity(self.b)
        self.pair()
        self.yielded = start_demo(self.a / "inbox")

    def pair(self):
        for source, dest in [(self.a, self.b), (self.b, self.a)]:
            shutil.copyfile(source / "node.crt", dest / "peer.crt")
        self.client = Node(self.a, server=False)
        self.server = Node(self.b, server=True)

    @contextmanager
    def connection(self, handler):
        with self.server.listen("127.0.0.1", 0) as listener, ThreadPoolExecutor(1) as pool:
            listener.settimeout(3)

            def accept():
                with listener.accept()[0] as raw, self.server.secure(raw, 3) as channel:
                    return handler(channel)

            task = pool.submit(accept)
            with self.client.connect(*listener.getsockname(), 3) as channel:
                yield channel, task

    def worker(self, channel):
        return work(self.server, channel, DEMO_YIELD, MAX_BYTES, demo=True)

    def test_fresh_demo_and_retry_after_restart(self):
        for cached in (False, True):
            self.pair()
            with self.connection(self.worker) as (channel, task):
                self.assertEqual(channel.version(), "TLSv1.3")
                report = migrate(self.client, channel, self.yielded, MAX_BYTES, demo=True)
                self.assertEqual(report["content_hash"], DEMO_FINAL)
                self.assertEqual(report["heap"], {0: 4})
                self.assertEqual(report["executed"], 3)
                self.assertEqual(task.result()["reused"], cached)
            for path in (self.a, self.b):
                self.assertEqual([x["parent"] for x in history(path / "inbox")],
                                 ["genesis", "verified", "verified"])

    def test_storage_never_runs_vm(self):
        def storage(channel):
            return collect(channel, self.b / "inbox", MAX_BYTES)

        with patch.object(VirtualMachine, "run", side_effect=AssertionError):
            with self.connection(storage) as (channel, task):
                self.assertTrue(transmit(channel, self.yielded, MAX_BYTES).stored)
                self.assertEqual(task.result()[1], self.yielded)

    def test_mismatch_refused_before_storing(self):
        with self.connection(self.worker) as (channel, task):
            with self.assertRaises(RemoteRejectedError):
                transmit(channel, demo_genesis(), MAX_BYTES, purpose="migrate")
            with self.assertRaises(IntegrityError):
                task.result()
        self.assertFalse((self.b / "inbox").exists())

    def test_incomplete_or_wrong_commit_never_runs_vm(self):
        with patch.object(VirtualMachine, "run", side_effect=AssertionError):
            for bad_commit in (False, True):
                with self.connection(self.worker) as (channel, task):
                    transmit(channel, self.yielded, MAX_BYTES, purpose="migrate")
                    if bad_commit:
                        send_document(channel, {"type": "commit"})
                with self.assertRaises(TransportError):
                    task.result()
        self.assertFalse((self.b / "transfers.sqlite3").exists())

    def test_disconnect_after_commit_recovers_cached_result(self):
        def interrupt_result(*args, **kwargs):
            if kwargs.get("purpose") == "result":
                raise TransportError("corte")
            return transmit(*args, **kwargs)

        with patch("bcm.migration.transmit", side_effect=interrupt_result):
            with self.connection(self.worker) as (channel, task):
                with self.assertRaises(TransportError):
                    migrate(self.client, channel, self.yielded, MAX_BYTES, demo=True)
                with self.assertRaises(TransportError):
                    task.result()
        with patch.object(VirtualMachine, "run", side_effect=AssertionError):
            with self.connection(self.worker) as (channel, task):
                result = migrate(self.client, channel, self.yielded, MAX_BYTES, demo=True)
                self.assertEqual(result["content_hash"], DEMO_FINAL)
                self.assertTrue(task.result()["reused"])

    def test_untrusted_certificate_is_rejected(self):
        other = self.b.parent / "other"
        create_identity(other)
        shutil.copyfile(other / "node.crt", self.b / "peer.crt")
        self.server = Node(self.b, server=True)
        with self.assertRaises((TransportError, OSError)):
            with self.connection(self.worker) as (channel, task):
                task.result(timeout=4)
        self.assertFalse((self.b / "inbox").exists())

    def test_an_existing_identity_cannot_be_overwritten(self):
        with self.assertRaises(FileExistsError):
            create_identity(self.a)

    def test_pairing_requires_the_expected_fingerprint(self):
        other = self.a.parent / "other"
        create_identity(other)
        expected = fingerprint(self.a / "node.crt")
        with self.assertRaises(TransportError):
            pair(other, self.b / "node.crt", expected)
        self.assertFalse((other / "peer.crt").exists())
        self.assertEqual(pair(other, self.a / "node.crt", expected), expected)
        with self.assertRaises(FileExistsError):
            pair(other, self.a / "node.crt", expected)

    def test_custom_approved_quantum_with_multiple_chunks(self):
        block = demo_genesis().thaw()
        block.block_id = "otro"
        block.state.registers["texto"] = "x" * (2 * CHUNK_SIZE)
        block.limits = replace(block.limits, max_instructions_per_quantum=2)
        snapshot = create_snapshot(block)

        def custom(channel):
            return work(self.server, channel, snapshot.content_hash, MAX_BYTES)

        with self.connection(custom) as (channel, task):
            report = migrate(self.client, channel, snapshot, MAX_BYTES)
            self.assertEqual(report["executed"], 2)
            self.assertFalse(report["halted"])
            self.assertEqual(task.result()["content_hash"], report["content_hash"])
        VirtualMachine().run(block)
        reference = create_snapshot(block, parent=snapshot)
        self.assertEqual(report["content_hash"], reference.content_hash)

    def test_pair_over_tcp_then_run_fresh_demo(self):
        x, y = self.a.parent / "x", self.a.parent / "y"
        left, right = create_identity(x), create_identity(y)
        with create_listener(port=0) as listener, ThreadPoolExecutor(1) as pool:
            host, port = listener.getsockname()
            with patch("bcm.identity.bind_listener", return_value=listener):
                task = pool.submit(exchange, y, host, port, left, listen=True)
                self.assertEqual(exchange(x, host, port, right, listen=False), right)
                self.assertEqual(task.result(timeout=3), left)
        self.client, self.server = Node(x, server=False), Node(y, server=True)
        with self.connection(self.worker) as (channel, task):
            result = migrate(self.client, channel, self.yielded, MAX_BYTES, demo=True)
            self.assertTrue(result["reference_match"])
            self.assertFalse(task.result()["reused"])

    def test_no_second_grant_for_same_generation(self):
        with self.connection(self.worker) as (channel, task):
            migrate(self.client, channel, self.yielded, MAX_BYTES)
            task.result()
        changed = self.yielded.thaw()
        changed.generation = 0
        changed.state.stack.append(5)
        fork = create_snapshot(changed, parent=demo_genesis())

        def other_worker(channel):
            return work(self.server, channel, fork.content_hash, MAX_BYTES)

        with self.connection(other_worker) as (channel, task):
            with self.assertRaises(IntegrityError):
                migrate(self.client, channel, fork, MAX_BYTES)
        with self.assertRaises(TransportError):
            task.result()

    def test_demo_matches_original_files_and_local_execution(self):
        examples = Path(__file__).resolve().parents[1] / "examples"
        block = demo_genesis().thaw()
        generation = create_snapshot(block)
        for stage in ("genesis", "yield", "final"):
            document = json.loads((examples / f"suma-{stage}.snapshot.json").read_bytes())
            self.assertEqual(generation.to_document(), document)
            if stage != "final":
                block = generation.thaw()
                VirtualMachine().run(block)
                generation = create_snapshot(block, parent=generation)
        self.assertEqual(generation.content_hash, DEMO_FINAL)

    def test_cli_two_processes(self):
        cmd = [sys.executable, "-m", "bcm"]
        env = dict(os.environ, PYTHONUTF8="1")
        with subprocess.Popen(
            [*cmd, "worker", "--demo", "--lan", self.b, "--port", "0", "--timeout", "5"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", env=env,
        ) as process:
            try:
                ready = process.stderr.readline()
                self.assertIn("escuchando", ready)
                port = ready.strip().rsplit(":", 1)[1]
                sent = subprocess.run(
                    [*cmd, "migrate", "--demo", "--lan", self.a, "--port", port],
                    capture_output=True, encoding="utf-8", timeout=8, env=env,
                )
                out, err = process.communicate(timeout=6)
                self.assertEqual(sent.returncode, 0, sent.stderr)
                self.assertEqual(process.returncode, 0, err)
                self.assertTrue(json.loads(sent.stdout)["reference_match"])
                self.assertEqual(json.loads(out)["content_hash"], DEMO_FINAL)
            finally:
                if process.poll() is None:
                    process.kill()
